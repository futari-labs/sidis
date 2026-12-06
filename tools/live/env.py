import asyncio
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import redis.asyncio as aioredis

from sidis.admin.enrol import Enrolment, enrol_synthetic, open_enrol_sessions
from sidis.crashpoints import LIVE_RUN_ENV_VAR, TEST_MARKERS_ENV_VAR, TEST_ONLY_SETTINGS
from sidis.db.engine import make_engine, make_sessions
from sidis.db.seed import seed_synthetic_chunk
from sidis.db.session import Role, role_url
from tools.fake_telegram.server import FakeTelegram
from tools.live import dbenv

REPORT_DIR = dbenv.ROOT / "reports" / "live"
REDIS_URL = os.environ.get("SIDIS_LIVE_REDIS_URL", "redis://127.0.0.1:6379/0")

RECORDED_CALLS: list[dict[str, Any]] = []
"""The raw fake-server call list of every environment closed since `run_scenario` cleared it."""


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class BotProcess:
    process: subprocess.Popen
    log_path: Path
    crash_requested: bool
    stopped_by_us: bool = False

    def exit_code(self) -> int | None:
        return self.process.poll()

    async def wait_exit(self, within: float) -> int | None:
        deadline = asyncio.get_running_loop().time() + within
        while asyncio.get_running_loop().time() < deadline:
            code = self.process.poll()
            if code is not None:
                return code
            await asyncio.sleep(0.02)
        return self.process.poll()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.stopped_by_us = True
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


@dataclass
class LiveEnv:
    label: str
    fake: FakeTelegram
    db_name: str
    redis_prefix: str
    redis: aioredis.Redis
    workdir: Path
    bots: list[BotProcess] = field(default_factory=list)
    learners: dict[str, Enrolment] = field(default_factory=dict)

    @property
    def database_url(self) -> str:
        return dbenv.database_url(self.db_name)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with psycopg.connect(f"dbname={self.db_name}", autocommit=True) as conn:
            return conn.execute(sql, params).fetchall()  # type: ignore[arg-type]

    async def enrol(self, name: str) -> Enrolment:
        async with open_enrol_sessions(role_url(self.database_url, Role.ENROL)) as sessions:
            enrolment = await enrol_synthetic(sessions)
        self.learners[name] = enrolment
        return enrolment

    def start_bot(
        self,
        crash_at: str | None = None,
        extra_env: dict[str, str] | None = None,
        live_run: bool = True,
        markers: bool = True,
    ) -> BotProcess:
        env = {
            k: v for k, v in os.environ.items() if k not in (*TEST_ONLY_SETTINGS, LIVE_RUN_ENV_VAR)
        }
        env.update(
            TELEGRAM_BOT_TOKEN="123456:TEST",
            TELEGRAM_API_BASE=self.fake.base_url,
            DATABASE_URL=self.database_url,
            REDIS_URL=REDIS_URL,
            REDIS_PREFIX=self.redis_prefix,
            LOG_PEPPER="live-pepper",
            POLLING_TIMEOUT="1",
            PYTHONUNBUFFERED="1",
        )
        if live_run:
            env[LIVE_RUN_ENV_VAR] = "1"
            if markers:
                env[TEST_MARKERS_ENV_VAR] = "1"
        if crash_at:
            env["SIDIS_CRASH_AT"] = crash_at
        env.update(extra_env or {})
        log_path = self.workdir / f"bot{len(self.bots) + 1}.log"
        with log_path.open("wb") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", "sidis"],
                env=env,
                cwd=self.workdir,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        bot = BotProcess(process, log_path, crash_requested=bool(crash_at))
        self.bots.append(bot)
        return bot

    def log_text(self) -> str:
        return "\n".join(b.log_path.read_text(errors="replace") for b in self.bots)

    async def redis_dump(self) -> str:
        parts: list[str] = []
        async for key in self.redis.scan_iter(f"{self.redis_prefix}*"):
            parts.append(key if isinstance(key, str) else key.decode())
            kind = await self.redis.type(key)
            kind = kind if isinstance(kind, str) else kind.decode()
            if kind == "string":
                parts.append(str(await self.redis.get(key)))
            elif kind == "list":
                parts.extend(map(str, await self.redis.lrange(key, 0, -1)))
            elif kind == "set":
                parts.extend(map(str, await self.redis.smembers(key)))
        return "\n".join(parts)

    def unexpected_crashes(self) -> list[Check]:
        checks = []
        for index, bot in enumerate(self.bots, start=1):
            code = bot.exit_code()
            crashed = code is not None and not bot.stopped_by_us and not bot.crash_requested
            checks.append(
                Check(
                    f"{self.label}: bot {index} did not crash unrequested",
                    not crashed,
                    f"exit code {code}",
                )
            )
        return checks

    async def close(self) -> None:
        for bot in self.bots:
            bot.stop()
        await self.fake.stop()
        RECORDED_CALLS.append(
            {
                "label": self.label,
                "calls": [asdict(call) for call in self.fake.calls],
                "admin_calls": [asdict(call) for call in self.fake.admin.calls]
                if self.fake.admin
                else [],
            }
        )
        shutil.rmtree(self.workdir, ignore_errors=True)
        async for key in self.redis.scan_iter(f"{self.redis_prefix}*"):
            await self.redis.delete(key)
        await self.redis.aclose()
        dbenv.drop_database(self.db_name)


@asynccontextmanager
async def live_env(label: str = "run") -> AsyncIterator[LiveEnv]:
    worktree = dbenv.worktree_name()
    db_name = f"sidis_live_{worktree}"
    dbenv.create_database(db_name)
    dbenv.migrate(db_name)
    fake = FakeTelegram()
    await fake.start()
    workdir = Path(tempfile.mkdtemp(prefix="sidis_live_"))
    env = LiveEnv(
        label=label,
        fake=fake,
        db_name=db_name,
        redis_prefix=f"live:{worktree}:",
        redis=aioredis.from_url(REDIS_URL, decode_responses=True),
        workdir=workdir,
    )
    try:
        engine = make_engine(env.database_url)
        await seed_synthetic_chunk(make_sessions(engine))
        await engine.dispose()
        yield env
    finally:
        await env.close()

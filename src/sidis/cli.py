import argparse
import asyncio
import logging
import os
from typing import NoReturn

from sidis import __doc__ as _doc
from sidis.admin.enrol import enrol_synthetic, open_enrol_sessions, sync_testers
from sidis.config import DatabaseSettings, get_settings
from sidis.db.engine import make_engine, make_sessions
from sidis.db.seed import seed_synthetic_chunk
from sidis.db.session import Role
from sidis.logsafe import install as install_logsafe


async def _enrol_synthetic(count: int) -> None:
    async with open_enrol_sessions(DatabaseSettings().url_for(Role.ENROL)) as sessions:
        for _ in range(count):
            enrolment = await enrol_synthetic(sessions)
            print(f"{enrolment.learner_key} telegram_user_id={enrolment.telegram_user_id}")


async def _enrol_testers() -> None:
    settings = get_settings()
    async with open_enrol_sessions(settings.url_for(Role.ENROL)) as sessions:
        result = await sync_testers(sessions, settings.admin_telegram_ids)
    for label, keys in (
        ("created", result.created),
        ("reactivated", result.reactivated),
        ("revoked", result.revoked),
    ):
        for key in keys:
            print(f"{label} {key}")
    if not result.changed:
        print("no changes")


async def _seed_chunk() -> None:
    engine = make_engine(DatabaseSettings().database_url)
    print(await seed_synthetic_chunk(make_sessions(engine)))
    await engine.dispose()


def _setup_checkpointer() -> None:
    from sidis.graph.checkpoint import setup_checkpointer

    setup_checkpointer(DatabaseSettings().database_url)
    print("checkpointer tables are current")


def _run_bot() -> None:
    from sidis.config import get_settings
    from sidis.gateway.app import run
    from sidis.prompts import startup_check

    startup_check()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(run(get_settings()))


class _QuietParser(argparse.ArgumentParser):
    """Argparse errors quote the offending argv, which can hold a Telegram ID. Never echo it."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{self.prog}: error: invalid arguments (not shown); see --help\n")


def _debug_sentry() -> None:
    from sidis.observability import ObservabilitySettings, init_observability, learner_scope

    if os.environ.get("SIDIS_DEBUG_COMMANDS") != "1":
        raise SystemExit("debug-sentry needs SIDIS_DEBUG_COMMANDS=1")
    observability = init_observability(ObservabilitySettings())
    try:
        with learner_scope("lrn_debug"):
            raise RuntimeError("sidis debug-sentry test exception")
    except RuntimeError:
        pass
    observability.flush()


def main(argv: list[str] | None = None) -> None:
    parser = _QuietParser(prog="sidis", description=_doc)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="run the bot (default)")
    enrol = commands.add_parser("enrol-synthetic", help="create synthetic learners")
    enrol.add_argument("--count", type=int, default=1)
    commands.add_parser(
        "setup-checkpointer", help="create or upgrade the checkpointer tables (database owner)"
    )
    commands.add_parser("enrol-testers", help="enrol the ADMIN_TELEGRAM_IDS from .env as testers")
    commands.add_parser("seed-chunk", help="create the synthetic learning chunk")
    commands.add_parser("debug-sentry", help="send a test exception to Sentry (debug only)")
    args, extra = parser.parse_known_args(argv)
    if extra and args.command == "enrol-testers":
        parser.exit(
            2,
            "sidis: error: enrol-testers takes no arguments; "
            "Telegram IDs are read from ADMIN_TELEGRAM_IDS in .env\n",
        )
    if extra:
        parser.error("")
    install_logsafe()
    if args.command in (None, "run"):
        _run_bot()
    elif args.command == "enrol-synthetic":
        asyncio.run(_enrol_synthetic(args.count))
    elif args.command == "setup-checkpointer":
        _setup_checkpointer()
    elif args.command == "enrol-testers":
        asyncio.run(_enrol_testers())
    elif args.command == "seed-chunk":
        asyncio.run(_seed_chunk())
    elif args.command == "debug-sentry":
        _debug_sentry()

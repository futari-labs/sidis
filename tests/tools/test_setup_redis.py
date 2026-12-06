import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import redis

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "scripts" / "setup.sh"
FUNCTIONS = ("wait_for_aof_rewrite", "start_stopped_redis_with_data", "enable_running_aof")

pytestmark = pytest.mark.skipif(
    not (shutil.which("redis-server") and shutil.which("redis-cli")),
    reason="redis-server and redis-cli are needed",
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def private_redis(argv: list[str], port: int) -> Iterator[redis.Redis]:
    process = subprocess.Popen(["redis-server", *argv], stdout=subprocess.DEVNULL)
    client = redis.Redis(port=port, decode_responses=True)
    try:
        for _ in range(100):
            try:
                client.ping()
                break
            except redis.ConnectionError:
                time.sleep(0.05)
        yield client
    finally:
        process.terminate()
        process.wait(10)


def run_setup_redis_step(port: int, data_dir: Path) -> subprocess.CompletedProcess[str]:
    """Run setup.sh's own Redis persistence functions against a private port and directory."""
    functions = "\n".join(
        subprocess.run(
            ["sed", "-n", f"/^{name}() {{/,/^}}/p", str(SETUP)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for name in FUNCTIONS
    )
    script = (
        f'prefix=/nonexistent redis_port={port} redis_dir="{data_dir}"\n'
        'changed() { echo "changed  $*"; }\n'
        f"{functions}\nenable_running_aof\n"
    )
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script], capture_output=True, text=True
    )


def test_setup_keeps_rdb_data_when_redis_is_stopped(tmp_path: Path) -> None:
    port = free_port()
    stock_argv = ["--port", str(port), "--bind", "127.0.0.1", "--dir", str(tmp_path), "--save", ""]
    with private_redis(stock_argv, port) as stock:
        stock.set("survivor", "kept")
        stock.save()
    assert (tmp_path / "dump.rdb").stat().st_size > 0

    step = run_setup_redis_step(port, tmp_path)

    assert step.returncode == 0, step.stderr
    assert "dump.rdb into an append-only file" in step.stdout
    rendered = (ROOT / "ops" / "redis" / "sidis.conf").read_text()
    conf = tmp_path / "sidis.conf"
    conf.write_text(
        rendered.replace("@REDIS_PORT@", str(port)).replace("@REDIS_DIR@", str(tmp_path))
    )
    with private_redis([str(conf)], port) as sidis:
        assert sidis.config_get("appendonly") == {"appendonly": "yes"}
        assert sidis.get("survivor") == "kept"

    rerun = run_setup_redis_step(port, tmp_path)
    assert rerun.returncode == 0, rerun.stderr
    assert rerun.stdout == ""

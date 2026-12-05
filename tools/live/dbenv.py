import os
import re
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config

from sidis.graph.checkpoint import setup_checkpointer

ROOT = Path(__file__).resolve().parents[2]


def worktree_name() -> str:
    raw = os.environ.get("SIDIS_WORKTREE") or ROOT.name
    return re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")


def maintenance_dsn() -> str:
    return "dbname=postgres"


def create_database(name: str) -> None:
    with psycopg.connect(maintenance_dsn(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')


def drop_database(name: str) -> None:
    with psycopg.connect(maintenance_dsn(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def database_url(name: str) -> str:
    return f"postgresql+psycopg:///{name}"


def migrate(name: str, checkpointer: bool = True) -> None:
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url(name)
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        if checkpointer:
            setup_checkpointer(database_url(name))
    finally:
        if previous is None:
            del os.environ["DATABASE_URL"]
        else:
            os.environ["DATABASE_URL"] = previous

"""Role connections, the startup checks, and grants that stay reproducible."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from pydantic import ValidationError
from pydantic_settings import SettingsConfigDict
from sqlalchemy.engine import make_url
from tools.live import dbenv

from sidis.config import DatabaseSettings
from sidis.db import engine as engine_module
from sidis.db.engine import make_engine
from sidis.db.session import (
    ADMIN_POOL_SIZE,
    Role,
    WrongRoleError,
    admin_engine,
    check_role,
    role_url,
    verify_role,
)
from sidis.graph import checkpoint
from sidis.graph.checkpoint import CheckpointerNotReady, open_checkpointer, setup_checkpointer
from tests.acl import acl_rows, acls, has_grant
from tests.conftest import RUN_SCOPE, TEST_DB

SHORT_URL = "u:ownerpw@h"
OWNER_URL = "postgresql+psycopg://owner:ownerpw@db.example:5433/sidis?sslmode=require"


def test_a_role_url_keeps_the_host_and_database_and_drops_the_owner_password() -> None:
    url = make_url(role_url(OWNER_URL, Role.COMMIT))
    assert url.username == "sidis_commit"
    assert url.password is None
    assert (url.host, url.port, url.database) == ("db.example", 5433, "sidis")
    assert url.query == {"sslmode": "require"}
    assert "ownerpw" not in role_url(OWNER_URL, Role.COMMIT)


@pytest.mark.parametrize("key", ["password", "user", "passfile", "service"])
def test_a_role_url_drops_a_credential_carried_in_the_query_string(key: str) -> None:
    owner = f"postgresql+psycopg://owner@h/sidis?sslmode=require&{key}=s3cret"
    rendered = role_url(owner, Role.TUTOR)
    assert "s3cret" not in rendered
    assert make_url(rendered).query == {"sslmode": "require"}


def test_settings_derive_every_role_url_without_the_owner_password() -> None:
    settings = DatabaseSettings(database_url=OWNER_URL)
    for role in Role:
        assert "ownerpw" not in settings.url_for(role)


def test_the_admin_url_is_derived_with_no_password_and_an_explicit_one_wins() -> None:
    settings = DatabaseSettings(database_url=OWNER_URL)
    assert make_url(settings.url_for(Role.ADMIN)).username == "sidis_admin"
    assert make_url(settings.url_for(Role.ADMIN)).password is None
    explicit = "postgresql+psycopg://sidis_admin@h/d"
    assert DatabaseSettings(admin_database_url=explicit).url_for(Role.ADMIN) == explicit


def test_an_explicit_role_url_wins() -> None:
    explicit = "postgresql+psycopg://sidis_commit:pw@h/d"
    assert role_url(OWNER_URL, Role.COMMIT, explicit) == explicit


def test_settings_repr_and_errors_hide_the_owner_url() -> None:
    settings = DatabaseSettings(database_url=OWNER_URL)
    assert "ownerpw" not in repr(settings)
    with pytest.raises(ValidationError) as raised:
        DatabaseSettings(tutor_database_url=[SHORT_URL])  # type: ignore[arg-type]
    assert "ownerpw" not in str(raised.value)


def test_the_error_check_sees_a_settings_class_that_shows_its_input() -> None:
    class Leaky(DatabaseSettings):
        model_config = SettingsConfigDict(hide_input_in_errors=False)

    with pytest.raises(ValidationError) as raised:
        Leaky(tutor_database_url=[SHORT_URL])  # type: ignore[arg-type]
    assert "ownerpw" in str(raised.value)


@pytest.mark.parametrize(
    ("row", "refused"),
    [
        (("sidis_commit", "sidis_commit", False), False),
        (("sidis_tutor", "sidis_commit", False), True),
        (("sidis_commit", "owner", False), True),
        (("sidis_commit", "sidis_commit", True), True),
        (None, True),
    ],
)
def test_check_role_needs_the_login_and_the_role_to_match_and_no_superuser(
    row: tuple[str, str, bool] | None, refused: bool
) -> None:
    if refused:
        with pytest.raises(WrongRoleError):
            check_role(Role.COMMIT, row)
    else:
        check_role(Role.COMMIT, row)


async def owner_as_role_is_refused(
    verify: Callable[..., object], database_url: str, role: Role
) -> bool:
    """Log in as the database owner with `options=-c role=<role>`, as an attacker would."""
    url = f"{database_url}?options=-c%20role%3D{role.value}"
    engine = make_engine(url)
    try:
        await verify(engine, role)  # type: ignore[misc]
    except WrongRoleError:
        return True
    finally:
        await engine.dispose()
    return False


@pytest.mark.parametrize("role", [Role.TUTOR, Role.COMMIT, Role.GATEWAY, Role.ENROL])
async def test_an_owner_login_that_switches_to_the_role_is_refused(
    database_url: str, role: Role
) -> None:
    assert await owner_as_role_is_refused(verify_role, database_url, role)


async def test_the_owner_login_check_sees_a_verify_that_does_nothing(database_url: str) -> None:
    async def no_check(engine: object, role: Role) -> None:
        return None

    assert not await owner_as_role_is_refused(no_check, database_url, Role.TUTOR)


async def test_a_real_role_login_passes_the_check(database_url: str) -> None:
    engine = make_engine(role_url(database_url, Role.TUTOR))
    try:
        await verify_role(engine, Role.TUTOR)
    finally:
        await engine.dispose()


async def test_a_checkpointer_login_as_the_owner_in_the_role_is_refused(
    database_url: str,
) -> None:
    url = f"{database_url}?options=-c%20role%3Dsidis_checkpoint"
    with pytest.raises(WrongRoleError):
        async with open_checkpointer(url):
            pass


@contextmanager
def scratch_database(label: str) -> Iterator[str]:
    name = f"sidis_{label}_{dbenv.worktree_name()}"
    dbenv.create_database(name)
    try:
        yield name
    finally:
        dbenv.drop_database(name)


async def test_the_bot_refuses_to_start_when_the_checkpointer_tables_are_missing() -> None:
    with scratch_database("nockpt") as name:
        dbenv.migrate(name, checkpointer=False)
        with pytest.raises(CheckpointerNotReady, match="setup-checkpointer"):
            async with open_checkpointer(role_url(dbenv.database_url(name), Role.CHECKPOINT)):
                pass
        setup_checkpointer(dbenv.database_url(name))
        async with open_checkpointer(role_url(dbenv.database_url(name), Role.CHECKPOINT)):
            pass


async def test_the_bot_refuses_to_start_when_the_checkpointer_tables_are_behind() -> None:
    with scratch_database("behind") as name:
        dbenv.migrate(name)
        with psycopg.connect(f"dbname={name}", autocommit=True) as conn:
            conn.execute(
                "DELETE FROM langgraph.checkpoint_migrations WHERE v = %s",
                (checkpoint.LATEST_MIGRATION,),
            )
        with pytest.raises(CheckpointerNotReady):
            async with open_checkpointer(role_url(dbenv.database_url(name), Role.CHECKPOINT)):
                pass


def checkpoint_role_statements() -> list[tuple[str, str]]:
    return [
        ("CREATE TABLE langgraph.planted (x int)", "create a table"),
        ("TRUNCATE langgraph.checkpoints", "truncate"),
        (
            "CREATE TRIGGER planted BEFORE TRUNCATE ON langgraph.checkpoints "
            "FOR EACH STATEMENT EXECUTE FUNCTION pg_catalog.suppress_redundant_updates_trigger()",
            "plant a trigger",
        ),
        ("ALTER TABLE langgraph.checkpoints DISABLE TRIGGER ALL", "disable triggers"),
        ("DROP TABLE langgraph.checkpoints", "drop"),
        ("ALTER TABLE langgraph.checkpoints ADD COLUMN x int", "alter"),
    ]


@pytest.mark.parametrize(
    ("sql", "what"), checkpoint_role_statements(), ids=[w for _, w in checkpoint_role_statements()]
)
def test_the_checkpoint_role_cannot_do_more_than_dml(
    database_url: str, sql: str, what: str
) -> None:
    with psycopg.connect(
        role_url(database_url, Role.CHECKPOINT).replace("+psycopg", ""), autocommit=True
    ) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)  # type: ignore[arg-type]


def test_the_checkpoint_role_can_lock_and_delete_as_the_pruner_does(database_url: str) -> None:
    with psycopg.connect(
        role_url(database_url, Role.CHECKPOINT).replace("+psycopg", ""), autocommit=False
    ) as conn:
        conn.execute("SET LOCAL lock_timeout = '100ms'")
        conn.execute(
            "LOCK TABLE langgraph.checkpoint_blobs, langgraph.checkpoint_writes, "
            "langgraph.checkpoints IN SHARE ROW EXCLUSIVE MODE"
        )
        for table in ("checkpoint_blobs", "checkpoint_writes", "checkpoints"):
            conn.execute(f"DELETE FROM langgraph.{table} WHERE thread_id = 'none'")  # type: ignore[arg-type]
        conn.commit()


def test_a_fresh_database_and_an_upgraded_one_end_with_identical_acls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(str(dbenv.ROOT / "alembic.ini"))
    with scratch_database("fresh") as fresh, scratch_database("upgraded") as upgraded:
        dbenv.migrate(fresh)
        monkeypatch.setenv("DATABASE_URL", dbenv.database_url(upgraded))
        command.upgrade(config, "0004")
        setup_checkpointer(dbenv.database_url(upgraded))
        wide = acls(upgraded)
        assert has_grant(wide, "table", "public.conversation_turn", "sidis_commit", "UPDATE")
        command.upgrade(config, "head")
        setup_checkpointer(dbenv.database_url(upgraded))
        assert acls(fresh) == acls(upgraded)
        assert acls(fresh) != wide


def test_the_acl_comparison_sees_a_grant_that_only_one_database_has() -> None:
    with scratch_database("acla") as a, scratch_database("aclb") as b:
        dbenv.migrate(a)
        dbenv.migrate(b)
        with psycopg.connect(f"dbname={b}", autocommit=True) as conn:
            conn.execute("GRANT UPDATE (body) ON raw.turn_text TO sidis_raw")
        assert acls(a) != acls(b)


@pytest.mark.parametrize(
    "change",
    [
        "GRANT pg_read_all_data TO sidis_commit",
        "GRANT pg_read_all_data TO sidis_admin",
        "GRANT sidis_commit TO sidis_gateway",
        "ALTER ROLE sidis_commit BYPASSRLS CREATEROLE",
        "ALTER ROLE sidis_tutor SUPERUSER",
        "ALTER ROLE sidis_tutor CONNECTION LIMIT 1",
        "ALTER ROLE sidis_admin SET default_transaction_read_only = off",
        "ALTER ROLE sidis_commit SET statement_timeout = 1",
        "ALTER ROLE sidis_admin IN DATABASE {database} SET default_transaction_read_only = off",
        "ALTER ROLE sidis_admin RESET default_transaction_read_only",
        "GRANT SELECT ON session TO sidis_tutor",
    ],
)
def test_the_acl_guard_sees_a_change_to_a_role_it_must_watch(
    database_url: str, change: str
) -> None:
    """Each change runs in a transaction that is rolled back, so no test commits one."""
    with psycopg.connect(f"dbname={TEST_DB}") as conn:
        before = acl_rows(conn, RUN_SCOPE)
        conn.execute(change.format(database=TEST_DB))  # type: ignore[arg-type]
        assert acl_rows(conn, RUN_SCOPE) != before
        conn.rollback()
        assert acl_rows(conn, RUN_SCOPE) == before


def test_migration_0005_moves_tables_a_runtime_role_created_to_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(str(dbenv.ROOT / "alembic.ini"))
    owners = (
        "SELECT string_agg(DISTINCT tableowner, ',') FROM pg_tables WHERE schemaname = 'langgraph'"
    )
    with scratch_database("owned") as name:
        monkeypatch.setenv("DATABASE_URL", dbenv.database_url(name))
        command.upgrade(config, "0004")
        with psycopg.connect(
            f"dbname={name} user=sidis_checkpoint",
            autocommit=True,
            row_factory=dict_row,  # type: ignore[arg-type]
            options="-c search_path=langgraph",
        ) as conn:
            PostgresSaver(conn).setup()  # type: ignore[arg-type]
        with psycopg.connect(f"dbname={name}") as conn:
            assert conn.execute(owners).fetchone() == ("sidis_checkpoint",)  # type: ignore[arg-type]
            owner = conn.execute("SELECT current_user").fetchone()
        command.upgrade(config, "head")
        with psycopg.connect(f"dbname={name}") as conn:
            assert conn.execute(owners).fetchone() == owner  # type: ignore[arg-type]


def test_the_0007_downgrade_leaves_the_grants_of_0006_and_upgrade_narrows_them_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(str(dbenv.ROOT / "alembic.ini"))
    with scratch_database("at6") as at_0006, scratch_database("narrow") as narrowed:
        monkeypatch.setenv("DATABASE_URL", dbenv.database_url(at_0006))
        command.upgrade(config, "0006")
        setup_checkpointer(dbenv.database_url(at_0006))
        wide = acls(at_0006)
        assert has_grant(wide, "table", "public.session", "sidis_tutor", "SELECT")
        assert has_grant(wide, "table", "public.escalation_item", "sidis_commit", "UPDATE")
        dbenv.migrate(narrowed)
        head = acls(narrowed)
        assert head != wide
        monkeypatch.setenv("DATABASE_URL", dbenv.database_url(narrowed))
        command.downgrade(config, "0006")
        assert acls(narrowed) == wide
        command.upgrade(config, "head")
        assert acls(narrowed) == head


def test_migration_0004_reads_no_file() -> None:
    source = (dbenv.ROOT / "alembic" / "versions" / "0004_roles.py").read_text()
    assert "roles.sql" not in source
    assert not (dbenv.ROOT / "src" / "sidis" / "db" / "roles.sql").exists()


def test_the_bots_worst_case_connection_count_stays_within_the_budget() -> None:
    engine = make_engine("postgresql+psycopg:///x")
    assert engine.pool.size() == engine_module.POOL_SIZE  # type: ignore[attr-defined]
    assert engine.pool._max_overflow == engine_module.MAX_OVERFLOW  # type: ignore[attr-defined]
    admin = admin_engine("postgresql+psycopg:///x")
    assert admin.pool.size() == ADMIN_POOL_SIZE == 2  # type: ignore[attr-defined]
    assert admin.pool._max_overflow == 0  # type: ignore[attr-defined]
    per_engine = engine_module.POOL_SIZE + engine_module.MAX_OVERFLOW
    bot_engines = 3  # tutor, gateway and commit (commit also serves the raw role)
    ceiling = bot_engines * per_engine + checkpoint.POOL_SIZE + ADMIN_POOL_SIZE
    assert ceiling == 36
    assert ceiling <= 40


def test_a_downgrade_leaves_the_cluster_wide_raw_membership_for_other_databases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(str(dbenv.ROOT / "alembic.ini"))
    with scratch_database("down") as name:
        dbenv.migrate(name)
        monkeypatch.setenv("DATABASE_URL", dbenv.database_url(name))
        command.downgrade(config, "0004")
        with psycopg.connect(f"dbname={name}") as conn:
            row = conn.execute("SELECT pg_has_role('sidis_commit', 'sidis_raw', 'SET')").fetchone()
        assert row == (True,)
        command.upgrade(config, "head")

"""Add `sidis_admin`, the read-only operator bot's role, with column grants only.

Revision ID: 0006
Revises: 0005

The admin bot reads the open escalations and counts the last day's turns. It gets exactly the
columns those two queries select and nothing on `identity`, `raw` or `langgraph`. The role also
defaults every transaction to read-only. 0004 and 0005 are frozen; this migration adds the role.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

GRANTS_SQL = """
DO $$
BEGIN
    BEGIN
        CREATE ROLE sidis_admin LOGIN;
    EXCEPTION WHEN duplicate_object OR unique_violation THEN
        NULL;
    END;
    ALTER ROLE sidis_admin LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
END
$$;

ALTER ROLE sidis_admin SET default_transaction_read_only = on;

REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM sidis_admin;
REVOKE ALL ON SCHEMA identity, raw, langgraph FROM sidis_admin;

GRANT SELECT (learner_key, severity, status, created_at) ON escalation_item TO sidis_admin;
GRANT SELECT (created_at) ON conversation_turn TO sidis_admin;
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(GRANTS_SQL.replace("%", "%%"))


def downgrade() -> None:
    # The role belongs to the cluster and other databases use it: revoke this database's grants.
    op.execute(
        "REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM sidis_admin"
    )
    op.execute("REVOKE ALL ON SCHEMA identity, raw, langgraph FROM sidis_admin")

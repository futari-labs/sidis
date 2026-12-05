"""Create the database roles and grant each one its tables.

Revision ID: 0004
Revises: 0003
"""

from pathlib import Path

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ROLES_SQL = Path(__file__).resolve().parents[2] / "src" / "sidis" / "db" / "roles.sql"
ROLES = (
    "sidis_tutor",
    "sidis_commit",
    "sidis_enrol",
    "sidis_gateway",
    "sidis_checkpoint",
    "sidis_examiner",
)


def upgrade() -> None:
    op.get_bind().exec_driver_sql(ROLES_SQL.read_text().replace("%", "%%"))


def downgrade() -> None:
    # Roles belong to the cluster and other databases may use them: only drop this database's grants.
    names = ", ".join(ROLES)
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM {names}")
    op.execute(f"REVOKE ALL ON SCHEMA identity, raw, langgraph FROM {names}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA langgraph REVOKE ALL ON TABLES FROM {names}")

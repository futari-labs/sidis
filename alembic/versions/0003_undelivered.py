"""Add UNDELIVERED to turn_status.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

CHECK = "ck_turn_relevant_only_if_delivered"
CHECK_SQL = "NOT pedagogically_relevant OR turn_status = 'DELIVERED'"
OLD_VALUES = ("DRAFT", "DELIVERED", "REJECTED")


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE turn_status ADD VALUE IF NOT EXISTS 'UNDELIVERED'")


def downgrade() -> None:
    bind = op.get_bind()
    found = bind.execute(
        sa.text("SELECT count(*) FROM conversation_turn WHERE turn_status = 'UNDELIVERED'")
    ).scalar_one()
    if found:
        raise RuntimeError(
            f"refusing to downgrade: {found} UNDELIVERED turns exist and Postgres cannot "
            "drop an enum value from rows that use it"
        )
    values = ", ".join(f"'{v}'" for v in OLD_VALUES)
    op.drop_constraint(CHECK, "conversation_turn")
    op.execute("ALTER TYPE turn_status RENAME TO turn_status_old")
    op.execute(f"CREATE TYPE turn_status AS ENUM ({values})")
    op.execute(
        "ALTER TABLE conversation_turn ALTER COLUMN turn_status "
        "TYPE turn_status USING turn_status::text::turn_status"
    )
    op.execute("DROP TYPE turn_status_old")
    op.create_check_constraint(CHECK, "conversation_turn", CHECK_SQL)

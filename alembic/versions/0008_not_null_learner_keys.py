"""Enforce what the models declare: learner_key NOT NULL, and no generated Telegram ID.

Revision ID: 0008
Revises: 0007

0001 left `session.learner_key` and `identity.identity_map.learner_key` nullable, and gave
`identity.identity_map.telegram_user_id` a sequence default. The models declare the two keys NOT
NULL, and a Telegram ID must never be invented. Existing rows are checked first: a NULL key is
real data to repair by hand, so the migration stops with the row count and changes nothing.
0001 is frozen.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NOT_NULL_COLUMNS = (
    ("public", "session", "learner_key"),
    ("identity", "identity_map", "learner_key"),
)
SEQUENCE = "identity.identity_map_telegram_user_id_seq"


def upgrade() -> None:
    for schema, table, column in NOT_NULL_COLUMNS:
        op.execute(f"""
            DO $$
            DECLARE n bigint;
            BEGIN
                SELECT count(*) INTO n FROM {schema}.{table} WHERE {column} IS NULL;
                IF n > 0 THEN
                    RAISE EXCEPTION
                        '0008 cannot set {schema}.{table}.{column} NOT NULL: % row(s) have NULL. '
                        'Repair or delete them, then rerun the migration.', n;
                END IF;
            END $$
        """)
    for schema, table, column in NOT_NULL_COLUMNS:
        op.alter_column(table, column, nullable=False, schema=schema)
    op.alter_column("identity_map", "telegram_user_id", server_default=None, schema="identity")
    op.execute(f"DROP SEQUENCE IF EXISTS {SEQUENCE}")


def downgrade() -> None:
    op.execute(
        f"CREATE SEQUENCE IF NOT EXISTS {SEQUENCE} OWNED BY identity.identity_map.telegram_user_id"
    )
    op.execute(
        "ALTER TABLE identity.identity_map "
        f"ALTER COLUMN telegram_user_id SET DEFAULT nextval('{SEQUENCE}')"
    )
    for schema, table, column in NOT_NULL_COLUMNS:
        op.alter_column(table, column, nullable=True, schema=schema)

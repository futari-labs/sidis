"""Independent performance means no assistance at all.

Revision ID: 0010
Revises: 0009

docs/specs/schema.md defines `independent_performance` as "whether evaluated response required no
assistance on that task". A row claiming independent performance with any assistance other than
NONE contradicts itself. Existing rows are checked first: a violating row is real data to repair
by hand, so the migration stops with the row count and changes nothing.
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

NAME = "ck_evidence_independent_means_unassisted"
TABLE = "competence_evidence"
EXPRESSION = "NOT independent_performance OR assistance_level = 'NONE'"


def upgrade() -> None:
    op.execute(f"""
        DO $$
        DECLARE n bigint;
        BEGIN
            SELECT count(*) INTO n FROM {TABLE} WHERE NOT ({EXPRESSION});
            IF n > 0 THEN
                RAISE EXCEPTION
                    '0010 cannot add {NAME}: % row(s) of {TABLE} claim independent performance '
                    'with assistance. Repair or delete them, then rerun the migration.', n;
            END IF;
        END $$
    """)
    op.create_check_constraint(NAME, TABLE, EXPRESSION)


def downgrade() -> None:
    op.drop_constraint(NAME, TABLE)

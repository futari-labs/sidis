"""Make `ck_audit_reason_not_blank` reject every whitespace-only reason.

Revision ID: 0009
Revises: 0008

0002 used `btrim`, which strips only spaces, so a reason of tabs or newlines was stored while
`transition_is_traceable` (Python `str.strip`) rejected it. The new check lists the characters
`str.isspace` accepts, so the two agree and no locale setting changes the answer.
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

NAME = "ck_audit_reason_not_blank"
WHITESPACE = r"\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"


def upgrade() -> None:
    op.drop_constraint(NAME, "state_transition_audit")
    op.create_check_constraint(NAME, "state_transition_audit", f"reason ~ '[^{WHITESPACE}]'")


def downgrade() -> None:
    op.drop_constraint(NAME, "state_transition_audit")
    op.create_check_constraint(NAME, "state_transition_audit", "length(btrim(reason)) > 0")

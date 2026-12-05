"""Narrow `sidis_tutor` and `sidis_commit` to the grants a call site uses.

Revision ID: 0007
Revises: 0006

`load_state` reads only `learning_chunk` and `learner_chunk_state`, so `sidis_tutor` keeps SELECT
on those two. No call site updates `learner_chunk_state` or `escalation_item`, so `sidis_commit`
loses UPDATE on them and keeps INSERT. 0004 to 0006 are frozen. A later PR that needs a grant
adds it back in its own migration, with the call site that uses it.
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TUTOR_DROPPED = (
    "learner",
    "session",
    "conversation_turn",
    "sentinel_review",
    "consent_record",
    "competence_evidence",
    "affective_cue",
    "state_transition_audit",
    "escalation_item",
)
COMMIT_UPDATE_DROPPED = ("learner_chunk_state", "escalation_item")


def upgrade() -> None:
    op.execute(f"REVOKE SELECT ON {', '.join(TUTOR_DROPPED)} FROM sidis_tutor")
    op.execute(f"REVOKE UPDATE ON {', '.join(COMMIT_UPDATE_DROPPED)} FROM sidis_commit")


def downgrade() -> None:
    op.execute(f"GRANT SELECT ON {', '.join(TUTOR_DROPPED)} TO sidis_tutor")
    op.execute(f"GRANT UPDATE ON {', '.join(COMMIT_UPDATE_DROPPED)} TO sidis_commit")

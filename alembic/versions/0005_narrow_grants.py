"""Narrow every role to the privileges a call site uses, and add the `raw` role.

Revision ID: 0005
Revises: 0004

Revokes everything the runtime roles hold, then grants the exact list again, so a fresh database
and an upgraded one end with the same ACLs. The `langgraph` table grants come from
`sidis setup-checkpointer`, because the owner creates those tables after this migration.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

ROLES = (
    "sidis_tutor",
    "sidis_commit",
    "sidis_enrol",
    "sidis_gateway",
    "sidis_checkpoint",
    "sidis_examiner",
    "sidis_raw",
)

GRANTS_SQL = """
DO $$
BEGIN
    BEGIN
        CREATE ROLE sidis_raw NOLOGIN;
    EXCEPTION WHEN duplicate_object OR unique_violation THEN
        NULL;
    END;
    ALTER ROLE sidis_raw NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
END
$$;

DO $$
DECLARE
    leftover record;
BEGIN
    FOR leftover IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'langgraph' AND tableowner = 'sidis_checkpoint'
    LOOP
        EXECUTE format('ALTER TABLE langgraph.%I OWNER TO %I', leftover.tablename, current_user);
    END LOOP;
END
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM {roles};
REVOKE ALL ON SCHEMA identity, raw, langgraph FROM {roles};
ALTER DEFAULT PRIVILEGES IN SCHEMA langgraph REVOKE ALL ON TABLES FROM {roles};

GRANT SELECT ON
    learner, learning_chunk, session, conversation_turn, sentinel_review, consent_record,
    competence_evidence, learner_chunk_state, affective_cue, state_transition_audit,
    escalation_item
TO sidis_tutor;

GRANT SELECT ON session TO sidis_commit;
GRANT INSERT, UPDATE ON session, learner_chunk_state, escalation_item TO sidis_commit;
GRANT INSERT ON
    conversation_turn, sentinel_review, competence_evidence, affective_cue,
    state_transition_audit
TO sidis_commit;

GRANT USAGE ON SCHEMA raw TO sidis_raw;
GRANT INSERT ON raw.turn_text TO sidis_raw;
GRANT sidis_raw TO sidis_commit WITH INHERIT FALSE, SET TRUE;

GRANT USAGE ON SCHEMA identity TO sidis_enrol, sidis_gateway;
GRANT SELECT, INSERT, UPDATE ON learner, consent_record, identity.identity_map TO sidis_enrol;

GRANT SELECT ON identity.identity_map, consent_record TO sidis_gateway;

GRANT USAGE ON SCHEMA langgraph TO sidis_checkpoint;
""".format(roles=", ".join(ROLES))


def upgrade() -> None:
    op.get_bind().exec_driver_sql(GRANTS_SQL.replace("%", "%%"))


def downgrade() -> None:
    # Roles and their memberships belong to the cluster, and other databases use them: revoke only
    # this database's grants and leave `sidis_commit` a member of `sidis_raw`.
    names = ", ".join(ROLES)
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM {names}")
    op.execute(f"REVOKE ALL ON SCHEMA identity, raw, langgraph FROM {names}")

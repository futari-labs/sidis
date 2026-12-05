"""Create the database roles and grant each one its tables.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Frozen: 0005 narrows these grants. A change to a grant goes in a new migration, never here.
ROLES_SQL = """
-- Database roles and grants. Applied by alembic/versions/0004_roles.py; safe to rerun.
-- Roles are cluster-wide, so every statement here must tolerate another database having
-- created them already. A table that no grant below names is readable by nobody but its owner.

DO $$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'sidis_tutor', 'sidis_commit', 'sidis_enrol', 'sidis_gateway',
        'sidis_checkpoint', 'sidis_examiner'
    ] LOOP
        BEGIN
            EXECUTE format('CREATE ROLE %I LOGIN', role_name);
        EXCEPTION WHEN duplicate_object OR unique_violation THEN
            NULL;
        END;
        EXECUTE format(
            'ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
            role_name
        );
    END LOOP;
END
$$;

REVOKE ALL ON SCHEMA identity, raw, langgraph FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw FROM
    sidis_tutor, sidis_commit, sidis_enrol, sidis_gateway, sidis_checkpoint, sidis_examiner;

-- sidis_tutor: reads learner state for the agent nodes. Writes nothing.
GRANT SELECT ON
    learner, learning_chunk, session, conversation_turn, sentinel_review, consent_record,
    competence_evidence, learner_chunk_state, affective_cue, state_transition_audit,
    escalation_item
TO sidis_tutor;

-- sidis_commit: the only writer of turn and learner state. It never touches learner,
-- consent_record or identity. The three append-only tables get INSERT and nothing else.
GRANT USAGE ON SCHEMA raw TO sidis_commit;
GRANT SELECT ON
    learning_chunk, session, conversation_turn, sentinel_review, competence_evidence,
    learner_chunk_state, affective_cue, state_transition_audit, escalation_item, raw.turn_text
TO sidis_commit;
GRANT INSERT, UPDATE ON
    session, conversation_turn, sentinel_review, learner_chunk_state, escalation_item,
    raw.turn_text
TO sidis_commit;
GRANT INSERT ON competence_evidence, affective_cue, state_transition_audit TO sidis_commit;

-- sidis_enrol: enrolment writes the three tables of decision 9 and reads them to stay idempotent.
GRANT USAGE ON SCHEMA identity TO sidis_enrol, sidis_gateway;
GRANT SELECT, INSERT, UPDATE ON learner, consent_record, identity.identity_map TO sidis_enrol;

-- sidis_gateway: resolves a Telegram ID to a learner and checks consent. Reads only.
GRANT SELECT ON identity.identity_map, consent_record TO sidis_gateway;

-- sidis_checkpoint: LangGraph's checkpointer creates, writes and prunes its own schema.
GRANT USAGE, CREATE ON SCHEMA langgraph TO sidis_checkpoint;
GRANT ALL ON ALL TABLES IN SCHEMA langgraph TO sidis_checkpoint;
ALTER DEFAULT PRIVILEGES IN SCHEMA langgraph GRANT ALL ON TABLES TO sidis_checkpoint;

-- sidis_examiner: the Examiner's own store comes with its spec. It gets nothing here.
"""
ROLES = (
    "sidis_tutor",
    "sidis_commit",
    "sidis_enrol",
    "sidis_gateway",
    "sidis_checkpoint",
    "sidis_examiner",
)


def upgrade() -> None:
    op.get_bind().exec_driver_sql(ROLES_SQL.replace("%", "%%"))


def downgrade() -> None:
    # Roles belong to the cluster and other databases use them: revoke only this database's grants.
    names = ", ".join(ROLES)
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public, identity, raw, langgraph FROM {names}")
    op.execute(f"REVOKE ALL ON SCHEMA identity, raw, langgraph FROM {names}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA langgraph REVOKE ALL ON TABLES FROM {names}")

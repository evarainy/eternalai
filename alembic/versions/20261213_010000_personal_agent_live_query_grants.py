"""Add per-recipient live query grants and inbox authorization snapshots."""

from alembic import op

revision = "20261213_010000"
down_revision = "20261212_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.personal_agent_query_grants (
            grant_id UUID PRIMARY KEY,
            agent_id UUID NOT NULL REFERENCES public.personal_agents(agent_id),
            grantee_binding_id UUID NOT NULL REFERENCES public.im_account_bindings(binding_id),
            grantee_binding_version BYTEA NOT NULL,
            source_system TEXT NOT NULL CHECK (
                source_system IN ('u8', 'oa', 'zhyw', 'zhzx', 'menjin', 'erp', 'tijian')
            ),
            allowed_capabilities JSONB NOT NULL CHECK (
                CASE WHEN jsonb_typeof(allowed_capabilities) = 'array'
                THEN jsonb_array_length(allowed_capabilities) > 0
                     AND NOT jsonb_path_exists(
                         allowed_capabilities, '$[*] ? (@.type() != "string" || @ == "")'
                     )
                ELSE false END
            ),
            scope_constraints JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (
                jsonb_typeof(scope_constraints) = 'object'
                AND (scope_constraints = '{}'::jsonb OR CASE source_system
                    WHEN 'u8' THEN scope_constraints - 'fiscal_year' = '{}'::jsonb
                      AND jsonb_typeof(scope_constraints->'fiscal_year') = 'string'
                      AND scope_constraints->>'fiscal_year' ~ '^[0-9]{4}$'
                    WHEN 'erp' THEN scope_constraints - 'dept' = '{}'::jsonb
                      AND jsonb_typeof(scope_constraints->'dept') = 'string'
                      AND char_length(scope_constraints->>'dept') BETWEEN 1 AND 32
                      AND btrim(scope_constraints->>'dept') <> ''
                    ELSE false END)
            ),
            owner_source_binding_version TEXT NOT NULL CHECK (owner_source_binding_version <> ''),
            owner_binding_proof_encrypted BYTEA NULL CHECK (
                (source_system = 'zhyw') = (owner_binding_proof_encrypted IS NOT NULL)
            ),
            created_at TIMESTAMPTZ NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL CHECK (expires_at > created_at),
            revoked_at TIMESTAMPTZ NULL
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX ux_personal_agent_active_query_grant
        ON public.personal_agent_query_grants (agent_id, grantee_binding_id, source_system)
        WHERE revoked_at IS NULL
    """)
    op.execute("""
        CREATE INDEX ix_personal_agent_query_grants_agent_grantee
        ON public.personal_agent_query_grants (agent_id, grantee_binding_id, created_at DESC)
    """)
    op.execute("""
        ALTER TABLE public.im_inbox
            ADD COLUMN query_grant_ids UUID[],
            ADD COLUMN used_material_grant_id UUID
                REFERENCES public.personal_agent_grants(grant_id),
            ADD COLUMN used_query_grant_ids UUID[],
            ADD COLUMN answer_mode TEXT CHECK (answer_mode IN ('material', 'live_query', 'hybrid'))
    """)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE public.personal_agent_query_grants, public.im_inbox IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.personal_agent_query_grants)
               OR EXISTS (
                   SELECT 1 FROM public.im_inbox
                   WHERE query_grant_ids IS NOT NULL OR used_material_grant_id IS NOT NULL
                      OR used_query_grant_ids IS NOT NULL OR answer_mode IS NOT NULL
               )
            THEN
                RAISE EXCEPTION 'personal agent live query data prevents downgrade';
            END IF;
        END;
        $$
    """)
    op.execute("""
        ALTER TABLE public.im_inbox
            DROP COLUMN answer_mode,
            DROP COLUMN used_query_grant_ids,
            DROP COLUMN used_material_grant_id,
            DROP COLUMN query_grant_ids
    """)
    op.drop_table("personal_agent_query_grants", schema="public")

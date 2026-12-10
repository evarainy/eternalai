"""Create AI schedules and their run ledger."""

from alembic import op

revision = "20261211_010000"
down_revision = "20261210_003000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ai_scheduled_tasks (
            schedule_id UUID PRIMARY KEY,
            tenant_id TEXT NOT NULL CHECK (length(btrim(tenant_id)) > 0),
            owner_ai_user_id TEXT NOT NULL CHECK (length(btrim(owner_ai_user_id)) > 0),
            name TEXT NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
            enabled BOOLEAN NOT NULL DEFAULT true,
            frequency TEXT NOT NULL CHECK (frequency IN ('daily', 'weekly')),
            weekdays SMALLINT[] NOT NULL CHECK (
                cardinality(weekdays) BETWEEN 1 AND 7
                AND weekdays <@ ARRAY[1,2,3,4,5,6,7]::SMALLINT[]
            ),
            run_time TIME NOT NULL CHECK (EXTRACT(SECOND FROM run_time) = 0),
            next_run_at TIMESTAMPTZ,
            target_type TEXT NOT NULL CHECK (
                target_type IN ('work_dispatch_progress', 'zhzx_duty_status', 'user_skill')
            ),
            target_config JSONB NOT NULL DEFAULT '{}'::jsonb
                CHECK (jsonb_typeof(target_config) = 'object'),
            remind_condition TEXT NOT NULL DEFAULT 'on_issue' CHECK (
                remind_condition IN ('on_issue', 'always')
            ),
            notify_in_app BOOLEAN NOT NULL DEFAULT true,
            notify_im BOOLEAN NOT NULL DEFAULT false,
            im_recipient_ai_user_id TEXT,
            im_provider TEXT,
            im_instance_id TEXT,
            im_realm_id TEXT,
            im_initiator_binding_id UUID,
            im_initiator_mapping_version BYTEA CHECK (
                im_initiator_mapping_version IS NULL
                OR octet_length(im_initiator_mapping_version) = 32
            ),
            im_recipient_binding_id UUID,
            im_recipient_mapping_version BYTEA CHECK (
                im_recipient_mapping_version IS NULL
                OR octet_length(im_recipient_mapping_version) = 32
            ),
            action_confirmed_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (notify_in_app OR notify_im),
            CHECK (
                (notify_im = false
                 AND im_recipient_ai_user_id IS NULL
                 AND im_provider IS NULL AND im_instance_id IS NULL AND im_realm_id IS NULL
                 AND im_initiator_binding_id IS NULL AND im_initiator_mapping_version IS NULL
                 AND im_recipient_binding_id IS NULL AND im_recipient_mapping_version IS NULL)
                OR
                (notify_im = true
                 AND im_recipient_ai_user_id IS NOT NULL
                 AND length(btrim(im_recipient_ai_user_id)) > 0
                 AND im_provider IS NOT NULL AND im_instance_id IS NOT NULL
                 AND im_realm_id IS NOT NULL
                 AND im_initiator_binding_id IS NOT NULL
                 AND im_initiator_mapping_version IS NOT NULL
                 AND im_recipient_binding_id IS NOT NULL
                 AND im_recipient_mapping_version IS NOT NULL)
            ),
            CHECK ((enabled = false AND next_run_at IS NULL)
                   OR (enabled = true AND next_run_at IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE INDEX ix_ai_scheduled_tasks_owner
            ON ai_scheduled_tasks (tenant_id, owner_ai_user_id, created_at DESC, schedule_id DESC)
    """)
    op.execute("""
        CREATE INDEX ix_ai_scheduled_tasks_due
            ON ai_scheduled_tasks (next_run_at) WHERE enabled = true AND next_run_at IS NOT NULL
    """)
    op.execute("""
        CREATE TABLE ai_schedule_runs (
            run_id UUID PRIMARY KEY,
            schedule_id UUID NOT NULL REFERENCES ai_scheduled_tasks(schedule_id) ON DELETE CASCADE,
            tenant_id TEXT NOT NULL CHECK (length(btrim(tenant_id)) > 0),
            owner_ai_user_id TEXT NOT NULL CHECK (length(btrim(owner_ai_user_id)) > 0),
            trigger_source TEXT NOT NULL CHECK (trigger_source IN ('scheduled', 'manual')),
            window_key TEXT NOT NULL CHECK (char_length(window_key) BETWEEN 1 AND 80),
            scheduled_for TIMESTAMPTZ,
            data_date DATE,
            action_confirmed_at TIMESTAMPTZ NOT NULL,
            queue_job_id BIGINT,
            claim_token UUID,
            status TEXT NOT NULL CHECK (
                status IN ('queued', 'running', 'ok', 'issue_detected',
                           'credential_invalid', 'failed', 'cancelled')
            ),
            summary TEXT NOT NULL DEFAULT '' CHECK (char_length(summary) <= 500),
            metrics JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metrics) = 'object'),
            error_code TEXT,
            in_app_status TEXT NOT NULL DEFAULT 'not_needed' CHECK (
                in_app_status IN ('not_needed', 'delivered', 'acknowledged')
            ),
            im_status TEXT NOT NULL DEFAULT 'not_needed' CHECK (
                im_status IN ('not_needed', 'sending', 'sent', 'failed',
                              'skipped_unconfigured', 'unknown')
            ),
            im_attempt_id UUID,
            im_attempt_started_at TIMESTAMPTZ,
            im_remote_message_id TEXT,
            im_error_code TEXT,
            acknowledged_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ,
            CONSTRAINT uq_ai_schedule_runs_window UNIQUE (schedule_id, trigger_source, window_key)
        )
    """)
    op.execute("""
        CREATE INDEX ix_ai_schedule_runs_schedule_created
            ON ai_schedule_runs (tenant_id, owner_ai_user_id, schedule_id,
                                 created_at DESC, run_id DESC)
    """)
    op.execute("""
        CREATE INDEX ix_ai_schedule_runs_unread
            ON ai_schedule_runs (tenant_id, owner_ai_user_id, created_at DESC)
            WHERE in_app_status = 'delivered'
    """)
    op.execute("""
        CREATE INDEX ix_ai_schedule_runs_active
            ON ai_schedule_runs (status, created_at) WHERE status IN ('queued', 'running')
    """)


def downgrade() -> None:
    op.drop_table("ai_schedule_runs")
    op.drop_table("ai_scheduled_tasks")

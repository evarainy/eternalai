"""Serialize personal memory changes and deduplicate accepted requests."""

from alembic import op

revision = "20270101_030000"
down_revision = "20270101_020000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE user_memories ADD COLUMN last_request_seq BIGINT NOT NULL DEFAULT 0
    """)
    op.execute("""
        CREATE TABLE user_memory_requests (
            request_seq BIGINT NOT NULL,
            tenant_id TEXT NOT NULL,
            ai_user_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            client_request_id TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'skipped'
                CHECK (outcome IN ('applied', 'noop', 'skipped')),
            noop_categories TEXT[] NOT NULL DEFAULT '{}',
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, ai_user_id, request_seq),
            UNIQUE (tenant_id, ai_user_id, session_id, client_request_id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_user_memory_requests_owner_noop
        ON user_memory_requests (tenant_id, ai_user_id, request_seq)
        WHERE outcome = 'noop' AND cardinality(noop_categories) > 0
    """)


def downgrade() -> None:
    op.execute("DROP TABLE user_memory_requests")
    op.execute("ALTER TABLE user_memories DROP COLUMN last_request_seq")

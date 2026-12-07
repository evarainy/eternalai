"""Persist desk memos with tenant and user ownership."""

from alembic import op

revision = "20261207_190000"
down_revision = "20261120_140000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE desk_memos (
    id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    ai_user_id TEXT NOT NULL,
    content TEXT NOT NULL CONSTRAINT ck_desk_memos_content
        CHECK (char_length(content) BETWEEN 1 AND 500),
    tag TEXT NOT NULL DEFAULT '' CONSTRAINT ck_desk_memos_tag
        CHECK (char_length(tag) <= 20),
    done BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)""")
    op.execute("""CREATE INDEX ix_desk_memos_owner_created
    ON desk_memos (tenant_id, ai_user_id, created_at DESC, id DESC)""")


def downgrade() -> None:
    op.execute("DROP TABLE desk_memos")

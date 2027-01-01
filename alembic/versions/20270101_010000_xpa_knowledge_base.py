"""Tenant-local immutable knowledge versions and active pointer."""

from alembic import op

revision = "20270101_010000"
down_revision = "20261229_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE knowledge_versions (
            tenant_id text NOT NULL, version_id text NOT NULL, digest text NOT NULL,
            status text NOT NULL CHECK (status IN ('draft','published','archived')),
            entries jsonb NOT NULL, created_by text NOT NULL,
            created_at timestamptz NOT NULL, published_at timestamptz,
            PRIMARY KEY (tenant_id, version_id)
        )
    """)
    op.execute("CREATE INDEX knowledge_created ON knowledge_versions (tenant_id,created_at DESC)")
    op.execute("""
        CREATE TABLE knowledge_active_versions (
            tenant_id text PRIMARY KEY, version_id text NOT NULL,
            FOREIGN KEY (tenant_id, version_id)
                REFERENCES knowledge_versions (tenant_id, version_id)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE knowledge_active_versions")
    op.execute("DROP TABLE knowledge_versions")

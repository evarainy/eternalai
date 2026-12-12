"""Organization-wide publications of immutable personal skill versions."""

import sqlalchemy as sa

from alembic import op

revision = "20261212_010000"
down_revision = "20261211_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE org_shared_skills (
    tenant_id TEXT NOT NULL CHECK (btrim(tenant_id) <> ''),
    skill_id UUID NOT NULL,
    published_version INTEGER NOT NULL CHECK (published_version >= 1),
    display_name TEXT NOT NULL
        CHECK (btrim(display_name) <> '' AND char_length(btrim(display_name)) <= 40),
    author_display_name TEXT NOT NULL CHECK (
        btrim(author_display_name) <> '' AND char_length(btrim(author_display_name)) <= 80
    ),
    author_department_name TEXT CHECK (
        author_department_name IS NULL OR char_length(btrim(author_department_name)) <= 80
    ),
    status TEXT NOT NULL CHECK (status IN ('published', 'unpublished', 'removed_by_admin')),
    removed_reason TEXT CHECK (removed_reason IS NULL OR char_length(btrim(removed_reason)) <= 200),
    removed_by_user_id TEXT,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, skill_id),
    FOREIGN KEY (tenant_id, skill_id, published_version)
        REFERENCES user_skill_versions (tenant_id, skill_id, version) ON DELETE RESTRICT,
    CHECK ((status = 'removed_by_admin') = (removed_by_user_id IS NOT NULL))
)""")
    op.execute(
        "CREATE INDEX ix_org_shared_skills_tenant_status_updated "
        "ON org_shared_skills (tenant_id, status, updated_at DESC)"
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE org_shared_skills IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(
        sa.text("SELECT EXISTS(SELECT 1 FROM org_shared_skills)")
    ).scalar_one():
        raise RuntimeError("org_shared_skills_downgrade_irreversible: table is not empty")
    op.execute("DROP TABLE org_shared_skills")

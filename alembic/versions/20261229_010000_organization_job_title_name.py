"""Store the plain text job title for each department membership."""

from alembic import op

revision = "20261229_010000"
down_revision = "20261213_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE organization_user_memberships
        ADD COLUMN job_title_name TEXT NULL,
        ADD CONSTRAINT ck_org_membership_job_title_name CHECK (
            job_title_name IS NULL OR (
                char_length(job_title_name) BETWEEN 1 AND 100
                AND job_title_name !~ '^[[:space:]]|[[:space:]]$'
                AND job_title_name !~ '[[:cntrl:]<>]'
            )
        )
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE organization_user_memberships
        DROP CONSTRAINT ck_org_membership_job_title_name,
        DROP COLUMN job_title_name
    """)

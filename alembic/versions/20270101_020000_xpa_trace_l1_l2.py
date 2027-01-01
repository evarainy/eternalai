"""Independent run receipts, append-only notes and optional encrypted retention."""

from alembic import op

revision = "20270101_020000"
down_revision = "20270101_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE trace_run_manifests (
            tenant_id text NOT NULL, run_id text NOT NULL, start_receipt text NOT NULL,
            plan_digest text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(),
            attempts jsonb NOT NULL DEFAULT '[]', finalized_at timestamptz,
            completeness_status text CHECK (completeness_status IN ('complete','incomplete')),
            PRIMARY KEY (tenant_id,run_id), UNIQUE (tenant_id,start_receipt)
        )
    """)
    op.execute("""
        CREATE TABLE trace_review_notes (
            tenant_id text NOT NULL, run_id text NOT NULL, note_id text PRIMARY KEY,
            author text NOT NULL, note text NOT NULL, created_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE INDEX trace_notes_by_run ON trace_review_notes (tenant_id,run_id,created_at)
    """)
    op.execute("""
        CREATE TABLE trace_l2_grants (
            tenant_id text NOT NULL, grant_id text NOT NULL, run_id text NOT NULL,
            granted_by text NOT NULL, authorized_reviewers jsonb NOT NULL,
            expires_at timestamptz NOT NULL, revoked_at timestamptz,
            PRIMARY KEY (tenant_id,grant_id)
        )
    """)
    op.execute("CREATE INDEX trace_grant_expiry ON trace_l2_grants (expires_at)")
    op.execute("""
        CREATE TABLE trace_l2_details (
            tenant_id text NOT NULL, grant_id text NOT NULL, detail_id text PRIMARY KEY,
            nonce bytea NOT NULL, ciphertext bytea NOT NULL,
            FOREIGN KEY (tenant_id,grant_id) REFERENCES trace_l2_grants (tenant_id,grant_id)
        )
    """)
    op.execute("CREATE INDEX trace_details_grant ON trace_l2_details (tenant_id,grant_id)")
    op.execute("""
        CREATE TABLE trace_l2_destruction_audits (
            audit_id text PRIMARY KEY, destroyed_count bigint NOT NULL,
            verified_zero_remaining boolean NOT NULL, destroyed_at timestamptz NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE trace_l2_destruction_audits")
    op.execute("DROP TABLE trace_l2_details")
    op.execute("DROP TABLE trace_l2_grants")
    op.execute("DROP TABLE trace_review_notes")
    op.execute("DROP TABLE trace_run_manifests")

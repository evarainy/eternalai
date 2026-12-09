"""Allow independently registered comprehensive-business and access-control readers."""

from alembic import op

revision = "20261208_090000"
down_revision = "20261207_190000"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_capabilities_target_system"
_TABLE = "capabilities"


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        _TABLE,
        "target_system IS NULL OR target_system IN "
        "('oa','u8','hikvision_ivms','business_platform','zhyw','menjin')",
    )


def downgrade() -> None:
    # If any new-target entries remain, PostgreSQL rejects the old constraint.
    # Transactional DDL preserves the current constraint and all Registry rows.
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        _TABLE,
        "target_system IS NULL OR target_system IN "
        "('oa','u8','hikvision_ivms','business_platform')",
    )

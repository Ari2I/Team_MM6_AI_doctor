"""Явные capability-права для данных пилота."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "h8i9j0k1l2m3"
down_revision: str = "g7h8i9j0k1l2"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.create_table(
        "user_capabilities",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capability", sa.Text(), nullable=False),
        sa.Column("granted_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "granted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["granted_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "capability", name="uq_user_capability"),
        sa.CheckConstraint(
            "capability IN ("
            "'test_data:write', 'test_data:read', 'test_data:export', 'test_data:purge'"
            ")",
            name="ck_user_capability_name",
        ),
    )
    op.create_index("ix_user_capabilities_user", "user_capabilities", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_user_capabilities_user", table_name="user_capabilities")
    op.drop_table("user_capabilities")

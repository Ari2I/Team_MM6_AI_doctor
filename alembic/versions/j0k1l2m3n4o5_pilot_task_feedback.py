"""Итоговая обратная связь тестировщика по попытке пилота."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "j0k1l2m3n4o5"
down_revision: str = "i9j0k1l2m3n4"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.create_table(
        "pilot_task_feedback",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("example_code", sa.String(128), nullable=False),
        sa.Column("example_version", sa.String(64), nullable=False),
        sa.Column("helped", sa.String(32), nullable=True),
        sa.Column("completion_stage", sa.String(64), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["pilot_attempts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_pilot_feedback_rating"
        ),
    )
    op.create_index(
        "ix_pilot_feedback_attempt_created", "pilot_task_feedback", ["attempt_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_pilot_feedback_attempt_created", table_name="pilot_task_feedback")
    op.drop_table("pilot_task_feedback")

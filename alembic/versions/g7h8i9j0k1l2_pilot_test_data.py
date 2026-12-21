"""ADR 0002 A1: metadata-only pilot attempts, events and evaluations."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "g7h8i9j0k1l2"
down_revision: str = "f2a3b4c5d6e7"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.create_table(
        "pilot_attempts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("pilot_id", sa.String(128), nullable=False),
        sa.Column("participant_alias", sa.String(128), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("example_code", sa.String(128), nullable=False),
        sa.Column("example_version", sa.String(64), nullable=False),
        sa.Column("retry_of", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["session_id"], ["user_sessions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["retry_of"], ["pilot_attempts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "char_length(example_code) <= 128", name="ck_pilot_attempt_example_code"
        ),
        sa.CheckConstraint(
            "char_length(example_version) <= 64", name="ck_pilot_attempt_example_version"
        ),
        sa.CheckConstraint("char_length(outcome) <= 32", name="ck_pilot_attempt_outcome"),
    )
    op.create_index(
        "ix_pilot_attempts_actor_started", "pilot_attempts", ["actor_user_id", "started_at"]
    )

    op.create_table(
        "pilot_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("catalog_version", sa.String(16), nullable=False),
        sa.Column("event_name", sa.String(64), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=True),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "payload", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["pilot_attempts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("attempt_id", "event_id", name="uq_pilot_events_attempt_event"),
        sa.CheckConstraint("char_length(event_name) <= 64", name="ck_pilot_event_name"),
        sa.CheckConstraint("char_length(source) <= 32", name="ck_pilot_event_source"),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="ck_pilot_event_payload_object"
        ),
    )
    op.create_index(
        "ix_pilot_events_attempt_sequence", "pilot_events", ["attempt_id", "sequence_no"]
    )
    op.create_index("ix_pilot_events_created_at", "pilot_events", ["created_at"])

    op.create_table(
        "pilot_evaluations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("example_code", sa.String(128), nullable=False),
        sa.Column("example_version", sa.String(64), nullable=False),
        sa.Column("pair_code", sa.String(128), nullable=False),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("diagnosis_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("item_check_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("result_fingerprint", sa.String(64), nullable=True),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("category", sa.String(32), nullable=True),
        sa.Column("shown_category", sa.String(32), nullable=True),
        sa.Column("ai_rule_category", sa.String(32), nullable=True),
        sa.Column("ai_proposed_category", sa.String(32), nullable=True),
        sa.Column("classification_basis", sa.String(32), nullable=True),
        sa.Column("conflict", sa.Boolean(), nullable=True),
        sa.Column("evidence_status", sa.String(32), nullable=True),
        sa.Column("review_required", sa.Boolean(), nullable=True),
        sa.Column("empty_category_reason", sa.String(64), nullable=True),
        sa.Column("generation_mode", sa.String(32), nullable=True),
        sa.Column("backend_revision", sa.String(40), nullable=True),
        sa.Column("ai_revision", sa.String(40), nullable=True),
        sa.Column("reference_version", sa.String(128), nullable=True),
        sa.Column("seen_before", sa.Boolean(), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("a_citation_explicit", sa.String(32), nullable=True),
        sa.Column("helped", sa.String(32), nullable=True),
        sa.Column("completion_stage", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["pilot_attempts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["user_sessions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["item_id"], ["application_items.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["diagnosis_id"], ["application_diagnoses.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["item_check_id"], ["item_checks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("char_length(phase) <= 32", name="ck_pilot_evaluation_phase"),
        sa.CheckConstraint(
            "rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_pilot_evaluation_rating"
        ),
        sa.CheckConstraint("char_length(reason_code) <= 64", name="ck_pilot_evaluation_reason"),
    )
    op.create_index(
        "ix_pilot_evaluations_attempt_pair", "pilot_evaluations", ["attempt_id", "pair_code"]
    )

    op.create_table(
        "pilot_pipeline_traces",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("trace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("item_check_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("catalog_version", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("backend_revision", sa.String(40), nullable=True),
        sa.Column("ai_revision", sa.String(40), nullable=True),
        sa.Column("reference_version", sa.String(128), nullable=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("needs_review", sa.Boolean(), nullable=True),
        sa.Column("review_reason", sa.String(64), nullable=True),
        sa.Column("source", sa.String(128), nullable=True),
        sa.Column("category", sa.String(32), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column(
            "sent_field_names",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["pilot_attempts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["item_check_id"], ["item_checks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("char_length(stage) <= 64", name="ck_pilot_trace_stage"),
        sa.CheckConstraint(
            "status IN ('started', 'completed', 'fallback', 'error')",
            name="ck_pilot_trace_status",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(sent_field_names) = 'array'", name="ck_pilot_trace_fields"
        ),
    )
    op.create_index(
        "ix_pilot_traces_attempt_created", "pilot_pipeline_traces", ["attempt_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_pilot_traces_attempt_created", table_name="pilot_pipeline_traces")
    op.drop_table("pilot_pipeline_traces")
    op.drop_index("ix_pilot_evaluations_attempt_pair", table_name="pilot_evaluations")
    op.drop_table("pilot_evaluations")
    op.drop_index("ix_pilot_events_created_at", table_name="pilot_events")
    op.drop_index("ix_pilot_events_attempt_sequence", table_name="pilot_events")
    op.drop_table("pilot_events")
    op.drop_index("ix_pilot_attempts_actor_started", table_name="pilot_attempts")
    op.drop_table("pilot_attempts")

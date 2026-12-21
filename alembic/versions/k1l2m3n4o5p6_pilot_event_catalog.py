"""Версионируемый каталог UX-событий пилота."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "k1l2m3n4o5p6"
down_revision: str = "j0k1l2m3n4o5"
branch_labels: None = None
depends_on: None = None


EVENTS = (
    ("app.file_selected", "Выбран файл", []),
    ("app.upload_started", "Начата загрузка", []),
    ("app.upload_succeeded", "Загрузка завершена", ["duration_ms"]),
    ("app.upload_failed", "Загрузка завершилась ошибкой", ["error_code"]),
    ("app.card_opened", "Открыта карточка", ["application_id"]),
    ("app.ai_report_opened", "Открыт AI-отчёт", ["application_id", "available"]),
    ("app.review_opened", "Открыта пара для просмотра", ["item_row", "pair", "automatic"]),
    ("app.review_submitted", "Отправлена оценка пары", ["item_check_id", "rating"]),
    ("app.citation_opened", "Открыта ссылка на цитату", ["pair"]),
    ("app.source_clicked", "Открыт источник", ["pair", "source", "copy"]),
    ("app.report_requested", "Запрошен Excel-отчёт", ["application_id"]),
    ("app.report_received", "Excel-отчёт получен", ["duration_ms"]),
    ("app.cancelled", "Операция отменена", []),
    ("app.completed", "Завершена оценка", ["level", "phase"]),
    ("app.retry_started", "Начат повтор", ["target"]),
    ("app.notice_seen", "Уведомление показано", ["notice_version"]),
    ("app.participation_confirmed", "Участие подтверждено", []),
    ("app.participation_declined", "Участие отклонено", []),
    (
        "app.request_failed",
        "Запрос завершился ошибкой",
        ["error_code", "route_name", "status_class"],
    ),
)


def upgrade() -> None:
    op.create_table(
        "pilot_event_catalog",
        sa.Column("catalog_version", sa.String(16), nullable=False),
        sa.Column("event_name", sa.String(64), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("description", sa.String(256), nullable=False),
        sa.Column(
            "allowed_payload_keys",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("catalog_version", "event_name"),
        sa.CheckConstraint("char_length(catalog_version) <= 16", name="ck_pilot_catalog_version"),
        sa.CheckConstraint("char_length(event_name) <= 64", name="ck_pilot_catalog_event_name"),
        sa.CheckConstraint(
            "jsonb_typeof(allowed_payload_keys) = 'array'", name="ck_pilot_catalog_keys"
        ),
    )
    op.bulk_insert(
        sa.table(
            "pilot_event_catalog",
            sa.column("catalog_version", sa.String),
            sa.column("event_name", sa.String),
            sa.column("source", sa.String),
            sa.column("description", sa.String),
            sa.column("allowed_payload_keys", postgresql.JSONB),
        ),
        [
            {
                "catalog_version": "ux.1",
                "event_name": name,
                "source": "frontend",
                "description": description,
                "allowed_payload_keys": keys,
            }
            for name, description, keys in EVENTS
        ],
    )
    op.create_foreign_key(
        "fk_pilot_event_catalog",
        "pilot_events",
        "pilot_event_catalog",
        ["catalog_version", "event_name"],
        ["catalog_version", "event_name"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_pilot_event_catalog", "pilot_events", type_="foreignkey")
    op.drop_table("pilot_event_catalog")

"""Dry-run и явная очистка просроченных данных пилота."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from uuid import UUID

from app.config import get_test_data_settings
from app.services.audit import write_pilot_admin_event
from app.services.capabilities import has_capability
from app.services.pilot_retention import purge_expired, retention_cutoff, retention_dry_run


def main() -> int:
    parser = argparse.ArgumentParser(description="Очистить просроченные данные пилота.")
    parser.add_argument("--before", help="UTC ISO-время, до которого удалить данные")
    parser.add_argument("--execute", action="store_true", help="Применить удаление")
    parser.add_argument("--actor-user-id", help="UUID пользователя с test_data:purge для --execute")
    args = parser.parse_args()
    settings = get_test_data_settings()
    before = (
        datetime.fromisoformat(args.before)
        if args.before
        else retention_cutoff(settings.retention_days)
    )
    if before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    from app.db.session import SessionLocal

    with SessionLocal() as session:
        actor_user_id = None
        if args.execute:
            try:
                actor_user_id = UUID(args.actor_user_id or "")
            except ValueError:
                parser.error("Для --execute нужен корректный --actor-user-id.")
            if not has_capability(session, actor_user_id, "test_data:purge"):
                parser.error("У пользователя нет права test_data:purge.")
        result = (
            purge_expired(session, before) if args.execute else retention_dry_run(session, before)
        )
        if args.execute:
            write_pilot_admin_event(session, "test_data.purged", actor_user_id=actor_user_id)
            session.commit()
    mode = "deleted" if args.execute else "dry_run"
    print(f"mode={mode} before={before.isoformat()} counts={result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Dry-run инвентаризации аудита. Удаление отключено намеренно."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from app.services.audit_reader import retention_dry_run


def main() -> int:
    parser = argparse.ArgumentParser(description="Показать границы аудита без удаления.")
    parser.add_argument("--before", help="UTC ISO-время, до которого посчитать события")
    parser.add_argument(
        "--execute", action="store_true", help="Зарезервировано, удаление не реализовано"
    )
    args = parser.parse_args()
    if args.execute:
        parser.error("Retention выключен. Команда работает только в режиме dry-run.")
    before = datetime.fromisoformat(args.before) if args.before else None
    if before is not None and before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    from app.db.session import SessionLocal

    with SessionLocal() as session:
        count, first, last = retention_dry_run(session, before)
    print(f"enabled=false count={count} first={first} last={last}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

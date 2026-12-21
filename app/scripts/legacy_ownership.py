"""Инвентаризация и единичное назначение владельца старой заявки."""

from __future__ import annotations

import argparse
from uuid import UUID

from sqlalchemy import func, select, update

from app.models import Application, User
from app.services.audit import write_ownership_assigned


def inventory(session) -> tuple[int, int]:
    total = session.scalar(select(func.count()).select_from(Application)) or 0
    without_owner = (
        session.scalar(
            select(func.count()).select_from(Application).where(Application.created_by.is_(None))
        )
        or 0
    )
    return total, without_owner


def assign(session, application_id: UUID, user_id: UUID, reason_code: str) -> None:
    if session.scalar(select(User.id).where(User.id == user_id)) is None:
        raise ValueError("Пользователь не найден.")
    updated = session.execute(
        update(Application)
        .where(Application.id == application_id, Application.created_by.is_(None))
        .values(created_by=user_id)
    ).rowcount
    if updated != 1:
        raise ValueError("Заявка не найдена или уже имеет владельца.")
    write_ownership_assigned(session, application_id, user_id, reason_code)


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("inventory")
    command = sub.add_parser("assign")
    command.add_argument("--application-id", required=True, type=UUID)
    command.add_argument("--user-id", required=True, type=UUID)
    command.add_argument("--reason-code", required=True)
    args = parser.parse_args()
    from app.db.session import SessionLocal

    with SessionLocal() as session, session.begin():
        if args.command == "inventory":
            total, without_owner = inventory(session)
            print(f"total={total} without_owner={without_owner}")
        else:
            assign(session, args.application_id, args.user_id, args.reason_code)
            print("assigned=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

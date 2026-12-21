"""Одноразовое создание администратора из переменных окружения Render."""

from __future__ import annotations

import os
import sys

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models import User, UserRole
from app.scripts.create_admin import build_service
from app.services.account_admin import AccountAdminError
from app.services.passwords import PasswordListUnavailable, PasswordPolicyError


def main() -> int:
    login = os.environ.get("BOOTSTRAP_ADMIN_LOGIN", "")
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")
    if not login or not password:
        print(
            "BOOTSTRAP_ADMIN_LOGIN и BOOTSTRAP_ADMIN_PASSWORD должны быть заданы вместе.",
            file=sys.stderr,
        )
        return 2

    try:
        from app.db.session import SessionLocal

        with SessionLocal() as session:
            existing = session.scalar(select(User.id).where(User.role == UserRole.ADMIN).limit(1))
        if existing is not None:
            print("Администратор уже существует, bootstrap пропущен.")
            return 0

        service = build_service()
        service.create(login, password, bootstrap=True)
    except (AccountAdminError, PasswordPolicyError, PasswordListUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (SQLAlchemyError, ValueError, TypeError):
        print(
            "Bootstrap администратора не выполнен. Проверьте настройки и доступность БД.",
            file=sys.stderr,
        )
        return 1

    print("Администратор создан.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

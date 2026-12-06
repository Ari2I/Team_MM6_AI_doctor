"""Первый admin: python -m app.scripts.create_admin LOGIN (интерактивный пароль)."""

import argparse
import getpass
import sys
import warnings

from sqlalchemy.exc import SQLAlchemyError

from app.config import AuthSettings
from app.services.account_admin import AccountAdminError, AccountAdminService
from app.services.passwords import (
    PasswordListUnavailable,
    PasswordPolicyError,
    PasswordService,
    constant_time_equal,
)


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse normally echoes invalid argv, which could contain an attempted password.
        self.print_usage(sys.stderr)
        self.exit(2, "Некорректные аргументы команды. Используйте --help.\n")


def build_service() -> AccountAdminService:
    # Lazy import: --help never loads database settings (or .env).
    from app.db.session import SessionLocal

    return AccountAdminService(SessionLocal, PasswordService(AuthSettings()))


def main(argv: list[str] | None = None) -> int:
    parser = SafeArgumentParser(description="Создать администратора локально.")
    parser.add_argument("login", nargs="?", help="Логин; при отсутствии вводится интерактивно")
    parser.add_argument(
        "--allow-existing-admin",
        action="store_true",
        help="Явно разрешить создание дополнительного admin (не сброс существующего)",
    )
    args = parser.parse_args(argv)
    try:
        service = build_service()
        login = args.login if args.login is not None else input("Логин администратора: ")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                first = getpass.getpass("Пароль: ")
                second = getpass.getpass("Повторите пароль: ")
            if not constant_time_equal(first, second):
                raise AccountAdminError("password_mismatch", "Пароли не совпадают.")
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt, AccountAdminError):
            service.record_failure("account.created", "bootstrap")
            raise AccountAdminError(
                "password_input",
                "Пароль не принят. Используйте интерактивный терминал и повторный ввод.",
            ) from None
        service.create(login, first, bootstrap=True, allow_existing_admin=args.allow_existing_admin)
    except (AccountAdminError, PasswordPolicyError, PasswordListUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ValueError, SQLAlchemyError, EOFError, KeyboardInterrupt):
        print("Операция не выполнена. Проверьте настройки, БД и терминал.", file=sys.stderr)
        return 1
    print("Администратор создан.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Управление аккаунтами CLI, без паролей в argv/environment."""

import sys
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.models import UserRole
from app.scripts.create_admin import SafeArgumentParser, build_service
from app.services.account_admin import AccountAdminError
from app.services.passwords import PasswordListUnavailable, PasswordPolicyError


def main(argv: list[str] | None = None) -> int:
    parser = SafeArgumentParser(description="Локальное управление пользователями.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Создать пользователя с временным паролем")
    create.add_argument("login")
    create.add_argument("--role", choices=[v.value for v in UserRole], default="secretary")
    for name in ("activate", "deactivate", "reset-password"):
        command = commands.add_parser(name)
        command.add_argument("user_id", type=UUID)
    args = parser.parse_args(argv)
    temporary: str | None = None
    try:
        service = build_service()
        if args.command == "create":
            try:
                temporary = service.passwords.generate_temporary_password()
            except PasswordListUnavailable:
                service.record_failure("account.created", "create")
                raise
            identifier = service.create(args.login, temporary, UserRole(args.role))
            print(f"Пользователь создан. ID: {identifier}")
        elif args.command == "reset-password":
            try:
                temporary = service.passwords.generate_temporary_password()
            except PasswordListUnavailable:
                service.record_failure("password.reset_completed", "reset", args.user_id)
                raise
            service.reset_password(args.user_id, temporary)
            print("Пароль сброшен; сессии отозваны.")
        else:
            service.set_active(args.user_id, active=args.command == "activate")
            print(
                "Учётная запись активирована."
                if args.command == "activate"
                else "Учётная запись отключена."
            )
    except (AccountAdminError, PasswordPolicyError, PasswordListUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ValueError, SQLAlchemyError, KeyboardInterrupt):
        print("Операция не выполнена. Проверьте настройки и доступность БД.", file=sys.stderr)
        return 1
    if temporary is not None:
        # Only after successful transaction commit; never reprint on retry/error.
        print("Временный пароль (показывается один раз): " + temporary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

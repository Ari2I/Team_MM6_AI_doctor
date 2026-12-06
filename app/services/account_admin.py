"""Транзакционные операции CLI. Не подключаются к существующим HTTP-маршрутам."""

import re
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import User, UserRole, UserSession
from app.services.audit import CliAction, CliReason, write_cli_event
from app.services.passwords import PasswordListUnavailable, PasswordPolicyError, PasswordService


class AccountAdminError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def normalize_login(login: str) -> str:
    # Reject Unicode before lower(): e.g. Kelvin sign must not become ASCII k.
    if not login.isascii() or re.fullmatch(r"[A-Za-z0-9._-]{3,64}", login) is None:
        raise AccountAdminError("invalid_login", "Логин: 3–64 символа, латиница, цифры, . _ -.")
    return login.lower()


class AccountAdminService:
    def __init__(self, session_factory: Callable[[], Session], passwords: PasswordService) -> None:
        self._sessions = session_factory
        self.passwords = passwords

    def record_failure(
        self, action: CliAction, reason: CliReason, object_id: UUID | None = None
    ) -> None:
        # Separate transaction: rejection audit must survive rollback of the action.
        try:
            with self._sessions() as session, session.begin():
                write_cli_event(session, action, reason, object_id, success=False)
        except SQLAlchemyError:
            raise AccountAdminError(
                "audit_unavailable", "Не удалось записать аудит. Операция не выполнена."
            ) from None

    def _mutate(
        self,
        action: CliAction,
        reason: CliReason,
        mutation: Callable[[Session], UUID],
        object_id: UUID | None = None,
    ) -> UUID:
        try:
            with self._sessions() as session, session.begin():
                # All A1 writers take this before any read; serializes bootstrap/last-admin.
                session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
                identifier = mutation(session)
                write_cli_event(session, action, reason, identifier, success=True)
            return identifier
        except IntegrityError:
            self.record_failure(action, reason, object_id)
            raise AccountAdminError(
                "account_conflict", "Учётная запись не сохранена: конфликт данных."
            ) from None
        except AccountAdminError:
            self.record_failure(action, reason, object_id)
            raise
        except SQLAlchemyError:
            self.record_failure(action, reason, object_id)
            raise AccountAdminError(
                "storage_unavailable", "Операция не выполнена. Проверьте доступность и миграции БД."
            ) from None

    def _hash(
        self, password: str, action: CliAction, reason: CliReason, object_id: UUID | None = None
    ) -> str:
        try:
            return self.passwords.hash_password(password)
        except (PasswordPolicyError, PasswordListUnavailable):
            self.record_failure(action, reason, object_id)
            raise

    def create(
        self,
        login: str,
        password: str,
        role: UserRole = UserRole.SECRETARY,
        *,
        bootstrap: bool = False,
        allow_existing_admin: bool = False,
    ) -> UUID:
        reason: CliReason = "bootstrap" if bootstrap else "create"
        try:
            canonical = normalize_login(login)
        except AccountAdminError:
            self.record_failure("account.created", reason)
            raise
        encoded = self._hash(password, "account.created", reason)

        def mutation(session: Session) -> UUID:
            if bootstrap and not allow_existing_admin:
                if session.scalar(select(User.id).where(User.role == UserRole.ADMIN).limit(1)):
                    raise AccountAdminError(
                        "admin_exists",
                        "Администратор уже существует. Повторный bootstrap запрещён.",
                    )
            if session.scalar(select(User.id).where(User.login == canonical)):
                raise AccountAdminError("login_exists", "Такой логин уже существует.")
            now = session.scalar(select(func.clock_timestamp()))
            user = User(
                login=canonical,
                password_hash=encoded,
                role=UserRole.ADMIN if bootstrap else role,
                must_change_password=not bootstrap,
                password_changed_at=now,
                temporary_password_expires_at=(
                    now + timedelta(seconds=self.passwords.settings.temp_password_ttl_seconds)
                    if not bootstrap
                    else None
                ),
            )
            session.add(user)
            session.flush()
            return user.id

        return self._mutate("account.created", reason, mutation)

    @staticmethod
    def _get_user(session: Session, identifier: UUID) -> User:
        user = session.get(User, identifier)
        if user is None:
            raise AccountAdminError("user_not_found", "Учётная запись не найдена.")
        return user

    @staticmethod
    def _revoke_sessions(session: Session, identifier: UUID, reason: str) -> None:
        session.execute(
            update(UserSession)
            .where(UserSession.user_id == identifier, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.clock_timestamp(), revoke_reason=reason)
        )

    def set_active(self, identifier: UUID, *, active: bool) -> None:
        action: CliAction = "account.unlocked" if active else "account.disabled"
        reason: CliReason = "activation" if active else "deactivation"

        def mutation(session: Session) -> UUID:
            user = self._get_user(session, identifier)
            if not active and user.is_active and user.role == UserRole.ADMIN:
                count = session.scalar(
                    select(func.count())
                    .select_from(User)
                    .where(User.is_active.is_(True), User.role == UserRole.ADMIN)
                )
                if count <= 1:
                    raise AccountAdminError(
                        "last_admin", "Нельзя отключить последнего администратора."
                    )
            user.is_active = active
            user.updated_at = func.clock_timestamp()
            if not active:
                self._revoke_sessions(session, identifier, "account.disabled")
            session.flush()
            return identifier

        self._mutate(action, reason, mutation, identifier)

    def reset_password(self, identifier: UUID, password: str) -> None:
        encoded = self._hash(password, "password.reset_completed", "reset", identifier)

        def mutation(session: Session) -> UUID:
            user = self._get_user(session, identifier)
            now = session.scalar(select(func.clock_timestamp()))
            user.password_hash = encoded
            user.password_changed_at = now
            user.temporary_password_expires_at = now + timedelta(
                seconds=self.passwords.settings.temp_password_ttl_seconds
            )
            user.must_change_password = True
            user.updated_at = now
            self._revoke_sessions(session, identifier, "password.reset")
            session.flush()
            return identifier

        self._mutate("password.reset_completed", "reset", mutation, identifier)

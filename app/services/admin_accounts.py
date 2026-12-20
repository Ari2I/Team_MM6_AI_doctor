"""Транзакционные операции admin API над локальными аккаунтами."""

from __future__ import annotations

import re
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import AuthSettings
from app.models import User, UserRole, UserSession
from app.services.audit import AdminAction, write_admin_event
from app.services.auth import AuthService
from app.services.passwords import PasswordListUnavailable, PasswordPolicyError, PasswordService


class AdminAccountError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def normalize_admin_login(login: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9._-]{3,64}", login) is None:
        raise AdminAccountError("invalid_login", "Логин имеет недопустимый формат.", 422)
    return login.lower()


class AdminAccountService:
    def __init__(self, settings: AuthSettings, passwords: PasswordService) -> None:
        self.settings = settings
        self.passwords = passwords

    @staticmethod
    def _get_user(session: Session, identifier: UUID) -> User:
        user = session.scalar(select(User).where(User.id == identifier).with_for_update())
        if user is None:
            raise AdminAccountError("not_found", "Учётная запись не найдена.", 404)
        return user

    @staticmethod
    def _revoke_sessions(session: Session, identifier: UUID, reason: str) -> None:
        session.execute(
            update(UserSession)
            .where(UserSession.user_id == identifier, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.clock_timestamp(), revoke_reason=reason)
        )

    @staticmethod
    def _lock_users(session: Session) -> None:
        session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))

    @staticmethod
    def _active_admins(session: Session) -> int:
        return int(
            session.scalar(
                select(func.count())
                .select_from(User)
                .where(User.role == UserRole.ADMIN, User.is_active.is_(True))
            )
            or 0
        )

    def create(
        self, session: Session, actor_user_id: UUID, login: str, role: UserRole, password: str
    ) -> User:
        canonical = normalize_admin_login(login)
        try:
            password_hash = self.passwords.hash_password(password)
        except PasswordListUnavailable as error:
            raise AdminAccountError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            ) from error
        except PasswordPolicyError as error:
            raise AdminAccountError("password_policy", str(error), 422) from error
        now = session.scalar(select(func.clock_timestamp()))
        user = User(
            login=canonical,
            role=role,
            password_hash=password_hash,
            must_change_password=True,
            password_changed_at=now,
            temporary_password_expires_at=now
            + timedelta(seconds=self.passwords.settings.temp_password_ttl_seconds),
        )
        session.add(user)
        try:
            session.flush()
        except IntegrityError as error:
            raise AdminAccountError("login_exists", "Такой логин уже существует.", 409) from error
        write_admin_event(
            session,
            "account.created",
            actor_user_id=actor_user_id,
            object_id=user.id,
        )
        return user

    def patch(
        self,
        session: Session,
        actor_user_id: UUID,
        identifier: UUID,
        *,
        is_active: bool | None,
        role: UserRole | None,
    ) -> User:
        self._lock_users(session)
        user = self._get_user(session, identifier)
        if is_active is False and user.is_active and user.role == UserRole.ADMIN:
            if self._active_admins(session) <= 1:
                raise AdminAccountError(
                    "last_admin", "Нельзя отключить последнего активного администратора.", 409
                )
        if role is not None and role != user.role:
            if (
                role != UserRole.ADMIN
                and user.role == UserRole.ADMIN
                and user.is_active
                and self._active_admins(session) <= 1
            ):
                raise AdminAccountError(
                    "last_admin", "Нельзя понизить последнего активного администратора.", 409
                )
            user.role = role
            write_admin_event(
                session,
                "account.role_changed",
                actor_user_id=actor_user_id,
                object_id=user.id,
            )
        if is_active is not None and is_active != user.is_active:
            user.is_active = is_active
            if not is_active:
                self._revoke_sessions(session, user.id, "account.disabled")
                action: AdminAction = "account.disabled"
            else:
                action = "account.unlocked"
            write_admin_event(session, action, actor_user_id=actor_user_id, object_id=user.id)
        user.updated_at = func.clock_timestamp()
        session.flush()
        return user

    def unlock(self, session: Session, actor_user_id: UUID, identifier: UUID) -> None:
        user = self._get_user(session, identifier)
        auth = AuthService(self.settings, self.passwords)
        auth.unlock_account(session, user.login)
        write_admin_event(
            session, "account.unlocked", actor_user_id=actor_user_id, object_id=user.id
        )

    def reset_password(
        self, session: Session, actor_user_id: UUID, identifier: UUID, password: str
    ) -> None:
        user = self._get_user(session, identifier)
        try:
            password_hash = self.passwords.hash_password(password)
        except PasswordListUnavailable as error:
            raise AdminAccountError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            ) from error
        except PasswordPolicyError as error:
            raise AdminAccountError("password_policy", str(error), 422) from error
        now = session.scalar(select(func.clock_timestamp()))
        user.password_hash = password_hash
        user.password_changed_at = now
        user.temporary_password_expires_at = now + timedelta(
            seconds=self.passwords.settings.temp_password_ttl_seconds
        )
        user.must_change_password = True
        user.updated_at = now
        self._revoke_sessions(session, user.id, "password.reset")
        write_admin_event(
            session,
            "password.reset_completed",
            actor_user_id=actor_user_id,
            object_id=user.id,
        )
        write_admin_event(
            session,
            "account.sessions_revoked",
            actor_user_id=actor_user_id,
            object_id=user.id,
        )

    def revoke_sessions(self, session: Session, actor_user_id: UUID, identifier: UUID) -> None:
        user = self._get_user(session, identifier)
        self._revoke_sessions(session, user.id, "admin.revoke_all")
        write_admin_event(
            session,
            "account.sessions_revoked",
            actor_user_id=actor_user_id,
            object_id=user.id,
        )

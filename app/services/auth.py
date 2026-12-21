"""Аутентификация, отзываемые сессии и CSRF для режима accounts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import AuthSettings
from app.models import AuthPreSession, AuthThrottle, User, UserSession
from app.services.audit import write_auth_event
from app.services.passwords import PasswordPolicyError, PasswordService

INVALID_CREDENTIALS = "Не удалось выполнить вход. Проверьте данные или повторите попытку позже."
UNAUTHORIZED = "Требуется вход в систему."


class AuthServiceError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 401) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def token_text(token: bytes) -> str:
    return base64.urlsafe_b64encode(token).rstrip(b"=").decode("ascii")


def token_bytes(value: str) -> bytes | None:
    try:
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        if len(value) > 128 or any(char not in alphabet for char in value):
            return None
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, UnicodeError):
        return None


def token_hash(token: bytes) -> bytes:
    return hashlib.sha256(token).digest()


def normalize_ip(value: str | None) -> str:
    try:
        return str(ip_address(value or "0.0.0.0"))
    except ValueError:
        return "0.0.0.0"


def safe_user_agent(value: str | None, limit: int = 256) -> str:
    cleaned = "".join(char for char in (value or "") if char.isprintable() and char not in "\r\n")
    return cleaned[:limit]


class AuthService:
    def __init__(
        self,
        settings: AuthSettings,
        passwords: PasswordService,
        *,
        now: Callable[[], datetime] | None = None,
        key: bytes | None = None,
    ) -> None:
        self.settings = settings
        self.passwords = passwords
        self._now = now or (lambda: datetime.now(UTC))
        self._key = key or (
            settings.login_key_hash_secret.get_secret_value().encode()
            if settings.login_key_hash_secret is not None
            else secrets.token_bytes(32)
        )

    def _scope_hash(self, scope: str, value: str) -> bytes:
        return hmac.new(self._key, f"{scope}:{value}".encode(), hashlib.sha256).digest()

    def _throttle(self, session: Session, scope: str, value: str, now: datetime) -> AuthThrottle:
        key = self._scope_hash(scope, value)
        session.execute(
            pg_insert(AuthThrottle)
            .values(
                scope_type=scope,
                scope_key_hash=key,
                failure_count=0,
                window_started_at=now,
                expires_at=now + timedelta(seconds=self.settings.throttle_retention_seconds),
            )
            .on_conflict_do_nothing(index_elements=["scope_type", "scope_key_hash"])
        )
        row = session.scalar(
            select(AuthThrottle)
            .where(AuthThrottle.scope_type == scope, AuthThrottle.scope_key_hash == key)
            .with_for_update()
        )
        if row is None:
            raise RuntimeError("Не удалось создать ограничитель входа.")
        lock_expired = row.locked_until is not None and row.locked_until <= now
        window_expired = (
            row.locked_until is None
            and row.window_started_at + timedelta(seconds=self.settings.login_window_seconds) <= now
        )
        if lock_expired or window_expired:
            row.failure_count = 0
            row.window_started_at = now
            row.locked_until = None
            row.expires_at = now + timedelta(seconds=self.settings.throttle_retention_seconds)
        return row

    @staticmethod
    def _is_locked(row: AuthThrottle, now: datetime) -> bool:
        return row.locked_until is not None and row.locked_until > now

    def _failure(self, row: AuthThrottle, limit: int, now: datetime) -> bool:
        if self._is_locked(row, now):
            return False
        row.failure_count += 1
        if row.failure_count < limit:
            return False
        row.locked_until = now + timedelta(seconds=self.settings.login_lock_seconds)
        return True

    def create_pre_session(self, session: Session, ip: str) -> tuple[str, str]:
        now = self._now()
        ip_key = self._scope_hash("ip", normalize_ip(ip))
        address = self._throttle(session, "ip", normalize_ip(ip), now)
        if self._is_locked(address, now):
            raise AuthServiceError("too_many_attempts", "Повторите попытку позже.", 429)
        session.execute(
            delete(AuthPreSession).where(
                AuthPreSession.ip_key == ip_key,
                AuthPreSession.expires_at <= now,
            )
        )
        count = (
            session.scalar(
                select(func.count())
                .select_from(AuthPreSession)
                .where(
                    AuthPreSession.ip_key == ip_key,
                )
            )
            or 0
        )
        if count >= self.settings.pre_session_max_per_ip:
            raise AuthServiceError("too_many_attempts", "Повторите попытку позже.", 429)
        raw = secrets.token_bytes(32)
        csrf = secrets.token_bytes(self.settings.csrf_token_bytes)
        session.add(
            AuthPreSession(
                token_hash=token_hash(raw),
                csrf_token_hash=token_hash(csrf),
                created_at=now,
                expires_at=now + timedelta(seconds=self.settings.pre_session_ttl_seconds),
                ip_key=ip_key,
            )
        )
        session.flush()
        return token_text(raw), token_text(csrf)

    def _pre_session(
        self, session: Session, raw: str, csrf: str, ip: str, now: datetime
    ) -> AuthPreSession:
        token = token_bytes(raw)
        csrf_bytes = token_bytes(csrf)
        if token is None or csrf_bytes is None:
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        row = session.scalar(
            select(AuthPreSession)
            .where(AuthPreSession.token_hash == token_hash(token))
            .with_for_update()
        )
        if (
            row is None
            or row.expires_at <= now
            or not hmac.compare_digest(row.ip_key, self._scope_hash("ip", ip))
            or not hmac.compare_digest(row.csrf_token_hash, token_hash(csrf_bytes))
        ):
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        return row

    def login(
        self,
        session: Session,
        login: str,
        password: str,
        *,
        pre_token: str | None,
        csrf: str | None,
        ip: str,
        agent: str,
    ) -> tuple[User, str, str]:
        now = self._now()
        if not pre_token or not csrf:
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        canonical = login.lower() if login.isascii() else login.casefold()
        ip_value = normalize_ip(ip)
        address = self._throttle(session, "ip", ip_value, now)
        pre = self._pre_session(session, pre_token, csrf, ip_value, now)
        if self._is_locked(address, now):
            write_auth_event(
                session, "login.failure", "locked", ip_address=ip_value, user_agent=agent
            )
            raise AuthServiceError("too_many_attempts", "Повторите попытку позже.", 429)
        account = self._throttle(session, "account", canonical, now)
        user = (
            session.scalar(select(User).where(User.login == canonical).with_for_update())
            if login.isascii()
            else None
        )
        blocked = self._is_locked(account, now)
        eligible = bool(
            user
            and user.is_active
            and not blocked
            and (
                not user.must_change_password
                or (
                    user.temporary_password_expires_at is not None
                    and user.temporary_password_expires_at > now
                )
            )
        )
        verification = self.passwords.verify_and_rehash(
            password, user.password_hash if eligible else None
        )
        valid = eligible and verification.verified
        if not valid:
            account_locked = self._failure(account, self.settings.login_account_max_attempts, now)
            ip_locked = self._failure(address, self.settings.login_ip_max_attempts, now)
            outcome = (
                "locked"
                if blocked or account_locked or ip_locked
                else (
                    "disabled" if user is not None and not user.is_active else "invalid_credentials"
                )
            )
            if account_locked and user is not None:
                session.execute(
                    update(UserSession)
                    .where(
                        UserSession.user_id == user.id,
                        UserSession.revoked_at.is_(None),
                    )
                    .values(revoked_at=now, revoke_reason="account.locked")
                )
                write_auth_event(
                    session,
                    "account.locked",
                    "success",
                    actor_user_id=user.id,
                    object_id=user.id,
                    ip_address=ip_value,
                    user_agent=agent,
                )
            write_auth_event(
                session,
                "login.failure",
                outcome,
                actor_user_id=user.id if user else None,
                object_id=user.id if user else None,
                ip_address=ip_value,
                user_agent=agent,
            )
            raise AuthServiceError("invalid_credentials", INVALID_CREDENTIALS, 401)
        account.failure_count = 0
        account.locked_until = None
        if verification.replacement_hash is not None:
            user.password_hash = verification.replacement_hash
        active_sessions = session.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
                UserSession.idle_expires_at > now,
                UserSession.absolute_expires_at > now,
            )
            .order_by(UserSession.created_at, UserSession.id)
        ).all()
        for old in active_sessions[
            : max(0, len(active_sessions) - self.settings.session_max_per_user + 1)
        ]:
            old.revoked_at = now
            old.revoke_reason = "session.limit"
        raw = secrets.token_bytes(32)
        csrf_raw = secrets.token_bytes(self.settings.csrf_token_bytes)
        absolute = now + timedelta(seconds=self.settings.session_absolute_seconds)
        session.add(
            UserSession(
                user_id=user.id,
                token_hash=token_hash(raw),
                csrf_token_hash=token_hash(csrf_raw),
                created_at=now,
                last_seen_at=now,
                idle_expires_at=min(
                    now + timedelta(seconds=self.settings.session_idle_seconds), absolute
                ),
                absolute_expires_at=absolute,
                created_ip=ip_value,
                user_agent=agent,
            )
        )
        session.delete(pre)
        write_auth_event(
            session,
            "login.success",
            "success",
            actor_user_id=user.id,
            object_id=user.id,
            ip_address=ip_value,
            user_agent=agent,
        )
        session.flush()
        return user, token_text(raw), token_text(csrf_raw)

    def current_session(
        self, session: Session, raw: str | None, *, ip: str, agent: str
    ) -> tuple[User, UserSession]:
        raw_bytes = token_bytes(raw or "")
        if raw_bytes is None:
            raise AuthServiceError("unauthorized", UNAUTHORIZED, 401)
        now = self._now()
        hashed = token_hash(raw_bytes)
        user_id = session.scalar(
            select(UserSession.user_id).where(UserSession.token_hash == hashed)
        )
        if user_id is None:
            raise AuthServiceError("unauthorized", UNAUTHORIZED, 401)
        user = session.scalar(select(User).where(User.id == user_id).with_for_update())
        item = session.scalar(
            select(UserSession).where(UserSession.token_hash == hashed).with_for_update()
        )
        if item is None:
            raise AuthServiceError("unauthorized", UNAUTHORIZED, 401)
        expired = (
            user is None
            or not user.is_active
            or (
                user.must_change_password
                and (
                    user.temporary_password_expires_at is None
                    or user.temporary_password_expires_at <= now
                )
            )
            or item.revoked_at is not None
            or item.absolute_expires_at <= now
            or item.idle_expires_at <= now
        )
        if expired:
            if item.revoked_at is None:
                item.revoked_at = now
                item.revoke_reason = "expired"
                write_auth_event(
                    session,
                    "session.expired",
                    "expired",
                    actor_user_id=user.id if user else None,
                    object_type="session",
                    object_id=item.id,
                    ip_address=normalize_ip(ip),
                    user_agent=agent,
                )
            raise AuthServiceError("unauthorized", UNAUTHORIZED, 401)
        item.last_seen_at = now
        item.idle_expires_at = min(
            now + timedelta(seconds=self.settings.session_idle_seconds), item.absolute_expires_at
        )
        session.flush()
        return user, item

    def rotate_csrf(self, session: Session, item: UserSession) -> str:
        raw = secrets.token_bytes(self.settings.csrf_token_bytes)
        item.csrf_token_hash = token_hash(raw)
        session.flush()
        return token_text(raw)

    def csrf_valid(self, item: UserSession, csrf: str | None) -> bool:
        value = token_bytes(csrf or "")
        return value is not None and hmac.compare_digest(item.csrf_token_hash, token_hash(value))

    def unlock_account(self, session: Session, login: str) -> None:
        """Сбросить только account throttle, сохранив IP-бюджет."""
        key = self._scope_hash("account", login)
        row = session.scalar(
            select(AuthThrottle)
            .where(AuthThrottle.scope_type == "account", AuthThrottle.scope_key_hash == key)
            .with_for_update()
        )
        if row is not None:
            now = self._now()
            row.failure_count = 0
            row.locked_until = None
            row.window_started_at = now
            row.expires_at = now + timedelta(seconds=self.settings.throttle_retention_seconds)
            session.flush()

    def logout(self, session: Session, item: UserSession, user: User, ip: str, agent: str) -> None:
        now = self._now()
        item.revoked_at = item.revoked_at or now
        item.revoke_reason = item.revoke_reason or "logout"
        write_auth_event(
            session,
            "logout",
            "success",
            actor_user_id=user.id,
            object_type="session",
            object_id=item.id,
            ip_address=normalize_ip(ip),
            user_agent=agent,
        )
        session.flush()

    def change_password(
        self,
        session: Session,
        user: User,
        current: str,
        new: str,
        current_item: UserSession,
        ip: str,
        agent: str,
    ) -> tuple[str, str]:
        verification = self.passwords.verify_and_rehash(current, user.password_hash)
        if not verification.verified:
            write_auth_event(
                session,
                "password.changed",
                "failure",
                actor_user_id=user.id,
                object_id=user.id,
                ip_address=normalize_ip(ip),
                user_agent=agent,
            )
            raise AuthServiceError(
                "current_password_invalid", "Текущий пароль указан неверно.", 400
            )
        try:
            encoded = self.passwords.hash_password(new)
        except PasswordPolicyError as error:
            write_auth_event(
                session,
                "password.changed",
                "failure",
                actor_user_id=user.id,
                object_id=user.id,
                ip_address=normalize_ip(ip),
                user_agent=agent,
            )
            raise AuthServiceError("password_policy", str(error), 422) from error
        now = self._now()
        user.password_hash = encoded
        user.password_changed_at = now
        user.must_change_password = False
        user.temporary_password_expires_at = None
        session.execute(
            update(UserSession)
            .where(
                UserSession.user_id == user.id,
                UserSession.id != current_item.id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason="password.changed")
        )
        current_item.revoked_at = now
        current_item.revoke_reason = "password.changed"
        raw = secrets.token_bytes(32)
        csrf_raw = secrets.token_bytes(self.settings.csrf_token_bytes)
        absolute = now + timedelta(seconds=self.settings.session_absolute_seconds)
        session.add(
            UserSession(
                user_id=user.id,
                token_hash=token_hash(raw),
                csrf_token_hash=token_hash(csrf_raw),
                created_at=now,
                last_seen_at=now,
                idle_expires_at=min(
                    now + timedelta(seconds=self.settings.session_idle_seconds), absolute
                ),
                absolute_expires_at=absolute,
                created_ip=normalize_ip(ip),
                user_agent=agent,
            )
        )
        write_auth_event(
            session,
            "password.changed",
            "success",
            actor_user_id=user.id,
            object_id=user.id,
            ip_address=normalize_ip(ip),
            user_agent=agent,
        )
        session.flush()
        return token_text(raw), token_text(csrf_raw)


def public_user(user: User) -> dict[str, str | bool]:
    return {
        "id": str(user.id),
        "login": user.login,
        "role": user.role.value,
        "is_active": user.is_active,
        "must_change_password": user.must_change_password,
    }

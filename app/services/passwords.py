"""Argon2id без логирования секретов и без сетевой проверки паролей."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import AuthSettings


class PasswordPolicyError(ValueError):
    def __init__(self) -> None:
        super().__init__("Пароль не соответствует требованиям.")


class PasswordListUnavailable(ValueError):
    def __init__(self) -> None:
        super().__init__("Проверка пароля временно недоступна.")


@dataclass(frozen=True)
class PasswordVerification:
    verified: bool
    replacement_hash: str | None = field(default=None, repr=False)


def constant_time_equal(first: str, second: str) -> bool:
    """UTF-8 позволяет compare_digest работать и с кириллицей, не обрезая ввод."""
    return hmac.compare_digest(first.encode("utf-8"), second.encode("utf-8"))


class PasswordService:
    def __init__(self, settings: AuthSettings) -> None:
        self.settings = settings
        test = settings.hashing_profile == "test"
        self._hasher = PasswordHasher(
            time_cost=settings.test_argon2_time_cost if test else settings.argon2_time_cost,
            memory_cost=settings.test_argon2_memory_kib if test else settings.argon2_memory_kib,
            parallelism=settings.test_argon2_parallelism if test else settings.argon2_parallelism,
            hash_len=settings.argon2_hash_length,
            salt_len=settings.argon2_salt_length,
            type=Type.ID,
        )
        # One hash per service, never a hard-coded password or hash. Keep service process-local.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(32))

    def validate_policy(self, password: str) -> None:
        if (
            not self.settings.password_min_length
            <= len(password)
            <= self.settings.password_max_length
        ):
            raise PasswordPolicyError()
        try:
            data = self.settings.common_passwords_file.read_bytes()
            if not hmac.compare_digest(
                hashlib.sha256(data).hexdigest(), self.settings.common_passwords_sha256
            ):
                raise PasswordListUnavailable()
            common = {line.casefold() for line in data.decode("utf-8").splitlines() if line}
            if not common:
                raise PasswordListUnavailable()
        except (OSError, UnicodeError):
            raise PasswordListUnavailable() from None
        # No trimming or normalization of the password passed to Argon2.
        if password.casefold() in common:
            raise PasswordPolicyError()

    def hash_password(self, password: str) -> str:
        self.validate_policy(password)
        return self._hasher.hash(password)

    def verify_and_rehash(self, password: str, stored_hash: str | None) -> PasswordVerification:
        """libargon2 verifies in constant time; absent/invalid hashes do a real dummy verify.

        A successful rehash is returned for the caller to persist atomically. The common
        password file is deliberately not needed to verify an existing password.
        """
        bounded = len(password) <= self.settings.password_max_length
        candidate = password if bounded else "invalid-overlong-password"
        encoded = stored_hash if stored_hash is not None and bounded else self._dummy_hash
        try:
            verified = self._hasher.verify(encoded, candidate)
        except VerifyMismatchError:
            return PasswordVerification(False)
        except (InvalidHashError, VerificationError):
            self.verify_and_rehash(candidate, None)
            return PasswordVerification(False)
        if not verified or stored_hash is None or not bounded:
            return PasswordVerification(False)
        replacement = (
            self._hasher.hash(password) if self._hasher.check_needs_rehash(encoded) else None
        )
        return PasswordVerification(True, replacement)

    def dummy_verify(self, password: str) -> None:
        self.verify_and_rehash(password, None)

    def generate_temporary_password(self) -> str:
        # token_urlsafe(96) has 128 ASCII chars; slice to the configured policy length.
        length = max(32, self.settings.password_min_length)
        length = min(length, self.settings.password_max_length)
        while True:
            password = secrets.token_urlsafe(96)[:length]
            try:
                self.validate_policy(password)
            except PasswordPolicyError:
                continue
            return password

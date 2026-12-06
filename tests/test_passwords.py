"""Только синтетические пароли; проверки без печати введённых значений и PHC."""

import hashlib
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from pydantic import ValidationError

from app.config import AuthSettings
from app.services.passwords import (
    PasswordListUnavailable,
    PasswordPolicyError,
    PasswordService,
    constant_time_equal,
)


@pytest.fixture
def password_service() -> PasswordService:
    return PasswordService(AuthSettings(hashing_profile="test"))


def test_hash_verify_wrong_password_and_random_salt(password_service: PasswordService) -> None:
    password = "synthetic phrase for unit tests"
    encoded = password_service.hash_password(password)
    assert bool(encoded.startswith("$argon2id$"))
    assert not constant_time_equal(encoded, password_service.hash_password(password))
    assert password_service.verify_and_rehash(password, encoded).verified
    assert not password_service.verify_and_rehash("synthetic wrong password", encoded).verified
    assert password_service.verify_and_rehash(password, encoded).replacement_hash is None


@pytest.mark.parametrize("password", ["short", "x" * 129, "passwordpassword", "парольпарольпароль"])
def test_policy_rejects_short_long_and_common(
    password_service: PasswordService, password: str
) -> None:
    with pytest.raises(PasswordPolicyError, match="требованиям"):
        password_service.hash_password(password)


@pytest.mark.parametrize("password", ["a" * 15, "я" * 128, "  synthetic passphrase  "])
def test_policy_boundaries_unicode_and_no_trim(
    password_service: PasswordService, password: str
) -> None:
    encoded = password_service.hash_password(password)
    assert password_service.verify_and_rehash(password, encoded).verified
    if password != password.strip():
        assert not password_service.verify_and_rehash(password.strip(), encoded).verified


def test_rehash_when_parameters_change(password_service: PasswordService) -> None:
    password = "synthetic phrase for rehash"
    encoded = password_service.hash_password(password)
    stronger = PasswordService(AuthSettings(hashing_profile="test", test_argon2_memory_kib=128))
    result = stronger.verify_and_rehash(password, encoded)
    assert result.verified and result.replacement_hash is not None
    assert stronger.verify_and_rehash(password, result.replacement_hash).verified
    assert stronger.verify_and_rehash(password, result.replacement_hash).replacement_hash is None
    assert "argon2" not in repr(result)


def test_missing_or_invalid_list_fails_closed_but_verify_works(
    password_service: PasswordService, tmp_path: Path
) -> None:
    password = "synthetic phrase remains valid"
    encoded = password_service.hash_password(password)
    path = tmp_path / "missing.txt"
    service = PasswordService(AuthSettings(hashing_profile="test", common_passwords_file=path))
    for data in (None, b"damaged", b"\xff", b""):
        if data is not None:
            path.write_bytes(data)
        with pytest.raises(PasswordListUnavailable):
            service.hash_password(password)
        assert service.verify_and_rehash(password, encoded).verified
    path.write_bytes(b"\xff")
    service.settings.common_passwords_sha256 = hashlib.sha256(b"\xff").hexdigest()
    with pytest.raises(PasswordListUnavailable):
        service.validate_policy(password)


def test_dummy_invalid_hash_and_overlong_use_real_argon_verification(
    password_service: PasswordService, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    real_verify = password_service._hasher.verify

    def record(self: object, encoded: str, password: str) -> bool:
        # Only record whether it is the dummy; never record a password or hash.
        calls.append(constant_time_equal(encoded, password_service._dummy_hash))
        return real_verify(encoded, password)

    monkeypatch.setattr(type(password_service._hasher), "verify", record)
    assert not password_service.verify_and_rehash("synthetic", None).verified
    assert calls == [True]
    calls.clear()
    assert not password_service.verify_and_rehash("synthetic", "malformed").verified
    assert calls == [False, True]
    calls.clear()
    assert not password_service.verify_and_rehash("x" * 129, "unused").verified
    assert calls == [True]


def test_dummy_and_wrong_password_have_comparable_distributions() -> None:
    # Runtime cost, warmed up; broad ratio avoids claiming exact timing equivalence.
    service = PasswordService(AuthSettings())
    encoded = service.hash_password("synthetic phrase timing sample")
    measurements: list[list[float]] = [[], []]
    for _ in range(12):
        for index, stored in enumerate((encoded, None)):
            start = perf_counter()
            service.verify_and_rehash("synthetic wrong password", stored)
            measurements[index].append(perf_counter() - start)
    ratio = median(measurements[0][2:]) / median(measurements[1][2:])
    assert 0.25 < ratio < 4


def test_temporary_password_and_comparison(password_service: PasswordService) -> None:
    first = password_service.generate_temporary_password()
    second = password_service.generate_temporary_password()
    assert len(first) >= 32
    assert not constant_time_equal(first, second)
    assert constant_time_equal("кириллица", "кириллица")
    password_service.validate_policy(first)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "invalid"},
        {"mode": "accounts", "hashing_profile": "test"},
        {"password_min_length": 128, "password_max_length": 127},
        {"password_max_length": 129},
        {"session_idle_seconds": 90000},
        {"cookie_secure": False},
        {"security_headers_profile": "production", "dev_allow_insecure_cookie": True},
        {"security_headers_profile": "production", "hashing_profile": "test"},
        {"argon2_memory_kib": 64},
        {"hashing_profile": "test", "test_argon2_memory_kib": 8, "test_argon2_parallelism": 2},
    ],
)
def test_settings_reject_unsafe_or_invalid_values(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        AuthSettings(**kwargs)


def test_settings_defaults_and_explicit_http_dev() -> None:
    settings = AuthSettings()
    assert settings.mode == "basic"
    assert settings.password_max_length == 128
    assert settings.cookie_secure
    assert not AuthSettings(cookie_secure=False, dev_allow_insecure_cookie=True).cookie_secure

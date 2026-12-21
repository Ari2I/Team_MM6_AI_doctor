"""Загрузка настроек PostgreSQL из переменных окружения и файла .env."""

import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL
from sqlalchemy.engine import make_url

_ENV_FILE = () if "pytest" in sys.modules else ".env"

DISCLAIMER = "Результат анализа носит рекомендательный характер и требует проверки человеком."


class AuthSettings(BaseSettings):
    """Настройки локальных аккаунтов из окружения процесса."""

    model_config = SettingsConfigDict(env_prefix="AUTH_", extra="ignore", hide_input_in_errors=True)

    mode: Literal["basic", "accounts"] = "basic"
    hashing_profile: Literal["runtime", "test"] = "runtime"
    argon2_memory_kib: int = Field(default=19456, ge=19456)
    argon2_time_cost: int = Field(default=2, ge=2)
    argon2_parallelism: int = Field(default=1, ge=1, le=16)
    argon2_hash_length: int = Field(default=32, ge=16, le=64)
    argon2_salt_length: int = Field(default=16, ge=16, le=64)
    test_argon2_memory_kib: int = Field(default=64, ge=8)
    test_argon2_time_cost: int = Field(default=1, ge=1)
    test_argon2_parallelism: int = Field(default=1, ge=1, le=16)
    password_min_length: int = Field(default=15, ge=15, le=128)
    password_max_length: int = Field(default=128, ge=15, le=128)
    temp_password_ttl_seconds: int = Field(default=86400, gt=0)
    common_passwords_file: Path = Path(__file__).parent / "resources/auth/common-passwords.txt"
    common_passwords_sha256: str = Field(
        default="646a69c4639fa66f89e76c6474ab576e4b9448a2ce181e2964e00ca8bfdabf0d",
        pattern=r"^[0-9a-f]{64}$",
    )
    session_idle_seconds: int = Field(default=1800, gt=0)
    session_absolute_seconds: int = Field(default=43200, gt=0)
    session_max_per_user: int = Field(default=10, gt=0)
    pre_session_ttl_seconds: int = Field(default=300, gt=0)
    throttle_retention_seconds: int = Field(default=86400, gt=0)
    login_account_max_attempts: int = Field(default=5, gt=0)
    login_ip_max_attempts: int = Field(default=50, gt=0)
    login_window_seconds: int = Field(default=900, gt=0)
    login_lock_seconds: int = Field(default=900, gt=0)
    audit_retention_days: int = Field(default=365, gt=0)
    audit_user_agent_max_length: int = Field(default=256, gt=0, le=256)
    audit_details_max_bytes: int = Field(default=4096, gt=0, le=4096)
    cookie_secure: bool = True
    dev_allow_insecure_cookie: bool = False
    security_headers_profile: Literal["development", "production"] = "development"
    cookie_name: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    cookie_samesite: Literal["strict"] = "strict"
    cookie_path: Literal["/"] = "/"
    csrf_token_bytes: int = Field(default=32, ge=32, le=64)
    csrf_header_name: Literal["X-CSRF-Token"] = "X-CSRF-Token"
    trusted_origins: tuple[str, ...] = ()
    login_key_hash_secret: SecretStr | None = None
    pre_session_max_per_ip: int = Field(default=10, gt=0)

    @property
    def session_cookie_name(self) -> str:
        return self.cookie_name or (
            "__Host-vrach-session" if self.cookie_secure else "vrach-session"
        )

    @model_validator(mode="after")
    def validate_auth_profile(self) -> "AuthSettings":
        if self.password_min_length > self.password_max_length:
            raise ValueError("Некорректные границы длины пароля.")
        if self.session_idle_seconds > self.session_absolute_seconds:
            raise ValueError("Idle-срок не может превышать абсолютный срок сессии.")
        if self.mode == "accounts" and self.hashing_profile == "test":
            raise ValueError("Тестовый профиль хеширования запрещён в режиме accounts.")
        if not self.cookie_secure and not self.dev_allow_insecure_cookie:
            raise ValueError("Cookie без Secure допустима только в явном режиме разработки.")
        if self.session_cookie_name.startswith("__Host-") and not self.cookie_secure:
            raise ValueError("Cookie __Host- требует Secure.")
        if self.mode == "accounts":
            if (
                self.login_key_hash_secret is None
                or len(self.login_key_hash_secret.get_secret_value().encode()) < 32
            ):
                raise ValueError("AUTH_LOGIN_KEY_HASH_SECRET должен содержать минимум 32 байта.")
            if not self.trusted_origins:
                raise ValueError("Необходимо задать AUTH_TRUSTED_ORIGINS.")
        for origin in self.trusted_origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
                or origin != f"{parsed.scheme}://{parsed.netloc}"
                or (self.security_headers_profile == "production" and parsed.scheme != "https")
            ):
                raise ValueError("Недопустимый AUTH_TRUSTED_ORIGINS.")
        if self.security_headers_profile == "production" and (
            not self.cookie_secure
            or self.dev_allow_insecure_cookie
            or self.hashing_profile == "test"
        ):
            raise ValueError("Небезопасный или тестовый профиль запрещён в production.")
        memory, parallelism = (
            (self.test_argon2_memory_kib, self.test_argon2_parallelism)
            if self.hashing_profile == "test"
            else (self.argon2_memory_kib, self.argon2_parallelism)
        )
        if memory < 8 * parallelism:
            raise ValueError("Недостаточно памяти для выбранного parallelism Argon2.")
        return self


class AccessSettings(BaseSettings):
    """Возможности разработки, выключенные при отсутствии настроек."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enable_api_docs: bool = Field(
        default=False,
        validation_alias=AliasChoices("DOCS_ENABLED", "ENABLE_API_DOCS", "enable_api_docs"),
    )
    enable_application_list: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "LIST_ENDPOINT_ENABLED", "ENABLE_APPLICATION_LIST", "enable_application_list"
        ),
    )


def get_access_settings() -> AccessSettings:
    return AccessSettings()


class PilotDataSettings(BaseSettings):
    """Настройки пилотного сбора без содержимого заявки."""

    model_config = SettingsConfigDict(
        env_prefix="TEST_DATA_", env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    mode: Literal["off", "metadata"] = "off"
    participant_alias_secret: SecretStr | None = None
    event_catalog_version: Literal["ux.1"] = "ux.1"
    max_event_payload_bytes: int = Field(default=1024, gt=0, le=1024)
    max_events_per_batch: int = Field(default=50, gt=0, le=50)
    retention_days: int = Field(default=30, gt=0)

    @model_validator(mode="after")
    def validate_metadata_secret(self) -> "PilotDataSettings":
        if self.mode == "metadata" and (
            self.participant_alias_secret is None
            or len(self.participant_alias_secret.get_secret_value().encode()) < 32
        ):
            raise ValueError(
                "TEST_DATA_PARTICIPANT_ALIAS_SECRET должен содержать минимум 32 байта."
            )
        return self


@lru_cache
def get_test_data_settings() -> PilotDataSettings:
    return PilotDataSettings()


@lru_cache
def get_auth_settings() -> AuthSettings:
    return AuthSettings()


# TODO: уточнить у аналитика названия категорий для отображения.
CATEGORY_LABELS = {
    "А": "Жизненно необходимые",
    "Б": "Сопутствующая терапия",
    "В": "Сомнительные/опциональные",
    "undetermined": "Не определена",
}

TRAFFIC_LIGHT_COLORS = {
    "green": "C6EFCE",
    "yellow": "FFEB9C",
    "red": "FFC7CE",
    "undetermined": "D9D9D9",
}

REVIEW_REASON_LABELS = {
    "AI_INPUT_INCOMPLETE": "Для анализа недостаточно исходных данных.",
    "AI_UNAVAILABLE": "ИИ временно недоступен; требуется проверка специалистом.",
    "AI_TIMEOUT": "ИИ не успел завершить обработку; требуется проверка специалистом.",
    "AI_INVALID_RESPONSE": "Не удалось подтвердить результат ИИ; требуется проверка специалистом.",
    "AI_PRELIMINARY": "Категория предложена ИИ и требует подтверждения специалистом.",
    "AI_REVIEW_REQUIRED": "Результат ИИ требует проверки специалистом.",
    "DRUG_NOT_FOUND": "Препарат не найден в справочнике.",
    "DRUG_AMBIGUOUS": "Препарат сопоставлен неоднозначно.",
    "DIAGNOSIS_NOT_FOUND": "Диагноз не найден в справочнике.",
    "NO_RULE_FOR_PAIR": "Для пары препарат — диагноз нет правила.",
    "LOW_CONFIDENCE": "Недостаточная уверенность сопоставления.",
    "CONFLICTING_CATEGORIES": "Получены разные категории для диагнозов препарата.",
}

MODEL_ERROR_LABELS = {
    "MODEL_NOT_CONFIGURED": "Подключение к ИИ не настроено. Обратитесь к администратору.",
    "MODEL_SDK_MISSING": "Компонент ИИ недоступен. Обратитесь к администратору.",
    "MODEL_UNAVAILABLE": "ИИ временно недоступен. Требуется проверка специалистом.",
    "GIGACHAT_TIMEOUT": "ИИ не успел завершить обработку. Требуется проверка специалистом.",
    "GIGACHAT_TLS_ERROR": "Не удалось установить защищённое соединение с ИИ.",
    "GIGACHAT_UNAVAILABLE": "Сервис ИИ временно недоступен.",
    "GIGACHAT_AUTH_FAILED": "Не удалось подключиться к ИИ. Обратитесь к администратору.",
    "GIGACHAT_FORBIDDEN": "Нет доступа к сервису ИИ. Обратитесь к администратору.",
    "GIGACHAT_RATE_LIMIT": "Сервис ИИ перегружен. Повторите проверку позднее.",
    "GIGACHAT_BAD_REQUEST": "Сервис ИИ не смог обработать запрос.",
    "GIGACHAT_SERVER_ERROR": "В сервисе ИИ произошла ошибка. Повторите проверку позднее.",
    "GIGACHAT_API_ERROR": "Не удалось получить результат от ИИ.",
    "GIGACHAT_NOT_FOUND": "Сервис ИИ недоступен. Обратитесь к администратору.",
    "GIGACHAT_INVALID_JSON": "Ответ ИИ не прошёл проверку. Требуется проверка специалистом.",
    "GIGACHAT_INVALID_RESPONSE": "Ответ ИИ не прошёл проверку. Требуется проверка специалистом.",
    "GIGACHAT_INVALID_COMPLETION": "Ответ ИИ не прошёл проверку. Требуется проверка специалистом.",
    "GIGACHAT_INCOMPLETE_COMPLETION": "ИИ вернул неполный ответ. Требуется проверка специалистом.",
}


class Settings(BaseSettings):
    """Параметры подключения к PostgreSQL без хранения секретов в коде."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "vrach"
    postgres_user: str = "vrach"
    postgres_password: SecretStr | None = None
    postgres_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL", "POSTGRES_URL", "postgres_url"),
    )

    @property
    def database_url(self) -> URL:
        """Собрать URL с корректной обработкой специальных символов в пароле."""
        if self.postgres_url:
            value = self.postgres_url.strip()
            if value.startswith("postgres://"):
                value = "postgresql+psycopg://" + value[len("postgres://") :]
            elif value.startswith("postgresql://"):
                value = "postgresql+psycopg://" + value[len("postgresql://") :]
            parsed = make_url(value)
            if parsed.drivername in {"postgres", "postgresql"}:
                parsed = parsed.set(drivername="postgresql+psycopg")
            return parsed
        if self.postgres_password is None:
            raise ValueError("Задайте DATABASE_URL или POSTGRES_PASSWORD.")
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    """Загрузить и закешировать настройки процесса."""
    return Settings()


class ValidationSettings(BaseSettings):
    """Настройки проверки файлов, не зависящие от подключения к БД."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    max_excel_size_bytes: int = Field(default=10 * 1024 * 1024, gt=0)


@lru_cache
def get_validation_settings() -> ValidationSettings:
    """Загрузить и закешировать настройки проверки файлов."""
    return ValidationSettings()


class MatchingSettings(BaseSettings):
    """Пороги нечёткого поиска; значения требуют подтверждения аналитика."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    # TODO: уточнить у аналитика пороги автоматического принятия и кандидатов.
    drug_auto_accept_threshold: float = Field(default=92, ge=0, le=100)
    drug_candidate_threshold: float = Field(default=75, ge=0, le=100)
    diagnosis_auto_accept_threshold: float = Field(default=92, ge=0, le=100)
    diagnosis_candidate_threshold: float = Field(default=75, ge=0, le=100)


@lru_cache
def get_matching_settings() -> MatchingSettings:
    return MatchingSettings()


class TrafficLightSettings(BaseSettings):
    """Пороги светофора; значения требуют подтверждения аналитика."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    # TODO: уточнить у аналитика остальные правила жёлтого и красного.
    green_category_a_threshold: float = Field(default=80.0, ge=0, le=100)
    undetermined_share_threshold: float = Field(default=50.0, ge=0, le=100)


@lru_cache
def get_traffic_light_settings() -> TrafficLightSettings:
    return TrafficLightSettings()


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    provider: str = "template"


class AISettings(BaseSettings):
    """Настройки адаптера: только окружение, без чтения .env и секретов."""

    model_config = SettingsConfigDict(env_prefix="AI_", extra="ignore")

    mode: Literal["template", "offline", "network"] = "template"
    # В сборке защиты карточка строится только из результата сетевого фасада.
    use_backend_reference: bool = True
    pair_timeout_seconds: float = Field(default=20, gt=0, allow_inf_nan=False)
    application_timeout_seconds: float = Field(default=90, gt=0, allow_inf_nan=False)
    # Optional legacy RAG corpus; ordinary analysis uses the active reference.
    corpus_path: str = ""
    # Paths in the API process/container, not CLI arguments. No implicit downloads.
    registry_path: str = ""
    clinical_cache_dir: str = ""
    live_sources: bool = False
    # TODO: уточнить у аналитика валюту; backend пока не хранит валюту позиции.
    currency: str = Field(default="RUB", pattern=r"^[A-Z]{3}$")
    # Метаданные проверенной сборки; пустые значения не разрешают network-запуск.
    backend_revision: str = Field(default="", pattern=r"^(?:[0-9a-f]{40})?$")
    library_revision: str = Field(default="", pattern=r"^(?:[0-9a-f]{40})?$")

    @model_validator(mode="after")
    def validate_analysis_source(self) -> "AISettings":
        if not self.use_backend_reference and self.mode != "network":
            raise ValueError("Отключение backend-справочника требует режима network.")
        return self


class AINetworkSettings(BaseSettings):
    """Создаётся только сетевым worker; секрет остаётся в памяти процесса."""

    model_config = SettingsConfigDict(env_prefix="GIGACHAT_", extra="ignore")

    credentials: SecretStr
    scope: str = ""
    ca_bundle_file: str = ""


@lru_cache
def get_llm_settings() -> LLMSettings:
    return LLMSettings()

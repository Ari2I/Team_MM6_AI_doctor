"""Явная внешняя проверка OAuth/TLS GigaChat без чтения .env."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


def test_gigachat_models_probe_when_explicitly_enabled() -> None:
    if os.environ.get("RUN_GIGACHAT_NETWORK_TESTS") != "1":
        pytest.skip("Внешний GigaChat-тест включается только RUN_GIGACHAT_NETWORK_TESTS=1")
    credentials = os.environ.get("GIGACHAT_CREDENTIALS")
    access_token = os.environ.get("GIGACHAT_ACCESS_TOKEN")
    ca_bundle = os.environ.get("GIGACHAT_CA_BUNDLE_FILE") or os.environ.get("GIGACHAT_CA_BUNDLE")
    if bool(credentials) == bool(access_token):
        pytest.skip("Нужно передать ровно один credential или access token в окружении")

    ai_source = Path(__file__).parents[1] / "ai" / "src"
    if str(ai_source) not in sys.path:
        sys.path.insert(0, str(ai_source))
    try:
        from llm_rag.providers.gigachat import GigaChatProvider
    except ImportError:
        pytest.fail("AI-пакет или SDK GigaChat недоступны в тестовом окружении.")

    try:
        with GigaChatProvider(
            credentials=credentials,
            access_token=access_token,
            enabled=True,
            scope=os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_B2B"),
            model=os.environ.get("GIGACHAT_MODEL", "GigaChat-2"),
            timeout=20,
            ca_bundle=ca_bundle,
            verify_ssl_certs=True,
        ) as provider:
            models = provider._client.get_models()
            model_ids = {model.id_ for model in models.data}
    except Exception:
        pytest.fail("Внешняя проверка GigaChat не прошла. Детали SDK не выводятся.")

    assert model_ids

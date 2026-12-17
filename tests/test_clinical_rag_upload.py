"""Штатная HTTP-загрузка синтетической книги с локальным снимком гибридного RAG."""

import json
import os
import sys
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, DateTime, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.types import TypeDecorator

from app.api.applications import get_session
from app.db.base import Base
from app.main import create_app
from app.models import ApplicationAIResult
from app.services import integration_client
from tests.ai_workbook_data import workbook_bytes


class SQLiteUTC(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None else None


@pytest.fixture
def local_session(tmp_path, monkeypatch):
    # Обычные ORM-сессии и транзакции поверх временного файла SQLite.
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, JSONB):
                variant = JSON(none_as_null=column.type.none_as_null)
                monkeypatch.setattr(column, "type", column.type.with_variant(variant, "sqlite"))
    saved_at = ApplicationAIResult.__table__.c.saved_at
    monkeypatch.setattr(saved_at, "type", saved_at.type.with_variant(SQLiteUTC(), "sqlite"))

    engine = create_engine(f"sqlite:///{(tmp_path / 'service.sqlite').as_posix()}")

    @event.listens_for(engine, "connect")
    def register_json_type(connection, record):
        def jsonb_typeof(value):
            return {dict: "object", list: "array"}.get(type(json.loads(value))) if value else None

        connection.create_function("jsonb_typeof", 1, jsonb_typeof)

    try:
        Base.metadata.create_all(engine)

        def get_local_session():
            with Session(engine) as session:
                yield session

        yield get_local_session
    finally:
        engine.dispose()


@pytest.fixture
def prepared_snapshot(tmp_path, monkeypatch):
    pytest.importorskip("gigachat")
    pytest.importorskip("dotenv")
    repo = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(repo / "ai" / "src"))
    from llm_rag.clinical_rag import sync
    from llm_rag.clinical_rag.dense import Dense
    from llm_rag.ml2.registry import RegistrySnapshot

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "version": "synthetic-registry",
                "as_of": "2026-01-01",
                "registrations": [
                    {
                        "registration": "test-reg",
                        "trade_name": "Синтетическое средство",
                        "mnn": "Фиктозол",
                        "source": {
                            "title": "Синтетический реестр",
                            "version": "test",
                            "location": "test-reg",
                            "retrieved_at": "2026-01-01",
                            "quote": "Фиктозол",
                            "url": "https://grls.rosminzdrav.ru/",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    root = tmp_path / "managed"
    folder = root / "stage"
    folder.mkdir(parents=True)
    raw = folder / "359_3.raw.json"
    raw.write_text(
        json.dumps(
            {
                "id": "359_3",
                "name": "Синтетический диагноз",
                "status": 0,
                "apply_status": "Применяется",
                "adult": True,
                "child": False,
                "mkb": "J45.9",
                "obj": {
                    "sections": [{"title": "3. Лечение", "content": "<p>Синтетический абзац.</p>"}]
                },
            }
        ),
        encoding="utf-8",
    )
    (folder / "manifest.json").write_text(
        json.dumps([{"edition": "359_3", "source_sha256": sync.file_checksum(raw)}]),
        encoding="utf-8",
    )
    cfg = {
        "RAG_CLINICAL_IDS": "359",
        "RAG_CLINICAL_DIR": str(root),
        "RAG_CLINICAL_REGISTRY": str(registry),
        "RAG_DATA_DIR": str(tmp_path / "empty-data"),
        "GIGACHAT_EMBEDDING_DIMENSION": "2",
    }

    def fake_embeddings(texts, model):
        return SimpleNamespace(
            model=model,
            data=[SimpleNamespace(index=i, embedding=[1.0, 0.0]) for i in range(len(texts))],
        )

    transport = SimpleNamespace(embeddings=fake_embeddings, close=lambda: None)
    monkeypatch.setattr(
        sync, "Dense", lambda path, config: Dense(path, config, transport=transport)
    )

    def unexpected_lite_call(*args, **kwargs):
        pytest.fail("Lite не должен вызываться при подготовке этого снимка")

    monkeypatch.setattr(sync.Lite, "request", unexpected_lite_call)
    _, state = sync.publish(
        root, folder, sync.build(root, folder, cfg, RegistrySnapshot.load(registry))
    )
    return cfg, "clinical-" + state["generation"]


def test_upload_runs_real_worker_and_saves_no_mention(
    local_session, prepared_snapshot, tmp_path, monkeypatch
):
    cfg, version = prepared_snapshot
    for name, value in {
        "AI_MODE": "network",
        "AI_USE_BACKEND_REFERENCE": "false",
        "AI_BACKEND_REVISION": "1" * 40,
        "AI_LIBRARY_REVISION": "2" * 40,
    }.items():
        monkeypatch.setenv(name, value)

    marker = tmp_path / "worker-network-attempt"
    repo = Path(__file__).resolve().parents[1]
    bootstrap = f"""
import runpy
import sys
from pathlib import Path
def forbid(event, args):
    if event in {{
        "socket.__new__", "socket.connect", "socket.sendto", "socket.sendmsg",
        "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
    }}:
        Path({str(marker)!r}).write_text(event)
        raise PermissionError("Network is forbidden in this test")
sys.addaudithook(forbid)
import dotenv
dotenv.dotenv_values = lambda *a, **k: {{}}
sys.path.insert(0, {str(repo)!r})
runpy.run_module("app.services.integration_worker", run_name="__main__")
"""
    env = {name: os.environ[name] for name in ("SystemRoot", "TEMP", "TMP") if name in os.environ}
    env.update(cfg, GIGACHAT_ACCESS_TOKEN="synthetic-placeholder")
    calls = []
    real_run = integration_client.subprocess.run

    def run(command, **kwargs):
        assert command == [sys.executable, "-m", "app.services.integration_worker"]
        calls.append(command)
        return real_run([sys.executable, "-c", bootstrap], env=env, cwd=tmp_path, **kwargs)

    def unexpected_http(*args, **kwargs):
        pytest.fail("В тесте разрешён только транспорт TestClient")

    monkeypatch.setattr(integration_client.subprocess, "run", run)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected_http)

    app = create_app()
    app.dependency_overrides[get_session] = local_session
    with TestClient(app) as client:
        response = client.post(
            "/applications",
            files={"file": ("synthetic.xlsx", workbook_bytes(links=[["i1", "d1"]]))},
        )
        assert response.status_code == 201, response.text
        card = response.json()
        assert card["application"]["status"] == "analyzed", card
        identifier = card["application"]["id"]
        first, unlinked = card["items"]
        assert first["mnn"] == "Фиктозол"
        assert unlinked["checks"] == []
        (check,) = first["checks"]
        assert check["category"] is None and check["needs_review"]
        assert client.get(f"/applications/{identifier}").json() == card
        response = client.get(f"/applications/{identifier}/ai-report")
        assert response.status_code == 200, response.text
        (report_check,) = response.json()["checks"]
        assert report_check["reasons"] == ["NO_EVIDENCE"]
        assert report_check["ai_proposed_category"] is None

    with contextmanager(local_session)() as session:
        result = session.get(ApplicationAIResult, UUID(identifier)).result
    assert result["manifest"]["clinical"]["version"] == version
    assert result["usage"]["calls"] == 0
    assert (
        "МНН не найдено в тексте выбранной редакции" in result["pairs"][0]["explanation"]["comment"]
    )
    assert len(calls) == 1
    assert not marker.exists(), marker.read_text() if marker.exists() else ""

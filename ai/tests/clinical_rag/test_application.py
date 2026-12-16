from hashlib import sha256
import json

import pytest
from openpyxl import load_workbook

from llm_rag.clinical_rag.application import Application, catalog
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.demo import make_demo
from llm_rag.clinical_rag.report import save
from llm_rag.clinical_rag.engines import LivePro
from llm_rag.clinical_rag.vectors import public_encoder
from llm_rag.embeddings import EmbeddingError


@pytest.fixture()
def sample(tmp_path):
    registry = tmp_path / "registry.json"
    date = "2026-01-01"
    registry.write_text(
        json.dumps(
            dict(
                version="test",
                as_of=date,
                registrations=[
                    dict(
                        registration=str(i),
                        trade_name=name,
                        mnn=name,
                        source=dict(
                            title="Test",
                            version="v1",
                            location="x",
                            retrieved_at=date,
                            quote=name,
                            url="https://grls.rosminzdrav.ru/",
                        ),
                    )
                    for i, name in enumerate(["Кетопрофен", "Дроперидол", "Метформин"])
                ],
            )
        ),
        encoding="utf-8",
    )
    raw = dict(
        id="295_4",
        status=0,
        apply_status="Применяется",
        name="Мигрень",
        adult=True,
        child=True,
        mkb="G43",
        obj={
            "sections": [
                {
                    "title": "3. Лечение",
                    "content": "<p>Кетопрофен рекомендуется для лечения заболевания.</p>"
                    "<p>Рекомендуется для купирования приступов кетопрофен.</p>"
                    "<p>Не рекомендовано применение дроперидола.</p>",
                }
            ]
        },
    )
    blob = json.dumps(raw).encode()
    (tmp_path / "295_4.raw.json").write_bytes(blob)
    (tmp_path / "manifest.json").write_text(
        json.dumps([dict(edition="295_4", source_sha256=sha256(blob).hexdigest())])
    )
    card = tmp_path / "sample.xlsx"
    make_demo(card)
    with ClinicalIndex(":memory:") as db:
        app = Application(db, tmp_path, registry)
        yield app, card


def test_workbook_to_report(sample, tmp_path):
    app, card = sample
    data = app.run(card)
    assert data["totals"] == {"RUB": "1020"}
    one, two, three = data["rows"]
    assert one["category"] == "А" and one["evidence"]
    assert two["category"] is None and two["status"] == "NO_MENTION" and two["packets"] == 0
    assert three["category"] is None
    one["purchase"] = "<script>alert(1)</script>"
    page = save(data, tmp_path / "output")
    assert "&lt;script&gt;" in page.read_text(encoding="utf-8")
    assert json.loads(page.with_name("result.json").read_text(encoding="utf-8")) == data


def test_multiple_diagnoses_no_double_count_children_and_unlinked(sample):
    app, card = sample
    book = load_workbook(card)
    book["Диагнозы"].append(["D2", "Мигрень", "G43.0", 12, "child", "295_4"])
    book["Связи"].append(["P1", "D2"])
    book["Покупки"].append(["P4", "Unknown", None, 2, 100, "RUB"])
    book.save(card)
    data = app.run(card)
    assert data["totals"] == {"RUB": "1120"}
    assert data["rows"][1]["status"] != "AGE_MISMATCH"
    assert data["rows"][-1]["status"] == "UNLINKED"
    assert len(data["rows"]) == 5


def test_code_conflict(sample):
    app, card = sample
    book = load_workbook(card)
    book["Диагнозы"]["C2"] = "J45"
    book.save(card)
    assert all(r["status"] == "ICD_MISMATCH" and r["category"] is None for r in app.run(card)["rows"])


def test_manifest_mismatch(sample):
    app, card = sample
    (card.parent / "295_4.raw.json").write_text("{}")
    with pytest.raises(ValueError):
        catalog(card.parent)


def test_pro_contract_excludes_application_fields(sample):
    app, card = sample

    class Provider:
        calls = 0

        def complete_json(self, data, instruction, schema):
            self.calls += 1
            assert data["diagnosis"] == "Мигрень"
            assert set(data) == {"diagnosis", "inn", "fragments"}
            assert "DEMO-01" not in json.dumps(data)
            assert "category" not in schema["properties"]["claims"]["items"]["properties"]
            return {"claims": []}

    app.live = object.__new__(LivePro)
    app.live.provider = Provider()
    rows = app.run(card)["rows"]
    assert app.live.provider.calls and all(r["category"] is None for r in rows)
    assert rows[1]["status"] == "NO_MENTION"
    assert all(r["status"] != "PROVIDER_ERROR" for r in rows)


def test_embeddings_only_allow_source_strings(sample):
    app, card = sample
    app.run(card)
    encoder = public_encoder({}, app.index.blocks("295_4"), "Кетопрофен")
    with pytest.raises(EmbeddingError):
        encoder.embed_documents(["DEMO-01"])
    with pytest.raises(EmbeddingError):
        encoder.embed_query("DEMO-01")


@pytest.mark.parametrize(
    ("html", "letter", "citations"),
    [
        ("<p>Фиктозол относится к группе МБА.</p><p>Рекомендуется МБА для лечения заболевания.</p>", "А", 2),
        ("<p>Рекомендуется МБА для лечения заболевания.</p>", None, 0),
        ("<p>Рекомендуется фиктозол для уменьшения боли.</p>", "Б", 1),
        ("<p>Для лечения заболевания эффективность не доказана у фиктозола.</p>", "В", 1),
        ("<p>Фиктозол упомянут в протоколе исследования.</p>", None, 0),
        ("<p>При тяжелом течении рекомендуется фиктозол для лечения заболевания.</p>", None, 0),
    ],
)
def test_local_role_boundary(tmp_path, html, letter, citations):
    from llm_rag.clinical_rag.indexer import prepare
    from llm_rag.clinical_rag.pro import evaluate
    from llm_rag.clinical_rag.retriever import retrieve
    from llm_rag.clinical_rag.engines import local_extract

    data = dict(
        id="42_1",
        status=0,
        apply_status="Применяется",
        name="Тест",
        obj={"sections": [dict(title="3. Лечение", content=html)]},
    )
    p = tmp_path / "42_1.raw.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    with ClinicalIndex(":memory:") as db:
        prepare(db, p)
        result = evaluate(retrieve(db, "42_1", "Фиктозол"), "Тест", local_extract, focused=True)
        assert result.proposed_category == letter and len(result.citations) == citations


def test_managed_facade(sample, tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from llm_rag.clinical_rag import sync
    from llm_rag.clinical_rag.dense import Dense
    from llm_rag.integration import IntegrationOptions, analyze_request
    from llm_rag.integration_excel import read_integration_card
    from llm_rag.ml2.registry import RegistrySnapshot
    from llm_rag import runtime

    _, card = sample
    root = tmp_path / "managed"
    registry = tmp_path / "registry.json"
    cfg = {
        "RAG_CLINICAL_IDS": "295",
        "RAG_CLINICAL_REGISTRY": str(registry),
        "GIGACHAT_EMBEDDING_DIMENSION": "2",
    }

    def download(folder, ids):
        for name in ("295_4.raw.json", "manifest.json"):
            (folder / name).write_bytes((tmp_path / name).read_bytes())

    def vectors(texts, model):
        return SimpleNamespace(
            model=model, data=[SimpleNamespace(index=i, embedding=[1.0, 2.0]) for i in range(len(texts))]
        )

    client = SimpleNamespace(embeddings=vectors, close=lambda: None)
    monkeypatch.setattr(sync, "Dense", lambda p, c: Dense(p, c, transport=client))
    monkeypatch.setattr(sync, "download", download)
    monkeypatch.setattr(sync, "config", lambda: (tmp_path, cfg))
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path / "empty")
    sync.refresh(root, cfg, RegistrySnapshot.load(registry))
    calls = []

    class Provider:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request_limits(self, **kwargs):
            return nullcontext()

        def complete_json(self, data, *args):
            calls.append(data["inn"])
            if data["inn"] == "Кетопрофен":
                ref = next(
                    (
                        s["id"]
                        for f in data["fragments"]
                        for s in f["sentences"]
                        if "для лечения заболевания" in s["text"]
                    ),
                    None,
                )
                if ref is None:
                    return {"claims": []}
                return {
                    "claims": [
                        dict(
                            role="CORE_TREATMENT",
                            ref=ref,
                            target_ref=None,
                            purpose="для лечения заболевания",
                            conditions=[],
                        )
                    ]
                }
            return {"claims": []}

    monkeypatch.setattr(runtime, "ML2GigaChatProvider", Provider)
    request = read_integration_card(card)
    options = IntegrationOptions(clinical_dir=str(root))
    result = analyze_request(request, options=options)
    assert result.retrieval_info.method == "vector"
    assert result.pairs[0].decision.proposed_category == "А"
    assert result.pairs[0].evidence_status == "VERIFIED"
    assert result.pairs[1].decision.proposed_category is None
    assert set(calls) == {"Кетопрофен", "Дроперидол"}
    assert "NO_EVIDENCE" in result.pairs[1].reasons
    calls.clear()
    (root / "current.json").write_text("{}")
    result = analyze_request(request, options=options)
    assert not calls and all("SOURCE_ERROR" in pair.reasons for pair in result.pairs)

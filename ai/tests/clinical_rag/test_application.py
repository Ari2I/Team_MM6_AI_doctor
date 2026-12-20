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


def test_unknown_diagnosis_blocks_even_with_valid_icd(sample):
    app, card = sample
    book = load_workbook(card)
    book["Диагнозы"]["B2"] = "Другой диагноз"
    book.save(card)
    app.live = lambda *_: pytest.fail("No network")
    rows = app.run(card)["rows"]
    assert rows and all(r["status"] == "DIAGNOSIS_MISMATCH" and r["category"] is None for r in rows)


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
        (
            "<p>Фиктозол относится к группе учебных средств.</p>"
            "<p>Рекомендуются препараты группы учебных средств для лечения заболевания.</p>",
            "А",
            2,
        ),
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


@pytest.fixture
def managed(sample, tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from llm_rag.clinical_rag import sync
    from llm_rag.clinical_rag.dense import Dense
    from llm_rag.integration import IntegrationOptions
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
    public_payloads = []

    class Provider:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request_limits(self, **kwargs):
            return nullcontext()

        def complete_json(self, data, instructions, schema):
            from llm_rag.clinical_rag.role_pilot import PUBLIC_PROMPT

            calls.append(data["inn"])
            public_payloads.append(data)
            if instructions == PUBLIC_PROMPT:
                ref = next(
                    (f["fragment_id"] for f in data["fragments"]
                     if f["text"] == "Кетопрофен рекомендуется для лечения заболевания."),
                    None,
                )
                return dict(
                    category="А" if ref else "СВЕРКА",
                    refs=[ref] if ref else [],
                    conditions=[],
                    reason="Прямое назначение." if ref else "Нет прямого назначения.",
                )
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
    return request, options, calls, public_payloads


def test_managed_facade(managed):
    from pathlib import Path
    from llm_rag.integration import analyze_request

    request, options, calls, public_payloads = managed
    root = Path(options.clinical_dir)
    result = analyze_request(request, options=options)
    assert result.retrieval_info.method == "vector"
    assert result.pairs[0].decision.proposed_category == "А"
    assert result.pairs[0].evidence_status == "VERIFIED"
    assert result.pairs[1].decision.proposed_category is None
    assert set(calls) == {"Кетопрофен", "Дроперидол"}
    assert "NO_EVIDENCE" in result.pairs[1].reasons
    calls.clear()
    public_payloads.clear()
    request.diagnoses[0].name = "Мигрень; тяжелый приступ"
    request.request_id = "LOCAL_ONLY_42"
    result = analyze_request(request, options=options)
    assert result.pairs[0].evidence_status == "VERIFIED"
    assert result.request.diagnoses[0].name == "Мигрень; тяжелый приступ"
    assert public_payloads and all(data["diagnosis"] == "Мигрень" for data in public_payloads)
    serialized = json.dumps(public_payloads, ensure_ascii=False)
    assert "LOCAL_ONLY_42" not in serialized and "тяжелый приступ" not in serialized
    assert "DEMO-01" not in serialized
    calls.clear()
    request.diagnoses[0].recommendation_edition = "295_3"
    result = analyze_request(request, options=options)
    assert not calls and all("NEEDS_REVIEW" in p.reasons for p in result.pairs)
    assert "295_4" in result.pairs[0].staff_actions[0]
    request.diagnoses[0].recommendation_edition = "295_4"
    request.diagnoses[0].name = "Мигрень; другой диагноз"
    result = analyze_request(request, options=options)
    assert not calls and all("DIAGNOSIS_MISMATCH" in p.reasons for p in result.pairs)
    (root / "current.json").write_text("{}")
    result = analyze_request(request, options=options)
    assert not calls and all("SOURCE_ERROR" in pair.reasons for pair in result.pairs)


@pytest.mark.parametrize("name", [
    "Мигрень. После обследования диагноз исключён.",
    "Мигрень, диагноз не подтвердился.",
    "Мигрень, диагноз не подтверждён.",
    "Мигрень. Установлен другой диагноз.",
])
def test_rejected_diagnosis_cannot_get_a_public_role(managed, name):
    from llm_rag.integration import analyze_request

    request, options, calls, payloads = managed
    request.diagnoses[0].name = name
    result = analyze_request(request, options=options)
    assert not calls and not payloads
    assert len(result.pairs) == 3
    assert all("DIAGNOSIS_MISMATCH" in p.reasons and p.decision.proposed_category is None for p in result.pairs)


@pytest.mark.parametrize("name", [
    "Рецидивирующая мигрень", "Мигрень; бронхита нет",
    "Мигрень, жалобы усиливаются к вечеру", "Тяжёлая эпизодическая мигрень с головокружением",
])
@pytest.mark.parametrize("roles", [True, False], ids=["default", "manual"])
def test_local_qualifiers_respect_role_policy(managed, name, roles, monkeypatch):
    from llm_rag.clinical_rag import sync
    from llm_rag.integration import analyze_request

    if not roles:
        _, cfg = sync.config()
        monkeypatch.setitem(cfg, "RAG_ROLE_PROPOSALS", "0")
    request, options, calls, payloads = managed
    request.diagnoses[0].name = name
    # Две покупки с одинаковым МНН используют одну подборку.
    request.purchases[2].name = request.purchases[0].name
    result = analyze_request(request, options=options)
    assert result.request.diagnoses[0].name == name
    assert len(result.pairs) == 3
    if roles:
        assert calls == ["Кетопрофен"]
        assert payloads[0]["diagnosis"] == "Мигрень"
        assert name not in json.dumps(payloads, ensure_ascii=False)
        assert [p.decision.proposed_category for p in result.pairs] == ["А", None, "А"]
        for pair in result.pairs:
            assert pair.decision.requires_review and "NEEDS_REVIEW" in pair.reasons
            assert pair.evidence_status == "INSUFFICIENT_DATA"
        assert result.pairs[0].citations == result.pairs[2].citations
        assert result.pairs[0].citations[0].quote == "Кетопрофен рекомендуется для лечения заболевания."
        return
    assert not calls and not payloads
    assert all("NEEDS_REVIEW" in p.reasons and p.decision.proposed_category is None for p in result.pairs)
    assert result.pairs[0].staff_actions == result.pairs[2].staff_actions
    action = result.pairs[0].staff_actions[0]
    assert "295_4" in action and "абз." in action and name not in action
    assert "не найдено" in result.pairs[1].staff_actions[0]


def test_standalone_manual_qualifiers_skip_models(sample):
    app, card = sample
    book = load_workbook(card)
    book["Диагнозы"]["B2"] = "Мигрень; бронхита нет"
    book.save(card)
    app.live = lambda *_: pytest.fail("No model calls on unresolved qualifiers")
    app.vector_cfg = {}
    row = app.run(card)["rows"][0]
    assert row["status"] == "NEEDS_REVIEW" and row["category"] is None
    assert row["candidates"]


@pytest.mark.parametrize("damage", ["missing", "expired", "corrupt", "missing_vectors"])
def test_managed_snapshot_required_before_classification(managed, damage):
    from pathlib import Path
    from llm_rag.integration import analyze_request

    request, options, calls, _ = managed
    root = Path(options.clinical_dir)
    pointer = root / "current.json"
    state = json.loads(pointer.read_bytes())
    if damage == "missing":
        pointer.unlink()
    elif damage == "expired":
        pointer.write_text(json.dumps(dict(state, checked=0)))
    elif damage == "corrupt":
        (root / state["generation"] / "links.json").write_text("{}")
    else:
        (root / "dense.sqlite").unlink()
    result = analyze_request(request, options=options)
    assert not calls and result.usage.calls == 0
    assert len(result.pairs) == 3 and all("SOURCE_ERROR" in pair.reasons for pair in result.pairs)
    assert all(pair.decision.classification_basis == "NONE" for pair in result.pairs)


def test_managed_mode_is_opt_in(sample, tmp_path, monkeypatch):
    from time import monotonic
    from llm_rag import runtime
    from llm_rag.ml2.registry import RegistrySnapshot
    from llm_rag.integration import IntegrationOptions
    from llm_rag.integration_excel import read_integration_card

    _, card = sample
    monkeypatch.delenv("RAG_CLINICAL_DIR", raising=False)
    monkeypatch.delenv("RAG_NETWORK_TERMS", raising=False)
    monkeypatch.setattr(runtime, "source_root", lambda: None)
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path)
    registry = RegistrySnapshot.load(tmp_path / "registry.json")
    monkeypatch.setattr(runtime, "_registry", lambda *args: registry)
    seen = []

    def legacy(*args, **kwargs):
        seen.append(args[1])
        return None, {}, set()

    monkeypatch.setattr(runtime, "_clinical", legacy)
    resources = runtime.prepare_resources(
        read_integration_card(card), True, IntegrationOptions(), monotonic()
    )
    assert seen == [registry] and resources.prepared_pairs is None
    assert resources.embedding_factory is not None


@pytest.mark.parametrize("required", [{}, {"severity": "тяжёлая"}])
def test_installed_rules_respect_no_mention_and_uncovered_pairs_use_pro(
    managed, tmp_path, monkeypatch, required
):
    from types import SimpleNamespace
    from llm_rag import runtime
    from llm_rag.integration import analyze_request

    request, options, calls, payloads = managed
    request.diagnoses[0].name = "Мигрень; тяжелый приступ"
    folder = tmp_path / "empty"
    folder.mkdir()
    (folder / "current.json").write_text("{}")
    path = folder / "approved.json"
    fragments = []
    for inn in ("Кетопрофен", "Метформин"):
        quote = f"Синтетическое правило для {inn}"
        fragments.append(
            dict(
                fragment_id=inn,
                source_id="manual",
                inn=inn,
                location="1",
                text=quote,
                diagnosis=request.diagnoses[0].name,
                required_context=required,
                assertions=[
                    dict(
                        claim_id=inn,
                        kind="CATEGORY",
                        category="Б",
                        dosage_status=None,
                        dosage=None,
                        upstream_reason=quote,
                        text=quote,
                        quote=quote,
                    )
                ],
            )
        )
    path.write_text(
        json.dumps(
            dict(
                corpus_version="approved",
                sources=[dict(source_id="manual", title="Правила", source_type="PROTOCOL", version="1")],
                fragments=fragments,
            )
        )
    )
    stub = SimpleNamespace(
        manifest=SimpleNamespace(resources=[SimpleNamespace(resource_id="rules", kind="corpus")]),
        resource_path=lambda _: path,
    )
    monkeypatch.setattr(runtime, "load_data", lambda _: stub)
    result = analyze_request(request, options=options)
    assert result.manifest.corpus.version == "approved"
    rule, absent, uncovered = result.pairs
    if required:
        assert "NEEDS_CONTEXT" in rule.reasons and rule.decision.classification_basis == "NONE"
    else:
        assert rule.decision.upstream_rule_category == "Б" and rule.decision.proposed_category is None
    assert absent.decision.classification_basis == "NONE" and "NO_EVIDENCE" in absent.reasons
    assert uncovered.inn == "Дроперидол" and set(calls) == {uncovered.inn}
    assert all(p["diagnosis"] == "Мигрень" for p in payloads)


def test_benchmark_replays_one_snapshot_without_model_calls(managed, monkeypatch):
    from pathlib import Path
    from llm_rag.clinical_rag import benchmark, sync
    from llm_rag.ml2.registry import RegistrySnapshot

    request, options, calls, _ = managed
    _, cfg = sync.config()
    root = Path(options.clinical_dir)
    registry = RegistrySnapshot.load(Path(cfg["RAG_CLINICAL_REGISTRY"]))
    reference = []
    for link in request.links:
        reference.append(
            dict(
                request_id=request.request_id,
                item_id=link.item_id,
                diagnosis_id=link.diagnosis_id,
                expected_category=None,
                excerpts=[],
                supporting_ids=[],
            )
        )
    excerpt = dict(
        id="1",
        edition="295_4",
        official=dict(
            edition="295_4",
            paragraphs=[{"text": "Кетопрофен рекомендуется для лечения заболевания."}],
        ),
    )
    reference[0].update(expected_category="А", supporting_ids=["1"], excerpts=[excerpt])
    gold = {"links": reference}
    reads = []

    def read(*args, **kwargs):
        reads.append(1)
        return sync.current(*args, **kwargs)

    monkeypatch.setattr(benchmark, "current", read)
    variants = benchmark.replay(iter([request]), gold, root, cfg, registry, compare=True)
    assert not calls and len(reads) == 1
    assert set(variants) == {"fts", "fts_lite", "hybrid"}
    for report in variants.values():
        assert report["outcomes"] == {"READY": 2, "NO_MENTION": 1}
        assert report["positive_delivered"] == report["available"] == 1
        assert report["packets"] >= 2
    with pytest.raises(ValueError, match="Duplicate or unknown"):
        benchmark.replay([request, request], gold, root, cfg, registry)
    pointer = root / "current.json"
    state = json.loads(pointer.read_bytes())
    pointer.write_text(json.dumps(dict(state, checked=0)))
    with pytest.raises(ValueError, match="refresh"):
        benchmark.replay([request], gold, root, cfg, registry)
    assert benchmark.replay([request], gold, root, cfg, registry, archived=True)["expired"]
    pointer.write_text(json.dumps(dict(state, checked=state["checked"] + 86400)))
    with pytest.raises(ValueError, match="timestamp"):
        benchmark.replay([request], gold, root, cfg, registry, archived=True)


def test_managed_overflow_has_staff_action_but_no_model_call(managed, monkeypatch):
    from dataclasses import replace
    from llm_rag.clinical_rag import bridge
    from llm_rag.integration import analyze_request

    request, options, calls, payloads = managed
    original = bridge.retrieve

    def many_hits(*args, **kwargs):
        result = original(*args, **kwargs)
        if not result.hits:
            return result
        hit = result.hits[0]
        hits = tuple(
            replace(hit, block=replace(hit.block, ordinal=i, locator=f"абз. {i}"), related=())
            for i in range(1, 51)
        )
        return replace(result, hits=hits, direct_count=len(hits))

    monkeypatch.setattr(bridge, "retrieve", many_hits)
    response = analyze_request(request, options=options)
    assert not calls and not payloads
    assert not response.unprocessed_pairs
    assert "NEEDS_REVIEW" in response.pairs[0].reasons
    assert "Вне подборки" in response.pairs[0].staff_actions[0]
    assert all(not pair.decision.proposed_category for pair in response.pairs)


def test_same_diagnosis_different_patients_do_not_share_applicability(managed, monkeypatch):
    from dataclasses import replace
    from pathlib import Path
    from llm_rag.clinical_rag import bridge, sync
    from llm_rag.integration_contracts import LocalConditions
    from llm_rag.ml2.registry import RegistrySnapshot

    request, options, _, _ = managed
    _, cfg = sync.config()
    root = Path(options.clinical_dir)
    registry = RegistrySnapshot.load(Path(cfg["RAG_CLINICAL_REGISTRY"]))
    first = request.diagnoses[0]
    first.conditions = LocalConditions(age_years="12")
    second = first.model_copy(update={"diagnosis_id": "extra", "conditions": LocalConditions(age_years="32")})
    request.diagnoses.append(second)
    link = request.links[0]
    links = [link, link.model_copy(update={"diagnosis_id": "extra"})]
    original = bridge.retrieve

    def with_age(*args, **kwargs):
        result = original(*args, **kwargs)
        hit = result.hits[0]
        age = replace(hit.block, text="Взрослым рекомендуется учебное средство.")
        return replace(result, hits=(replace(hit, block=age, related=()),))

    monkeypatch.setattr(bridge, "retrieve", with_age)
    _, _, _, prepared, _, _ = bridge.prepare(request, registry, float("inf"), links, (), root, cfg)
    values = [prepared[item.item_id, item.diagnosis_id] for item in links]
    assert [r.hits[0].checks[0][2] for r, _, _ in values] == ["contradicted", "confirmed"]
    assert values[0][2][0][0].fragment_id != values[1][2][0][0].fragment_id

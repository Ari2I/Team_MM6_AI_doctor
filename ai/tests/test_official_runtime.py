"""Публичный фасад получает каталог, редакцию и эмбеддинги без переключателей."""
import json

import httpx
import pytest

from llm_rag.integration import analyze_request, IntegrationOptions
from llm_rag.integration_contracts import LocalConditions
from llm_rag.ml2.pipeline import ML2Pipeline
from tests.test_integration import request as multi_request
from tests.test_integration_model import FakeClient, model_request, resources
from tests.test_vectors import FixedEmbedder
from tests.ml2.test_ml2 import complete, QUOTE


class OfficialClient(FakeClient):
    def complete_json(self, payload, system, schema):
        self.calls += 1
        response = complete(None, None)
        response["evidence"][0]["fragment_id"] = payload["fragments"][0]["fragment_id"]
        return response


def test_official_sources_fall_back_to_verified_cache_when_api_is_unavailable(
    monkeypatch, tmp_path
):
    from llm_rag.ml2 import official
    from llm_rag.ml2.clinicalrecs import CachedRecommendation, CatalogCandidate

    candidate = CatalogCandidate(
        title="Кэшированная КР",
        edition_id="7_2",
        published_at="2026-01-01",
        population="Взрослые",
        icd10=("J45",),
        page_url="https://xn--80ahcaaarabfanddhyjjq1br6ji.xn--p1ai/kr/test-7",
        primary_url="https://cr.minzdrav.gov.ru/preview-cr/7_2",
    )
    cached = CachedRecommendation(
        recommendation=official.ClinicalRecommendation(
            page_url=candidate.page_url,
            title=candidate.title,
            edition_id=candidate.edition_id,
            year="2026",
            population=candidate.population,
            icd10=("J45",),
            status="действует",
            application_status="Применяется",
            source_label="Рубрикатор Минздрава России",
            primary_url=candidate.primary_url,
            segments=(official.TreatmentSegment("лечение", "Кэшированный фрагмент"),),
            retrieved_at="2026-01-01T00:00:00+00:00",
        ),
        cache_state="FRESH_CACHE",
        checked_at="2026-01-01T00:00:00+00:00",
    )
    failure = httpx.ConnectError("source unavailable")
    monkeypatch.setattr(official, "_get", lambda *args, **kwargs: (_ for _ in ()).throw(failure))
    monkeypatch.setattr(
        official,
        "recommendations_for_diagnosis",
        lambda *args, **kwargs: (candidate,),
    )
    monkeypatch.setattr(
        official,
        "fetch_recommendation",
        lambda *args, **kwargs: cached,
    )

    sources = official.ClinicalSources(cache_dir=tmp_path)
    assert list(sources.candidates("J45.9", "Взрослые")) == [candidate]
    assert sources.load(candidate) is cached


@pytest.mark.parametrize(
    "passport,accepted",
    [("I10/I11/I12/I13/I15/I95.2", True), ("I10, I11, I12", True),
     ("I10, I11/I12", True), ("I10/I12/I95.2", False)],
)
def test_official_passport_code_list(monkeypatch, passport, accepted):
    from llm_rag.ml2 import official

    def public_json(operation, **kwargs):
        if operation == "GetJsonClinrecs":
            return [dict(id="7_2", age=3, status=0, apply_status="Применяется",
                         name="Гипертензия", Mkb=["I11"], publish_date="2026-01-01")]
        return dict(id="7_2", adult=True, child=True, name="Гипертензия", status=0,
                    apply_status="Применяется", publish_date="2026-01-01", mkb=passport,
                    obj={"sections": [dict(title="3. Лечение", content="<p>Фрагмент</p>")]})

    monkeypatch.setattr(official, "_get", public_json)
    sources = official.ClinicalSources()
    candidates = list(sources.candidates("I11.0", None))
    if accepted:
        rec = official.select_edition(sources, candidates, code="I11.0", age=None, edition="7_2")
        assert "I11" in rec.recommendation.icd10
    else:
        with pytest.raises(official.SelectionError, match="Паспорт"):
            official.select_edition(sources, candidates, code="I11.0", age=None, edition="7_2")


def test_facade_builds_resources_from_current_official_edition(monkeypatch, tmp_path):
    from llm_rag import runtime
    from llm_rag.ml2 import official

    calls = []
    client = OfficialClient()
    registry = resources(client).registry
    vector = FixedEmbedder()
    def public_json(operation, *, deadline, **params):
        calls.append((operation, params))
        if operation == "GetJsonClinrecs":
            return [dict(id="7_2", age=3, status=0, apply_status="Применяется", name="J45.9",
                         Mkb=["J45"], publish_date="2026-01-01")]
        assert params == {"id": "7_2"}
        return dict(id="7_2", adult=True, child=True, name="J45.9", status=0,
                    apply_status="Применяется", publish_date="2026-01-01", mkb="J45",
                    obj={"sections": [dict(title="3. Лечение", content=f"<p>Тестовое вещество. {QUOTE}</p>")]})

    monkeypatch.setattr(official, "_get", public_json)
    monkeypatch.setattr(runtime, "_registry", lambda *args: registry)
    monkeypatch.setattr(runtime, "source_root", lambda: None)
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path)
    monkeypatch.delenv("RAG_NETWORK_TERMS", raising=False)
    monkeypatch.setattr(runtime, "ML2GigaChatProvider", lambda **_: client)
    monkeypatch.setattr(runtime, "corpus_embedder", lambda *args, **kwargs: vector)
    requested_codes = []
    candidates = official.ClinicalSources.candidates

    def trace_candidates(source, code, age):
        requested_codes.append(code)
        return candidates(source, code, age)

    monkeypatch.setattr(official.ClinicalSources, "candidates", trace_candidates)
    request = multi_request(3)
    request.diagnoses[0].name = "J45.9"
    request.diagnoses[1].icd10 = "A10"
    request.diagnoses[2].icd10 = "B20"
    request.diagnoses[0].icd10 = "J45.9"
    result = analyze_request(request, options=IntegrationOptions(max_pairs=1))
    assert requested_codes == ["J45.9"]
    assert [(p.diagnosis_id, p.reason) for p in result.unprocessed_pairs] == [
        ("D1", "BUDGET_EXHAUSTED"), ("D2", "BUDGET_EXHAUSTED")
    ]
    assert calls == [("GetJsonClinrecs", {}), ("GetClinrec", {"id": "7_2"})]
    assert vector.queries and result.retrieval_info.method == "vector"
    assert client.closed and result.pairs[0].generation_mode == "MODEL"
    assert result.pairs[0].citations[0].url.endswith("/7_2")
    assert result.pairs[0].citations[0].quote == QUOTE


def test_registry_failure_is_visible_to_backend(monkeypatch):
    def unavailable(cache, deadline):
        raise OSError("ГРЛС недоступен")

    monkeypatch.setattr("llm_rag.runtime._registry", unavailable)
    result = analyze_request(model_request())
    assert result.pairs[0].reasons == ["SOURCE_ERROR"]
    assert result.usage.calls == 0


def test_public_facade_uses_pro_addresses_and_checks_local_age(monkeypatch, tmp_path):
    from llm_rag import runtime
    from llm_rag.ml2 import official

    text = "Тестовое вещество применяется для снятия симптомов у пациентов от 18 лет."

    class ProClient(OfficialClient):
        scope = "GIGACHAT_API_PERS"

        def complete_json(self, payload, system, schema):
            self.calls += 1
            assert set(payload) == {"diagnosis", "inn", "fragments"}
            assert "sentences" in payload["fragments"][0]
            assert "46.25" not in json.dumps(payload)
            ref = payload["fragments"][0]["sentences"][0]["id"]
            return {"claims": [dict(ref=ref, role="SUPPORTIVE_TREATMENT", action="recommend",
                                    category="Б", purpose="снятия симптомов", conditions=[ref],
                                    target_ref=None, explanation="Симптоматическая цель.")]}

    client = ProClient()
    vector = FixedEmbedder()
    registry = resources(client).registry

    def public_json(operation, **kwargs):
        if operation == "GetJsonClinrecs":
            return [dict(id="7_2", age=3, status=0, apply_status="Применяется",
                         name="J45.9", Mkb=["J45"], publish_date="2026-01-01")]
        return dict(id="7_2", adult=True, child=True, name="J45.9", status=0,
                    apply_status="Применяется", publish_date="2026-01-01", mkb="J45",
                    obj={"sections": [dict(title="3. Лечение", content=f"<p>{text}</p>")]})

    monkeypatch.setattr(official, "_get", public_json)
    monkeypatch.setattr(runtime, "_registry", lambda *args: registry)
    monkeypatch.setattr(runtime, "source_root", lambda: None)
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "corpus_embedder", lambda *args, **kwargs: vector)
    monkeypatch.setattr(runtime, "ML2GigaChatProvider", lambda **_: client)
    monkeypatch.delenv("RAG_NETWORK_TERMS", raising=False)
    monkeypatch.setenv("GIGACHAT_MODEL", "GigaChat-2-Pro")
    request = model_request()
    request.diagnoses[0].icd10 = "J45.9"
    request.diagnoses[0].conditions = LocalConditions(age_years="46.25", source_cells={"age": "Диагнозы!D3"})

    result = analyze_request(request)
    pair = result.pairs[0]
    assert vector.queries and client.closed
    assert pair.decision.proposed_category == "Б"
    assert pair.evidence_status == "VERIFIED"
    assert pair.citations[0].quote == text
    assert pair.pro_grounds[0].conditions[0].source_cell == "Диагнозы!D3"
    assert "Диагнозы!D3" in result.human_report["items"][0]["established"][0]["text"]
    assert result.manifest.policy.version == pair.policy_version

    request.purchases[0].name = "Препарат отсутствует в ГРЛС"
    result = analyze_request(request)
    assert result.pairs[0].reasons == ["INN_UNRESOLVED"]
    assert result.pairs[0].policy_version == result.manifest.policy.version


@pytest.mark.parametrize(
    "conditions,expected_edition",
    [
        ({"age_group": "adult"}, "7_2"),
        ({"age_group": "child"}, "8_1"),
        ({}, None),
        ({"age_years": "17.99"}, "8_1"),
        ({"age_group": "adult", "age_years": "54.25"}, "7_2"),
    ],
)
def test_public_facade_selects_age_edition_and_sends_only_public_data(
    monkeypatch, tmp_path, conditions, expected_edition,
):
    from llm_rag import runtime
    from llm_rag.ml2 import official

    calls = []
    classification_payloads, generation_payloads = [], []

    class RecordingClient(OfficialClient):
        def complete_json(self, payload, system, schema):
            classification_payloads.append(payload)
            return super().complete_json(payload, system, schema)

        def generate(self, payload):
            generation_payloads.append(payload)
            return super().generate(payload)

    client = RecordingClient()
    registry = resources(client).registry
    vector = FixedEmbedder()
    rows = [
        dict(id=edition, age=age, status=0, apply_status="Применяется", name="J45.9",
             Mkb=["J45"], publish_date="2026-01-01")
        for edition, age in [("7_2", 1), ("8_1", 2)]
    ]

    def public_json(operation, *, deadline, **params):
        calls.append((operation, params))
        if operation == "GetJsonClinrecs":
            return rows
        row = next(r for r in rows if r["id"] == params["id"])
        return dict(row, adult=row["age"] == 1, child=row["age"] == 2, mkb="J45",
                    obj={"sections": [dict(title="3. Лечение", content=f"<p>{QUOTE}</p>")]})

    monkeypatch.setattr(official, "_get", public_json)
    monkeypatch.setattr(runtime, "_registry", lambda *args: registry)
    monkeypatch.setattr(runtime, "source_root", lambda: None)
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path)
    monkeypatch.delenv("RAG_NETWORK_TERMS", raising=False)
    monkeypatch.setattr(runtime, "ML2GigaChatProvider", lambda **_: client)
    monkeypatch.setattr(runtime, "corpus_embedder", lambda *args, **kwargs: vector)
    request = model_request()
    request.diagnoses[0].icd10 = "J45.9"
    request.diagnoses[0].conditions = LocalConditions.model_validate(conditions)

    result = analyze_request(request)

    assert calls[0] == ("GetJsonClinrecs", {})
    pair = result.pairs[0]
    if expected_edition is None:
        assert len(calls) == 1
        assert pair.reasons == ["NEEDS_CONTEXT"]
        assert not (classification_payloads or generation_payloads or vector.queries)
        return
    assert calls[1:] == [("GetClinrec", {"id": expected_edition})]
    assert pair.generation_mode == "MODEL"
    assert pair.citations[0].url.endswith("/" + expected_edition)
    assert "context.age_group" not in pair.explanation.missing_context
    assert result.request.diagnoses[0].conditions == request.diagnoses[0].conditions
    assert len(classification_payloads) == len(generation_payloads) == 1
    assert len(vector.document_batches) == len(vector.queries) == 1
    external_payloads = json.dumps(
        [classification_payloads, generation_payloads, vector.document_batches, vector.queries],
        ensure_ascii=False,
    )
    for forbidden in ('"age"', '"age_group"', '"age_years"', '"conditions"', '"clinical_context"',
                      'adult', 'child', 'Взрослые', 'Дети', '17.99', '54.25'):
        assert forbidden not in external_payloads


def test_diagnosis_names_checked_for_each_code_and_edition(monkeypatch, tmp_path):
    from llm_rag import runtime
    from llm_rag.ml2 import official

    registry = resources(FakeClient()).registry
    catalog = [
        dict(id=edition, age=3, status=0, apply_status="Применяется", name=name,
             Mkb=codes, publish_date="2026-01-01")
        for edition, name, codes in [
            ("1_1", "Диагноз первый", ["A10", "A11"]),
            ("2_1", "Диагноз второй", ["B20", "A10"]),
        ]
    ]

    def public_json(operation, *, deadline, **params):
        if operation == "GetJsonClinrecs":
            return catalog
        row = next(row for row in catalog if row["id"] == params["id"])
        return dict(row, adult=True, child=True, mkb=",".join(row["Mkb"]),
                    obj={"sections": [dict(title="3. Лечение", content=f"<p>Тестовое вещество. {QUOTE}</p>")]})

    terms = tmp_path / "terms.json"
    terms.write_text(json.dumps(dict(diagnoses=["Диагноз второй"], inns=[], diagnosis_aliases=[
        dict(icd10="A10", edition="1_1", name="Первый синоним"),
    ])), encoding="utf-8")
    monkeypatch.setenv("RAG_NETWORK_TERMS", str(terms))
    monkeypatch.setattr(official, "_get", public_json)
    monkeypatch.setattr(runtime, "_registry", lambda *args: registry)
    monkeypatch.setattr(runtime, "source_root", lambda: None)
    monkeypatch.setattr(runtime, "default_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "corpus_embedder", lambda *args, **kwargs: FixedEmbedder())
    def provider(*, network_policy, **kwargs):
        client = OfficialClient()
        client.network_policy = network_policy
        return client

    monkeypatch.setattr(runtime, "ML2GigaChatProvider", provider)
    evaluations = []
    evaluate_pair = ML2Pipeline.evaluate_pair

    def record(pipeline, **kwargs):
        evaluations.append((kwargs["diagnosis"], kwargs["context"]["icd10"]))
        return evaluate_pair(pipeline, **kwargs)

    monkeypatch.setattr(ML2Pipeline, "evaluate_pair", record)
    rows = [
        ("Диагноз второй", "B20", "2_1"),
        ("Диагноз второй", "A10", "1_1"),
        ("ПЕРВЫЙ  синоним", "A10", "1_1"),
        ("Первый синоним", "A11", "1_1"),
        ("Первый синоним", "A10", "2_1"),
        ("Диагноз второй", "B20", "1_1"),
    ]
    value = multi_request(len(rows))
    for diagnosis, (name, code, edition) in zip(value.diagnoses, rows):
        diagnosis.name, diagnosis.icd10, diagnosis.recommendation_edition = name, code, edition
    # Неизвестное торговое название тоже не должно скрывать конфликт диагноза.
    value.purchases.append(value.purchases[0].model_copy(update={"item_id": "P2", "name": "Нет в реестре"}))
    value.links.append(value.links[1].model_copy(update={"item_id": "P2"}))
    result = analyze_request(value)
    assert evaluations == [(rows[i][0], rows[i][1]) for i in (0, 2)]
    assert len(result.pairs) == len(rows) + 1
    for i in (0, 2):
        assert result.pairs[i].decision.proposed_category == "Б"
        assert result.pairs[i].citations[0].url.endswith("/" + rows[i][2])
    assert result.pairs[5].reasons == ["NEEDS_CONTEXT"]
    for i in (1, 3, 4, 6):
        pair = result.pairs[i]
        assert pair.reasons == ["DIAGNOSIS_MISMATCH"]
        assert pair.decision.classification_basis == "NONE"
        assert not pair.citations
        assert "МКБ" in str(result.human_report["items"][i])
    assert {(d.diagnosis, d.required_context["icd10"]) for d in result.evidence_snapshot.documents} == {
        (rows[i][0], rows[i][1]) for i in (0, 2)
    }


def test_zero_pair_budget_skips_registry(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("Загрузка реестра при нулевом лимите пар")

    monkeypatch.setattr("llm_rag.runtime._registry", unexpected)
    result = analyze_request(model_request(), options=IntegrationOptions(max_pairs=0))
    assert not result.pairs
    assert [p.reason for p in result.unprocessed_pairs] == ["BUDGET_EXHAUSTED"]
    assert result.usage.calls == 0

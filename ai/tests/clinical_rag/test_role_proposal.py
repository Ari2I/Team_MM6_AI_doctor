from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import pytest

from llm_rag.clinical_rag.application import Edition
from llm_rag.clinical_rag import bridge
from llm_rag.integration import _run, IntegrationResources
from llm_rag.integration_contracts import IntegrationRequest
from llm_rag.ml2.registry import RegistrySnapshot
from llm_rag.network_policy import NetworkPolicy
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.retriever import Retrieval
from llm_rag.clinical_rag.role_proposal import RoleRoute, has_subject
from llm_rag.ml2.classifier import ClassificationResult, ClassificationStatus


EDITION = Edition("42_1", "Фиктоз у детей", ("Z00",), "Дети", True, "hash", Path("test"))


def test_only_diagnosis_subject_is_matched():
    def matches(name):
        return has_subject(SimpleNamespace(name=name, icd10="Z00"), EDITION, ())

    assert matches("Фиктоз. В анамнезе реакция на пищевые продукты.")
    assert not matches("Подозрение на фиктоз")
    assert not matches("Фиктоз, диагноз исключен")
    assert not matches("Другое заболевание. Фиктоз в анамнезе")


@pytest.mark.parametrize(
    ("text", "category", "expected"),
    [
        ("Рекомендуется тестол для лечения. Другол противопоказан.", "А", "А"),
        ("Не рекомендуется тестол.", "А", None),
        ("Тестол входит в комплект поставки.", "Б", None),
        ("Для облегчения боли рекомендуется тестол.", "Б", "Б"),
        ("Эффективность препарата тестол не доказана.", "В", "В"),
        ("Тестол упоминается в таблице.", "В", None),
    ],
)
def test_role_with_exact_quotes(text, category, expected):
    block = Block(EDITION.key, 3, "Лечение", "Абзац 1", text)
    hit = Retrieval(EDITION.key, "hash", "Тестол", "CANDIDATES", direct_count=1)
    route = RoleRoute.create(hit, EDITION, [block], 0)
    base = ClassificationResult(
        "private",
        "purchase",
        "Фиктоз. Сведения заявки",
        "Тестол",
        None,
        None,
        ClassificationStatus.NO_EVIDENCE,
    )

    def complete(prompt, payload):
        assert base.diagnosis not in payload and "private" not in payload
        return dict(category=category, refs=["b3"], conditions=[], reason="Мнение модели.")

    result = route.evaluate(base, complete)
    assert result.proposed_category == expected
    assert result.citations[0].quote == text
    assert result.missing_context == ("clinical_applicability",)
    if "Другол" in text:
        assert "Другол" in result.conditions[0]


def test_managed_proposal_is_visible_but_applicability_remains_unknown(monkeypatch, tmp_path):
    registry = RegistrySnapshot(
        version="r",
        as_of="2026-01-01",
        registrations=[
            dict(
                registration="123",
                trade_name="Марка",
                mnn="Тестол",
                source=dict(
                    title="Реестр",
                    url="https://grls.rosminzdrav.ru/",
                    version="r",
                    location="1",
                    retrieved_at="2026-01-01",
                    quote="Марка Тестол",
                ),
            )
        ],
    )
    request = IntegrationRequest(
        schema_version="integration-request.1",
        request_id="sample",
        diagnoses=[
            dict(diagnosis_id="d", name="Фиктоз. Данные заявки.", icd10="Z00", conditions=dict(age_years="8"))
        ],
        purchases=[dict(name="Марка", item_id="i")],
        links=[dict(item_id="i", diagnosis_id="d")],
    )
    source = Block(EDITION.key, 3, "Лечение", "Абзац 1", "Рекомендуется тестол для контроля симптомов.")
    (tmp_path / "links.json").write_text('{"42_1":{}}', encoding="utf-8")
    (tmp_path / "dense.sqlite").touch()
    monkeypatch.setattr(bridge, "catalog", lambda *_: {EDITION.key: EDITION})
    monkeypatch.setattr(
        bridge, "ClinicalIndex", lambda *a, **kw: nullcontext(SimpleNamespace(blocks=lambda key: [source]))
    )
    monkeypatch.setattr(
        bridge,
        "Dense",
        lambda *a, **kw: SimpleNamespace(
            version="v", close=lambda: None, model_id="m", revision="r", dimension=2
        ),
    )
    hit = Retrieval(
        EDITION.key, bridge.PARSER_VERSION + ":eligible:hash", "Тестол", "CANDIDATES", direct_count=1
    )
    monkeypatch.setattr(bridge, "retrieve", lambda *a, **kw: hit)
    state = dict(registry="r", generation="g", model="v", retrieved_at="2026-01-01T00:00:00Z")
    ev, issues, titles, prepared, meta, actions = bridge.prepare_snapshot(
        request,
        registry,
        float("inf"),
        request.links,
        (),
        tmp_path,
        {},
        (tmp_path, state),
        role_proposals=True,
    )

    def complete(data, *args):
        assert data["diagnosis"] == EDITION.title and "Данные заявки" not in str(data)
        return dict(
            category="А", refs=["b3"], conditions=["После обследования"], reason="Контроль симптомов."
        )

    provider = SimpleNamespace(
        scope="GIGACHAT_API_B2B",
        verify_ssl_certs=True,
        network_policy=NetworkPolicy(tuple(titles), ("Тестол",)),
        complete_json=complete,
        last_total_tokens=50,
        request_limits=lambda **kw: nullcontext(),
    )
    result = _run(
        request,
        resources=IntegrationResources(
            registry=registry,
            evidence=ev,
            source_issues=issues,
            prepared_pairs=prepared,
            source_actions=actions,
            provider_factory=lambda: nullcontext(provider),
            pro_evidence=True,
            vector_metadata=meta,
        ),
    )
    (pair,) = result.pairs
    assert pair.decision.proposed_category == "А" and pair.decision.requires_review
    assert pair.evidence_status == "INSUFFICIENT_DATA" and pair.reasons == ["NEEDS_REVIEW"]
    assert pair.citations[0].quote == source.text and pair.conditions == ["После обследования"]
    assert "предварительное" in result.human_report["items"][0]["category"]
    assert result.usage.calls == 1 and result.usage.tokens == 50

"""Synthetic contrast pairs for the full Pro validation path. No network or clinical labels."""

import json

import pytest

from llm_rag.clinical_rag.age_conditions import assess_age
from llm_rag.clinical_rag.clinical_conditions import assess_conditions
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.pro import evaluate
from llm_rag.clinical_rag.retriever import Hit, Retrieval
from llm_rag.integration_contracts import ProEvidenceGround


def classify(text, *, heading="", facts=None, purpose="", diagnostics=True):
    def block(i, quote):
        return Block("77_2", i, "3. Лечение", f"3. Лечение, абз. {i}", quote)

    related = (block(1, heading),) if heading else ()
    hit = Hit(block(2, text), "direct", False, related)
    result = Retrieval("77_2", "fingerprint", "Примерол", "CANDIDATES", 1, hits=(hit,))

    def reply(_system, payload):
        ref = next(
            s["id"]
            for f in json.loads(payload)["fragments"]
            for s in f["sentences"]
            if s["text"] == text
        )
        return {"claims": [dict(
            ref=ref, role="CORE_TREATMENT", action="recommend", category="А",
            explanation="Модель предлагает А.", purpose=purpose, conditions=[], target_ref=None,
        )]}

    return evaluate(result, "Учебная КР", reply, context=facts, diagnostics=diagnostics)


@pytest.mark.parametrize("text, reason", [
    ("Примерол.", "NO_ACTION"),
    ("Рекомендуется назначить другое средство.", "NO_INN_LINK"),
    ("Примерол изучался в исследовании.", "NON_THERAPEUTIC_CONTEXT"),
    ("Примерол используется в отделении.", "UNVERIFIED_ROLE"),
    ("Рекомендуется применение препаратов: альтернативин, кроме Примерола.", "UNVERIFIED_STRUCTURE"),
    ("Не рекомендуются препараты: Примерол.", "UNVERIFIED_STRUCTURE"),
    ("Препараты выбора: альтернативин в комбинации с Примеролом.", "UNVERIFIED_STRUCTURE"),
])
def test_bad_role_never_implies_applicability(text, reason):
    answer = classify(text)
    ground = answer.grounds[0]
    assert not ground["grounded"] and answer.proposed_category is None
    assert ground["grounding_reason"] == reason
    assert ground["applicability"] == "UNKNOWN"


@pytest.mark.parametrize("text", [
    "Препаратами выбора являются Альтерин и Примерол.",
    "Рекомендуются следующие препараты: Альтерин, Примерол.",
    "Примерол является препаратом первого выбора.",
    "Рекомендовано назначение препаратов — Альтерин или Примерол.",
    "Рекомендуется применение препаратов: Примерол** в дозе 7 мг [5].",
])
def test_choice_is_evidence_but_cannot_override_a_parent_condition(text):
    heading = "2.3.4 Лечение пациентов старше 25 лет"
    for facts, status, letter in (({}, "UNKNOWN", None), ({"age": "25"}, "NOT_MET", None),
                                  ({"age": "30"}, "MET", "А")):
        answer = classify(text, heading=heading, facts=facts)
        ground = answer.grounds[0]
        assert ground["grounded"] and ground["grounding_reason"] == "RECOMMENDATION_STRUCTURE"
        assert ground["applicability"] == status and answer.proposed_category == letter
        assert answer.citations[0].quote == text
        assert heading in ground["conditions"][0]["text"]


def test_role_and_conditions_are_checked_independently_and_schema_is_preserved():
    text = "Рекомендуется использовать Примерол."
    heading = "4.6 Лечение беременных"
    bad = classify(text, heading=heading, purpose="вымышленная цель", facts={"pregnant": "false"})
    assert bad.grounds[0]["grounding_reason"] == "INVALID_PURPOSE"
    assert bad.grounds[0]["applicability"] == "NOT_MET"
    assert not bad.proposed_category
    valid = classify(text, heading=heading)
    assert valid.grounds[0]["grounding_reason"] == "DIRECT"
    assert valid.grounds[0]["applicability"] == "UNKNOWN"
    assert valid.status == "NEEDS_CONTEXT" and not valid.proposed_category
    integrated = classify(text, heading=heading, diagnostics=False)
    assert integrated.status == valid.status
    assert "grounding_reason" not in integrated.grounds[0]
    ProEvidenceGround.model_validate(integrated.grounds[0])


def test_choice_preserves_scope_even_with_regimen_and_reference_marks():
    text = "Препаратом выбора является Примерол**, который назначается при II стадии, курсом 8 дней [4]."
    answer = classify(text)
    assert answer.grounds[0]["grounded"] and answer.status == "NEEDS_CONTEXT"
    assert not answer.proposed_category


@pytest.mark.parametrize("heading, age, status", [
    ("Взрослым и детям от 7 лет", "6", "contradicted"),
    ("Взрослым и детям от 7 лет", "7", "confirmed"),
    ("Лечение взрослых и детей с года", "35", "confirmed"),
    ("Лечение взрослых и детей с года", "0.5", "contradicted"),
    ("Взрослым и детям от 9 месяцев", "0.75", "confirmed"),
    ("Взрослым и детям от 7 лет до 12 лет", "30", "unknown"),
    ("Только взрослым и детям с 7 лет, кроме подростков", "15", "unknown"),
])
def test_coordinated_age_groups(heading, age, status):
    assert assess_age(heading, {"age": age}) == status
    assert assess_age(heading, {}) == "unknown"


@pytest.mark.parametrize("text", ["Стадии I и II", "II–III стадии", "III или IV стадия"])
def test_uncertain_stage_ranges(text):
    assert ("stage", "unknown") in assess_conditions(text, {"stage": "II"})

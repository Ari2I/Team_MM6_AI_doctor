from dataclasses import replace

import pytest

from llm_rag.ml2.classifier import ClassificationRequest, EvidenceFragment, InvalidModelResponse
from llm_rag.ml2.pro_evidence import merge_claims, parse_claims, sentence_index


def request(*texts, context=None):
    return ClassificationRequest("R", "P", "Диагноз", "амлодипин", tuple(
        EvidenceFragment(str(i), "kr", "КР", "1_2", "https://example.test/1_2", str(i), text)
        for i, text in enumerate(texts)
    ), context or {})


def claim(req, index=0, **updates):
    ref = list(sentence_index(req))[index]
    return dict(ref=ref, role="CORE_TREATMENT", category="А", action="recommend",
                purpose="", conditions=[], target_ref=None, explanation="Рекомендация.") | updates


def test_reference_must_exist_and_quote_comes_from_edition():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.")
    with pytest.raises(InvalidModelResponse):
        parse_claims(req, {"claims": [claim(req, ref="invented")]})
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req)]}), ())
    assert result.proposed_category == "А"
    assert result.citations[0].quote == req.fragments[0].text
    assert result.citations[0].version == "1_2"


def test_neighboring_drug_does_not_inherit_the_recommendation():
    req = request("Рекомендуется назначать эналаприл. Амлодипин изучался в исследовании.")
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req, 1)]}), ())
    assert result.proposed_category is None


def test_group_requires_separate_membership_from_the_same_edition():
    req = request("Рекомендуется назначать БКК для лечения заболевания.", "БКК (амлодипин).")
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req)]}), ())
    assert result.proposed_category == "А"
    assert len(result.citations) == 2
    mismatch = replace(req, fragments=(req.fragments[0], replace(req.fragments[1], version="2_1")))
    result = merge_claims(mismatch, parse_claims(mismatch, {"claims": [claim(mismatch)]}), ())
    assert result.proposed_category is None


@pytest.mark.parametrize(("context", "status", "category"), [
    ({"age": "18", "source.age": "Диагнозы!D2"}, "MET", "А"),
    ({"age": "17"}, "NOT_MET", None),
    ({}, "UNKNOWN", None),
    ({"age": "17/18"}, "CONFLICT", None),
])
def test_condition_is_checked_before_using_the_letter(context, status, category):
    text = "Рекомендуется назначать амлодипин пациентам от 18 лет."
    req = request(text, context=context)
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req)]}), ())
    assert result.proposed_category == category
    condition = result.grounds[0]["conditions"][0]
    assert condition["status"] == status
    assert condition["source_cell"] == context.get("source.age")


def test_two_applicable_roles_keep_both_citations():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.",
                  "Рекомендуется назначать амлодипин для облегчения боли.")
    a = parse_claims(req, {"claims": [claim(req)]})
    b = parse_claims(req, {"claims": [claim(req, 1, role="SUPPORTIVE_TREATMENT", category="Б")]})
    result = merge_claims(req, a + b, ())
    assert result.proposed_category is None
    assert result.status == "CONFLICT"
    assert len(result.citations) == 2


@pytest.mark.parametrize(("severity", "expected"), [("тяжелая", "А"), ("лёгкая", None), ("", None)])
def test_severity_from_a_local_field(severity, expected):
    req = request("Рекомендуется назначать амлодипин при тяжёлом течении.",
                  context={"severity": severity, "source.severity": "Диагнозы!F3"})
    assert merge_claims(req, parse_claims(req, {"claims": [claim(req)]}), ()).proposed_category == expected


def test_paraphrased_purpose_resolves_two_roles():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.",
                  "Рекомендуется назначать амлодипин для облегчения боли.",
                  context={"purpose": "купирование боли", "source.purpose": "Диагнозы!G3"})
    result = merge_claims(req, parse_claims(req, {"claims": [
        claim(req, purpose="лечения заболевания"),
        claim(req, 1, purpose="облегчения боли", role="SUPPORTIVE_TREATMENT", category="Б"),
    ]}), ())
    assert result.proposed_category == "Б"


def test_scoped_exception_only_blocks_the_referenced_rule():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.",
                  "Рекомендуется назначать амлодипин для облегчения боли.",
                  "Не рекомендуется назначать амлодипин для лечения заболевания пациентам младше 18 лет (исключение).",
                  context={"age": "17"})
    result = merge_claims(req, parse_claims(req, {"claims": [
        claim(req, purpose="лечения заболевания"),
        claim(req, 1, purpose="облегчения боли", role="SUPPORTIVE_TREATMENT", category="Б"),
        claim(req, 2, purpose="лечения заболевания", role="EXPLICITLY_NOT_RECOMMENDED", category=None,
              action="restrict", target_ref=list(sentence_index(req))[0]),
    ]}), ())
    assert result.proposed_category == "Б"


def test_role_and_preliminary_letter_must_match():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.")
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req, category="Б")]}), ())
    assert result.proposed_category is None
    assert result.grounds[0]["model_category"] == "Б"


def test_omitted_restriction_still_requires_review():
    req = request("Рекомендуется назначать амлодипин для лечения заболевания.",
                  "Не рекомендуется назначать амлодипин пациентам младше 18 лет.")
    result = merge_claims(req, parse_claims(req, {"claims": [claim(req)]}), ())
    assert result.proposed_category is None
    assert result.status == "NEEDS_CONTEXT"
    assert len(result.citations) == 2


def test_packet_failure_after_deadline_preserves_budget_status():
    from llm_rag.integration_budget import BudgetExhausted
    from llm_rag.ml2.evidence_evaluation import evaluate_packets
    from llm_rag.ml2.classifier import ClassificationResult, ClassificationStatus
    from llm_rag.ml2.pipeline import ItemEvaluation
    from llm_rag.contracts import DosageCheck
    from llm_rag.providers.base import ProviderError

    req = request("Рекомендуется назначать амлодипин для лечения заболевания.")
    base = ItemEvaluation(
        ClassificationResult(req.request_id, req.item_id, req.diagnosis, req.inn,
                             None, None, ClassificationStatus.NO_EVIDENCE),
        DosageCheck(status="NOT_CHECKED", reason="Дозировка не оценивалась.", missing_data=[]),
    )
    timed_out = False

    def complete(*_):
        nonlocal timed_out
        timed_out = True
        raise ProviderError("GIGACHAT_TIMEOUT")

    def checkpoint():
        if timed_out:
            raise BudgetExhausted

    with pytest.raises(BudgetExhausted):
        evaluate_packets(fragments=req.fragments, inn=req.inn, diagnosis=req.diagnosis, context={},
                         limits={"pro": True, "checkpoint": checkpoint, "max_context_bytes": 100000},
                         evaluate=lambda *_: base, complete=complete)

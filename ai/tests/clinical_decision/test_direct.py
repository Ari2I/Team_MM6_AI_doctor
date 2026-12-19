"""Run a synthetic Pro callback against real packet addresses and local facts."""

import json
from pathlib import Path

import pytest

from llm_rag.clinical_rag.application import Edition
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.indexer import PARSER_VERSION
from llm_rag.clinical_rag.parser import parse_edition
from llm_rag.clinical_rag.pro import evaluate
from llm_rag.clinical_rag.retriever import retrieve
from llm_rag.clinical_rag.structured_title import resolve_scope
from llm_rag.integration_contracts import IntegrationDiagnosis

TITLE = "Моделит"
DRUG = "Эталонин"
EDITION = Edition("42_1", TITLE, ("X10",), "Взрослые, дети", True, "hash", Path("test"))
DIRECT = "Пациентам с хроническим осложнённым моделитом рекомендуется применение эталонина."
NAME = "Осложнённый хронический моделит"


def process(name=NAME, sentence=DIRECT, *, other="", purpose=None, select_other=False, role="CORE_TREATMENT"):
    d = IntegrationDiagnosis(diagnosis_id="d", name=name, icd10="X10")
    scope = resolve_scope(d, EDITION)
    assert scope and scope.direct_only and not scope.manual
    content = f"<p>{sentence}</p>" + (f"<p>{other}</p>" if other else "")
    source = {"id": EDITION.key, "obj": {"sections": [{"title": "3. Лечение", "content": content}]}}
    with ClinicalIndex(":memory:") as index:
        index.replace(EDITION.key, PARSER_VERSION + ":eligible:test", parse_edition(source))
        retrieval = retrieve(index, EDITION.key, DRUG, extra=0)
    result, packets = scope.prepare(retrieval, {"diagnosis": name})
    assert packets
    seen = []

    def complete(system, payload):
        data = json.loads(payload)
        seen.append(data)
        claims = []
        for f in data["fragments"]:
            for s in f["sentences"]:
                if s["text"] == sentence:
                    claims.append(
                        dict(
                            ref=s["id"],
                            target_ref=None,
                            conditions=[],
                            action="recommend",
                            role=role,
                            category="А" if role == "CORE_TREATMENT" else "Б",
                            purpose="",
                            explanation="Выбрано моделью.",
                        )
                    )
                elif select_other and s["text"] == other:
                    claims.append(
                        dict(
                            ref=s["id"],
                            target_ref=None,
                            conditions=[],
                            action="restrict",
                            role="EXPLICITLY_NOT_RECOMMENDED",
                            category=None,
                            purpose="",
                            explanation="Ограничение.",
                        )
                    )
        return {"claims": claims}

    value = evaluate(
        result,
        TITLE,
        complete,
        prepared=packets,
        local_diagnosis=name,
        context={"purpose": purpose} if purpose else {},
    )
    assert seen and all(p["diagnosis"] == TITLE and set(p) == {"diagnosis", "inn", "fragments"} for p in seen)
    return value, seen


def test_facts_change_only_local_decision():
    original, payloads = process()
    assert original.proposed_category == "А"
    assert [c.quote for c in original.citations] == [DIRECT]
    assert original.grounds[0]["applicability"] == "MET"
    for name, state in [
        ("Хронический моделит", "UNKNOWN"),
        ("Неосложнённый хронический моделит", "NOT_MET"),
        ("Острый осложнённый моделит", "NOT_MET"),
    ]:
        result, calls = process(name)
        assert not result.proposed_category
        assert result.grounds[0]["applicability"] == state
        assert calls == payloads


@pytest.mark.parametrize(
    "other,reported",
    [
        ("Эталонин противопоказан при данном состоянии.", False),
        ("Применять эталонин нельзя.", False),
        ("Не рекомендуется назначение эталонина при обострении.", True),
        ("При осложнениях необходима дополнительная проверка перед назначением эталонина.", True),
    ],
)
def test_unresolved_restriction_veto(other, reported):
    result, _ = process(other=other, select_other=reported)
    assert result.proposed_category is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Пациентам с моделитом рекомендуется исследование крови перед назначением эталонина.",
        "Пациентам с хроническим моделитом рекомендуется назначение эталонина в сочетании с фиктозолом.",
        "Пациентам с другим заболеванием рекомендуется назначение эталонина.",
        "Пациентам с моделитом рекомендуется применение эталонина только после обследования.",
    ],
)
def test_unsupported_object_or_condition_never_uses_legacy_fallback(sentence):
    result, _ = process(sentence=sentence)
    assert result.proposed_category is None


def test_purpose_mismatch_or_role_disagreement():
    assert not process(purpose="symptom_relief")[0].proposed_category
    assert not process(role="SUPPORTIVE_TREATMENT")[0].proposed_category

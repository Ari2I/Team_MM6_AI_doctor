"""Metamorphic examples over reviewed facts. No disease or registry lookup tables."""

from hashlib import sha256

import pytest
from pydantic import ValidationError

from llm_rag.clinical_decision import Catalog, decide
from llm_rag.clinical_decision.engine import Status
from llm_rag.clinical_decision.models import ReviewSet
from llm_rag.evidence_snapshot import EvidenceDocument, EvidenceSnapshot


def rule(
    key="main",
    *,
    action="recommend",
    intent="disease_treatment",
    target="drug",
    terms=(),
    goal="для лечения",
    text=None,
    predicate="назначают",
):
    return dict(
        id=key,
        action=action,
        intent=intent,
        target=target,
        passages=[dict(fragment_id=key, quote=text or f"Синтетин {predicate} {goal}.")],
        drug=dict(text="Синтетин", evidence=0),
        predicate=dict(text=predicate, evidence=0),
        goal=dict(text=goal, evidence=0) if goal else None,
        conditions=terms,
    )


def group(*rules, complete=True):
    return ReviewSet(
        source_id="source",
        version="12_1",
        inn="Синтетин",
        diagnosis="Модель",
        icd10="X10",
        complete=complete,
        statements=rules,
    )


def term(field, value, op="eq"):
    return dict(field=field, op=op, value=value, evidence=0)


def test_roles_are_independent_of_order_and_noise():
    core = rule()
    test = rule(
        "test",
        target="investigation",
        action="investigate",
        intent="unspecified",
        goal="",
        text="Перед приёмом средства Синтетин назначают анализ.",
    )
    note = rule(
        "note", target="other", action="mention", predicate="упоминают", goal="", intent="unspecified"
    )
    assert decide(group(test, note), {}).category is None
    for entries in [(core,), (test, core, note), (note, core, test)]:
        result = decide(group(*entries), {})
        assert result.category == "А"
        assert [x.statement.id for x in result.findings] == ["main"]
    assert decide(group(core, complete=False), {}).category is None


def test_restrictions_and_alternatives_do_not_leak_across_intents():
    core = rule()
    limit = rule(
        "limit",
        action="restrict",
        predicate="не назначают",
        terms=[[term("pregnant", "true")]],
        text="Беременным Синтетин не назначают для лечения.",
    )
    item = group(core, limit)
    assert decide(item, {"pregnant": "true"}).category is None
    assert decide(item, {"pregnant": "false"}).category == "А"
    assert decide(item, {}).missing == ("pregnant",)
    relief = rule("aux", intent="symptom_relief", goal="для облегчения симптомов")
    assert decide(group(relief, limit), {}).category == "Б"
    assert decide(group(core, relief), {}).status == Status.CONFLICT
    global_limit = rule("all", action="restrict", intent="unspecified", goal="", predicate="не назначают")
    assert decide(group(relief, global_limit), {}).category is None


def test_unresolved_competing_role_blocks_but_independent_same_role_survives():
    other = rule(
        "aux",
        intent="symptom_relief",
        goal="для облегчения боли",
        text="При II стадии Синтетин назначают для облегчения боли.",
        terms=[[term("stage", "II")]],
    )
    item = group(rule(), other)
    assert decide(item, {}).missing == ("stage",)
    assert decide(item, {"stage": "I"}).category == "А"
    assert decide(item, {"stage": "II"}).status == Status.CONFLICT
    additional = rule(
        "also", terms=[[term("stage", "II")]], text="При II стадии Синтетин назначают для лечения."
    )
    assert decide(group(rule(), additional), {}).category == "А"


def test_arbitrary_text_difference_cannot_cancel_a_restriction_or_prove_negation():
    facts = {"allergy": "аллергия на синтетин"}
    condition = term("allergy", "синтетин")
    limit = rule("limit", action="restrict", predicate="не назначают", terms=[[condition]])
    assert decide(group(rule(), limit), facts).status == Status.NEEDS_CONTEXT
    positive = rule(terms=[[dict(condition, op="ne")]])
    assert decide(group(positive), facts).status == Status.NEEDS_CONTEXT


def test_purpose_mismatch_cannot_hide_behind_an_alternative():
    main = rule(terms=[[term("purpose", "disease_treatment")], [term("age", "18", "ge")]])
    assert decide(group(main), {"age": "25", "purpose": "symptom_relief"}).category is None
    supportive = rule("second", intent="symptom_relief", goal="для облегчения боли")
    for item in (group(main, supportive), group(supportive, main)):
        assert decide(item, {"age": "25", "purpose": "symptom_relief"}).category == "Б"
        assert decide(item, {"age": "25", "purpose": "disease_treatment"}).category == "А"
        assert decide(item, {"age": "25", "purpose": "уточнить"}).category is None


def test_optional_requires_explicit_reviewed_action_and_no_active_restriction():
    opt = rule("opt", action="optional", predicate="необязателен")
    assert decide(group(opt), {}).category == "В"
    assert decide(group(opt, rule("ban", action="restrict", predicate="не назначают")), {}).category is None
    assert decide(group(rule("ban", action="restrict", predicate="не назначают")), {}).category is None
    assert decide(group(), {}).category is None


@pytest.mark.parametrize(
    "change",
    [
        {"category": "Б"},
        {"role": "CORE_TREATMENT"},
        {"goal": None},
        {"intent": "unspecified"},
        {"drug": {"text": "Синтетин", "evidence": 1}},
        {"predicate": {"text": "не рекомендуют", "evidence": 0}},
        {"conditions": [[]]},
        {"conditions": [[dict(term("age", "12"), evidence=2)]]},
    ],
)
def test_unbacked_or_prelabelled_assertions_are_not_an_input_format(change):
    with pytest.raises(ValidationError):
        group(rule() | change)


def test_import_must_include_exact_context_and_cannot_trim_a_negative():
    data = rule()
    doc = EvidenceDocument(
        source_id="source",
        version="12_1",
        fragment_id="main",
        text=data["passages"][0]["quote"],
        title="Синтетика",
        location="абзац",
        url="https://example.org",
        diagnosis="Модель",
        inn="Синтетин",
        required_context={"icd10": "X10"},
        retrieved_at="2026-01-01T00:00:00+00:00",
    )

    def snapshot(d):
        return EvidenceSnapshot(snapshot_version="1", documents=[d])

    def catalog(s):
        return Catalog(
            snapshot_version="1",
            snapshot_sha256=sha256(s.model_dump_json().encode()).hexdigest(),
            sets=[group(data)],
        )

    trusted = catalog(snapshot(doc))
    trusted.verify(snapshot(doc))
    with pytest.raises(ValueError, match="SHA-256"):
        trusted.verify(snapshot(doc.model_copy(update={"location": "другое место"})))
    for change in (
        {"text": "Не следует полагать, что " + doc.text},
        {"inn": "Другин"},
        {"required_context": {"icd10": "X19"}},
        {"version": "12_2"},
    ):
        altered = snapshot(doc.model_copy(update=change))
        with pytest.raises(ValueError, match="Цитата"):
            catalog(altered).verify(altered)

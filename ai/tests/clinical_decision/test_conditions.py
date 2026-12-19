import pytest
from pydantic import ValidationError

from llm_rag.clinical_decision.conditions import Condition, assess
from llm_rag.integration_contracts import ConditionCheck


def condition(field, value, op="eq"):
    return Condition(field=field, op=op, value=value, evidence=0)


@pytest.mark.parametrize(
    ("field", "value", "op"),
    [
        ("age", "NaN", "eq"),
        ("age", "131", "eq"),
        ("age", "-0.1", "eq"),
        ("age", "12 лет", "eq"),
        ("pregnant", "неизвестно", "eq"),
        ("complications", "unknown", "ne"),
        ("stage", "2", "ge"),
        ("purpose", " ", "eq"),
    ],
)
def test_invalid_condition(field, value, op):
    with pytest.raises(ValidationError):
        condition(field, value, op)


@pytest.mark.parametrize(
    ("op", "status"),
    [
        ("eq", "MET"),
        ("ne", "NOT_MET"),
        ("ge", "MET"),
        ("gt", "NOT_MET"),
        ("le", "MET"),
        ("lt", "NOT_MET"),
    ],
)
def test_decimal_age_comparison_and_provenance(op, status):
    facts = {"age": "5.00", "source.age": "Диагнозы!D3"}
    result = assess(((condition("age", "5.0", op),),), facts)
    assert result.status == status
    check = ConditionCheck.model_validate(result.checks[0])
    assert (check.status, check.value, check.source_cell) == (status, "5.00", "Диагнозы!D3")


def test_boolean_negation_requires_known_fact():
    groups = ((condition("pregnant", "true", "ne"),),)
    assert assess(groups, {}).missing == ("pregnant",)
    assert assess(groups, {"pregnant": "unknown"}).status == "UNKNOWN"
    assert assess(groups, {"pregnant": "true"}).status == "NOT_MET"
    result = assess(groups, {"pregnant": "false"})
    assert result.status == "MET"
    assert ConditionCheck.model_validate(result.checks[0]).field == "other"


def test_minimum_clarification_path_ignores_rejected_alternative():
    groups = (
        (condition("age", "6", "ge"), condition("test", "negative")),
        (condition("purpose", "контроль"), condition("stage", "2")),
        (condition("allergy", "false"),),
    )
    result = assess(groups, {"age": "5"})
    assert result.status == "UNKNOWN"
    assert result.missing == ("allergy",)
    assert assess(groups, {"age": "5", "allergy": "false"}).status == "MET"


def test_age_and_group_conflict_only_when_relevant():
    facts = {"age": "5", "age_group": "Взрослые", "pregnant": "false"}
    group = (condition("age_group", "adult"),)
    result = assess((group,), facts)
    assert result.status == "CONFLICT"
    assert result.missing == ("age", "age_group")
    assert assess((group + (condition("pregnant", "true"),),), facts).status == "NOT_MET"
    assert assess((group, (condition("pregnant", "false"),)), facts).status == "MET"
    assert assess((), facts).status == "MET"


def test_age_group_uses_integration_spelling():
    assert assess(((condition("age_group", "child"),),), {"age_group": "Дети"}).status == "MET"

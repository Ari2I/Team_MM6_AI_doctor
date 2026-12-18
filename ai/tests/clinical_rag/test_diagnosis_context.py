from pathlib import Path

import pytest

from llm_rag.clinical_rag.application import Edition
from llm_rag.clinical_rag.diagnosis_context import DiagnosisContext, parse_diagnosis
from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias


def parse(text, *, title="Острый ларингит", code="J04.0", aliases=()):
    edition = Edition("42_3", title, ("J04",), "Взрослые, дети", True, "hash", Path("test"))
    diagnosis = IntegrationDiagnosis(diagnosis_id="d", name=text, icd10=code)
    return parse_diagnosis(diagnosis, edition, aliases)


@pytest.mark.parametrize(
    ("text", "qualifiers"),
    [
        ("J04.0: Острый ларингит", ()),
        (
            "Острый неосложнённый вирусный ларингит; длительность 3 дня",
            ("неосложнённый", "вирусный", "длительность 3 дня"),
        ),
        (
            "Острый бактериальный ларингит — 2 недели; противопоказания не выявлены",
            ("бактериальный", "2 недели", "противопоказания не выявлены"),
        ),
        ("Острый ларингит; бронхита нет", ("бронхита нет",)),
        ("Острый ларингит — тяжёлое течение", ("тяжёлое течение",)),
    ],
)
def test_extracts_context_without_losing_qualifiers(text, qualifiers):
    assert parse(text) == DiagnosisContext("Острый ларингит", qualifiers)


def test_negative_detail_with_an_independent_verified_base():
    assert parse(
        "Хронический гастрит; язвенной болезни нет",
        title="Хронический гастрит",
    ) == DiagnosisContext("Хронический гастрит", ("язвенной болезни нет",))


@pytest.mark.parametrize(
    "text",
    [
        "J04.1: Острый вирусный ларингит",
        "Не острый вирусный ларингит",
        "Острый вирусный ларингит?",
        "Острый вирусный ларингит; острого ларингита нет",
        "Острый вирусный ларингит; бронхит",
        "Острый вирусный ларингит; 3 дня и бронхит",
        "Острый вирусный ларингит; <сведения>",
        "Острый вирусный ларингит; абракадабры нет",
        "Острый загадочный ларингит",
        "Острый вирусный ларингит; J04.0",
    ],
)
def test_rejects_mismatches_and_unrecognized_clauses(text):
    assert parse(text) is None


def test_respects_code_bound_alias_and_rejects_its_negation():
    alias = DiagnosisAlias(edition="42_3", icd10="J04.0", name="Острое воспаление гортани")
    assert parse("Острое воспаление гортани; 3 дня", aliases=(alias,)) == DiagnosisContext(
        "Острый ларингит", ("3 дня",)
    )
    assert parse("Острый ларингит; воспаления гортани нет", aliases=(alias,)) is None
    assert parse("Острое воспаление гортани", code="J04.1", aliases=(alias,)) is None

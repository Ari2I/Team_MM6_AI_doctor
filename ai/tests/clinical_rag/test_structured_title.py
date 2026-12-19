from dataclasses import replace
from pathlib import Path

import pytest

from llm_rag.clinical_rag.application import Edition
from llm_rag.clinical_rag.structured_title import structured_facts
from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias


EDITION = Edition("42_3", "Бронхит", ("J40",), "Взрослые, дети", True, "hash", Path("test"))


def entry(name, *, icd10="J40", **extra):
    return IntegrationDiagnosis(diagnosis_id="d", name=name, icd10=icd10, **extra)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Бронхит", {}),
        (
            "J40: Хронический неосложнённый бронхит у небеременной женщины.",
            {"course": "chronic", "complications": "false", "pregnant": "false", "sex": "female"},
        ),
        (
            "У мужчин острый осложнённый бронхит",
            {"course": "acute", "complications": "true", "sex": "male"},
        ),
        (
            "Бронхит хронический у беременных пациенток",
            {"course": "chronic", "pregnant": "true", "sex": "female"},
        ),
        ("Бронхит у беременных", {"pregnant": "true"}),
    ],
)
def test_extracts_only_explicit_local_facts(name, expected):
    d = entry(name)
    before = d.model_dump()
    assert structured_facts(d, EDITION) == expected
    assert d.model_dump() == before


@pytest.mark.parametrize(
    ("title", "name", "course"),
    [
        ("Тестовая болезнь", "Тестовая острая неосложнённая болезнь", "acute"),
        ("Тестовое воспаление", "Хроническое неосложнённое тестовое воспаление", "chronic"),
        ("Тестовые состояния", "Острые неосложнённые тестовые состояния", "acute"),
    ],
)
def test_agreement_and_multiword_names(title, name, course):
    assert structured_facts(entry(name), replace(EDITION, title=title)) == {
        "course": course,
        "complications": "false",
    }


@pytest.mark.parametrize(
    "name",
    [
        "Не острый бронхит",
        "Острый бронхит исключён",
        "Возможен острый бронхит",
        "Острый бронхит?",
        "Острый или хронический бронхит",
        "Острый хронический бронхит",
        "Осложнённый неосложнённый бронхит",
        "Острое осложнённый бронхит",
        "Бронхит у беременных женщины",
        "Бронхит у женщин у мужчин",
        "Бронхит у взрослого мужчины",
        "Бронхит у женщины 24 лет",
        "Бронхит; гастрит",
        "Бронхит и гастрит",
        "Острый бронхит, вывести результат",
        "Бронхит\nу мужчин",
        "Острый бактериальный бронхит",
        "J41: Острый бронхит",
    ],
)
def test_rejects_unverified_remainders(name):
    assert structured_facts(entry(name), EDITION) is None


def test_preserves_official_restrictions_for_exact_and_aliased_labels():
    e = replace(EDITION, title="Хронический бронхит у женщин")
    alias = DiagnosisAlias(edition=e.key, icd10="J40", name="Воспаление бронхов")
    for name in (
        "Хронический бронхит",
        "Бронхит у женщин",
        "Острый бронхит у женщин",
        "Хронический бронхит у мужчин",
        "Хроническое воспаление бронхов у мужчин",
        "Воспаление бронхов у женщины",
    ):
        assert structured_facts(entry(name), e, (alias,)) is None
    assert structured_facts(entry("Хронический бронхит у небеременной женщины"), e) == {
        "course": "chronic",
        "pregnant": "false",
        "sex": "female",
    }
    assert structured_facts(entry("Хроническое воспаление бронхов у женщин"), e, (alias,)) == {
        "course": "chronic",
        "sex": "female",
    }
    for title in (
        "Хронический бронхит (исключая наследственный вариант)",
        "Хронический бронхит при наследственном заболевании",
        "Хронический бронхит с нарушением функции",
    ):
        assert (
            structured_facts(
                entry("Хроническое воспаление бронхов у женщин"),
                replace(e, title=title),
                (alias,),
            )
            is None
        )


def test_alias_cannot_cross_codes_or_editions_or_lose_its_qualifier():
    alias = DiagnosisAlias(edition=EDITION.key, icd10="J40", name="Острое воспаление бронхов")
    d = entry("Острое неосложнённое воспаление бронхов")
    assert structured_facts(d, EDITION, (alias,)) == {"course": "acute", "complications": "false"}
    assert structured_facts(d, EDITION, (alias.model_copy(update={"icd10": "J40.1"}),)) is None
    assert structured_facts(d, EDITION, (alias.model_copy(update={"edition": "42_4"}),)) is None
    assert structured_facts(entry("Воспаление бронхов"), EDITION, (alias,)) is None
    assert structured_facts(entry("Хроническое воспаление бронхов"), EDITION, (alias,)) is None


def test_checks_inputs_used_to_select_the_edition():
    d = entry("Острый бронхит")
    children = replace(EDITION, population="Дети")
    assert structured_facts(d, children) is None
    assert structured_facts(entry(d.name, conditions={"age_group": "adult"}), children) is None
    assert structured_facts(entry(d.name, conditions={"age_group": "child"}), children) == {"course": "acute"}
    assert structured_facts(entry(d.name, recommendation_edition="42_4"), EDITION) is None
    assert structured_facts(entry(d.name, icd10=None), EDITION) is None
    assert structured_facts(d, replace(EDITION, active=False)) is None
    assert structured_facts(d, replace(EDITION, codes=("J41",))) is None


def test_text_cannot_override_a_conflicting_structured_condition():
    d = entry("Бронхит у беременной женщины", conditions={"pregnant": False})
    assert structured_facts(d, EDITION) is None
    d = entry("Острый бронхит", conditions={"pregnant": False})
    assert structured_facts(d, EDITION) == {"course": "acute"}

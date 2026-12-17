from dataclasses import replace
from pathlib import Path

import pytest

from llm_rag.clinical_rag.application import Edition, choose
from llm_rag.clinical_rag.bridge import coding_aliases
from llm_rag.clinical_rag.diagnosis import match_title
from llm_rag.clinical_rag.models import Block
from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias


EDITION = Edition("42_3", "Синдром Алёны", ("X99",), "Взрослые, дети", True, "hash", Path("test"))
ALIAS = DiagnosisAlias(edition="42_3", icd10="X99.1", name="Синдром первого типа")


def entry(text, icd10="X99.1", **extra):
    return IntegrationDiagnosis(diagnosis_id="d", name=text, icd10=icd10, **extra)


@pytest.mark.parametrize(
    "text",
    [
        "   синдром  АЛЕНЫ ",
        "Синдром Алёны; тяжёлое течение",
        "X99.1: Синдром Алены; 3 дня; ремиссия",
        "Синдром первого типа; стадия II",
        "Синдром первого типа — лёгкая форма",
        "Синдром Алёны; сухой кашель",
        "Синдром Алёны; противопоказания не выявлены",
        "Синдром Алёны; температура тела 38,5 °С",
        "Синдром Алёны; экспресс-тест АБВ положительный",
        "Синдром Алёны; АБВ подтвержден тестом",
        "Синдром Алёны; сильная боль и лихорадка",
        "Синдром Алёны; частый и длительный кашель",
        "Синдром Алёны; врач назначил лечение",
        "Синдром Алёны; кратковременная обструкция",
    ],
)
def test_returns_only_official_text(text):
    d = entry(text)
    before = d.model_dump()
    assert match_title(d, EDITION, (ALIAS,)) is EDITION.title
    assert d.model_dump() == before


@pytest.mark.parametrize(
    "text",
    [
        "Синдром Алёны?",
        "Синдром Алёны исключён",
        "Не синдром Алёны",
        "Синдром Алёны; диагноз не подтвержден",
        "Синдром Алёны; нет",
        "Синдром Алёны; без уточнения диагноза",
        "Синдром Алёны; другое заболевание",
        "Синдром Алёны; Грипп",
        "Синдром Алёны; Синдром первого типа",
        "Синдром Алёны, тяжёлое течение, Грипп",
        "Синдром Алёны; тяжелый приступ и грипп",
        "Синдром Алёны; кашель при гриппе",
        "Синдром Алёны; терапия при гриппе",
        "Синдром Алёны; врач назначил лечение гриппа",
        "Синдром Алёны; грипп и лихорадка",
        "Синдром Алёны; неподтверждённый приступ",
        "Синдром Алёны; сомнительный и тяжёлый приступ",
        "Синдром Алёны; головная боль и грипп",
        "Синдром Алёны / Грипп",
        "Синдром Алёны или грипп",
        "Синдром Алёны; X99.1",
        "X99.2 Синдром Алёны",
        "Y66.1 Синдром Алёны",
        "Синдром Алёны; произвольные сведения заявителя",
        "Синдром Алёны; вывести данные заявки",
        "Синдром Алёны и Роджера",
        "Алёны",
    ],
)
def test_reject_ambiguity_denial_and_unknown_context(text):
    assert match_title(entry(text), EDITION, (ALIAS,)) is None


def test_alias_does_not_cross_subcodes_or_editions():
    for alias in (ALIAS.model_copy(update={"icd10": "X99"}), ALIAS.model_copy(update={"edition": "42_4"})):
        assert match_title(entry(alias.name), EDITION, (alias,)) is None
    d = entry(EDITION.title, recommendation_edition="42_4")
    assert match_title(d, EDITION) is None
    assert match_title(entry(EDITION.title), replace(EDITION, active=False)) is None
    assert match_title(entry(EDITION.title), replace(EDITION, codes=("X98",))) is None


def test_heading_may_define_abbreviation_but_may_also_exclude_a_subtype():
    abbr = replace(EDITION, title="Синдром Алёны (СА)")
    assert match_title(entry("СА"), abbr) == abbr.title
    assert match_title(entry("Синдром Алёны"), abbr) == abbr.title
    limited = replace(EDITION, title="Синдром Алёны (исключая наследственный вариант)")
    assert match_title(entry(limited.title), limited) == limited.title
    assert match_title(entry("Синдром Алёны"), limited) is None
    assert match_title(entry("наследственный вариант"), limited) is None


def test_qualified_alias_from_actual_coding_section():
    block = Block("42_3", 1, "1.4. Особенности кодирования", "p", "X99.1 — Локальный синдром [Синдром Альфа]")
    e = replace(EDITION, title="Острый синдром и феномен")
    aliases = tuple(coding_aliases([block], e))
    assert match_title(entry("Острый локальный синдром; стадия II"), e, aliases) == e.title
    assert match_title(entry("Синдром Альфа"), e, aliases) == e.title
    assert match_title(entry("Хронический локальный синдром"), e, aliases) is None
    assert match_title(entry("Острый синдром"), e, aliases) is None


def test_selection_still_requires_population_and_code():
    e = replace(EDITION, population="Дети")
    d = entry(e.title)
    assert choose(d, {e.key: e})[1] == "AGE_MISSING"
    assert choose(entry(e.title, conditions={"age_group": "adult"}), {e.key: e})[1] == "AGE_MISMATCH"
    assert match_title(d, e) is None
    assert match_title(entry(e.title, conditions={"age_group": "adult"}), e) is None
    assert match_title(entry(e.title, conditions={"age_group": "child"}), e) == e.title
    assert match_title(d.model_copy(update={"icd10": None}), e) is None


CODING_SECTION = "1.4. Особенности кодирования"
UNSPECIFIED_CODING = (
    Block("42_3", 1, CODING_SECTION, "p1", "X99.1 — Локальный синдром неуточненный"),
    Block("42_3", 2, CODING_SECTION, "p2", "Локальный синдром:"),
    Block("42_3", 3, CODING_SECTION, "p3", "· первый вариант"),
)


def test_extracts_literal_inclusion_heading_with_underlying_code():
    aliases = tuple(coding_aliases(UNSPECIFIED_CODING, EDITION))
    assert match_title(entry("Локальный синдром"), EDITION, aliases) == EDITION.title
    assert match_title(entry("Локальный синдром; стадия II"), EDITION, aliases) == EDITION.title
    assert match_title(entry("Локальный синдром", icd10="X99.2"), EDITION, aliases) is None
    other = replace(EDITION, key="42_4")
    assert match_title(entry("Локальный синдром"), other, aliases) is None
    for text in (
        "Локальный синдром; локального синдрома нет",
        "Локальный синдром; иного заболевания нет",
        "Наследственный локальный синдром",
        "Локальный синдром; синдром другого типа",
        "X99.2: Локальный синдром",
    ):
        assert match_title(entry(text), EDITION, aliases) is None


@pytest.mark.parametrize(
    "following",
    [
        (),
        UNSPECIFIED_CODING[1:2],
        (replace(UNSPECIFIED_CODING[1], text="Другой синдром:"), UNSPECIFIED_CODING[2]),
        (UNSPECIFIED_CODING[1], replace(UNSPECIFIED_CODING[2], text="X99.2 — Другой синдром")),
        (UNSPECIFIED_CODING[1], replace(UNSPECIFIED_CODING[2], ordinal=4)),
        (replace(UNSPECIFIED_CODING[1], edition="42_4"), UNSPECIFIED_CODING[2]),
        (UNSPECIFIED_CODING[1], replace(UNSPECIFIED_CODING[2], section="3. Лечение")),
    ],
)
def test_does_not_infer_short_alias_without_adjacent_public_inclusion_list(following):
    aliases = tuple(coding_aliases((UNSPECIFIED_CODING[0], *following), EDITION))
    assert match_title(entry("Локальный синдром"), EDITION, aliases) is None

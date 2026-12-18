from dataclasses import replace

import pytest

from llm_rag.clinical_rag.indexer import PARSER_VERSION
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.pro import adaptive_packets
from llm_rag.clinical_rag.retriever import retrieve
from llm_rag.clinical_rag.structure import structural_context
from llm_rag.ml2.evidence_selection import EvidenceContextLimit


def blocks(*texts):
    return [Block("5_1", i, "Раздел", f"абз. {i}", t) for i, t in enumerate(texts, 1)]


class Index:
    def __init__(self, paragraphs):
        self.paragraphs = paragraphs

    def fingerprint(self, edition):
        return f"{PARSER_VERSION}:eligible:hash"

    def blocks(self, edition):
        return self.paragraphs

    def search(self, edition, terms, limit):
        return []


@pytest.mark.parametrize("marker", ["-", "•", "1)", "2.", "а)"])
def test_list_keeps_parent_and_siblings_with_original_addresses(marker):
    items = blocks(
        "Вводное замечание.",
        "Не применять при следующих условиях:",
        f"{marker} первое условие;",
        f"{marker} второе условие;",
        f"{marker} назначен Фиктозол.",
        "Независимый абзац.",
    )
    result = retrieve(Index(items), "5_1", "Фиктозол")
    (packet,) = adaptive_packets(result, "Учебная КР")
    assert [(f.location, f.text) for f in packet] == [(b.locator, b.text) for b in items[1:-1]]


@pytest.mark.parametrize("target", [0, 2, 3])
def test_comment_and_continuation_retain_thesis_and_grade(target):
    texts = [
        "Не рекомендуется рутинное применение.",
        "Уровень убедительности рекомендаций А.",
        "Комментарии: уточнение.",
        "Для взрослых действует дополнительное условие.",
    ]
    texts[target] += " Фиктозол."
    result = retrieve(Index(blocks(*texts)), "5_1", "Фиктозол")
    (packet,) = adaptive_packets(result, "Учебная КР")
    assert {f.text for f in packet} >= set(texts[:3]) | {texts[target]}


def test_adjacent_theses_have_independent_comments():
    items = blocks(
        "Рекомендуется первая схема.",
        "УУР A",
        "Комментарий. Условие.",
        "Рекомендуется вторая схема.",
        "УДД 2",
        "Комментарии: исключение.",
    )
    links = structural_context(items)
    assert links[3] == (1, 2, 3)
    assert links[4] == (4, 5, 6)


@pytest.mark.parametrize(
    "change", [dict(ordinal=4), dict(table_id="t"), dict(section="2"), dict(edition="5_2")]
)
def test_structural_context_never_crosses_boundary(change):
    a, b = blocks("Только в следующих случаях:", "– Фиктозол.")
    assert not structural_context([a, replace(b, **change)])


def test_too_large_list_is_never_silently_truncated():
    items = blocks("Список:", *(f"- пункт {i}" for i in range(11)), "- Фиктозол.")
    with pytest.raises(EvidenceContextLimit):
        adaptive_packets(retrieve(Index(items), "5_1", "Фиктозол"), "КР")


def test_lite_group_hint_yields_space_unless_qualified_or_explicit():
    items = blocks("Фиктозол (ГРУППА).", "Обзор.", "Пояснение.", "ГРУППА.")
    result = retrieve(Index(items), "5_1", "Фиктозол", links=(("ГРУППА", 1),))
    group = next(h for h in result.hits if h.reason == "group")
    assert group.optional_supplement and not group.optional_semantic
    assert items[0] in group.related
    items[2] = replace(items[2], text="Только при условии:")
    items[3] = replace(items[3], text="- ГРУППА.")
    guarded = retrieve(Index(items), "5_1", "Фиктозол", links=(("ГРУППА", 1),))
    assert not any(h.optional_supplement for h in guarded.hits)
    items[0] = replace(items[0], text="Фиктозол относится к группе ГРУППА.")
    items[2] = replace(items[2], text="Пояснение.")
    explicit = retrieve(Index(items), "5_1", "Фиктозол")
    assert any(h.reason == "group" and not h.optional_supplement for h in explicit.hits)


def test_followup_age_condition_is_kept_with_a_structured_recommendation():
    items = blocks(
        "Рекомендуется Фиктозол.",
        "Уровень достоверности доказательств 2.",
        "Комментарий: примечание.",
        "У детей недостаточно данных.",
    )
    result = retrieve(Index(items), "5_1", "Фиктозол")
    (packet,) = adaptive_packets(result, "Учебная КР")
    assert [f.text for f in packet] == [b.text for b in items]

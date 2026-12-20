from dataclasses import replace

import pytest

from llm_rag.clinical_rag.compaction import compact_hits
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.retriever import Hit


def _hit(section, ordinal, edition="1_1"):
    return Hit(
        Block(edition, ordinal, section, f"{section}, {ordinal}", "Рекомендация [1]"),
        "direct",
        False,
        (Block(edition, ordinal + 1, section, f"{section}, {ordinal + 1}", "При наличии условия"),),
    )


def test_retains_thematic_bundle_at_first_matched_rank_and_records_all_addresses():
    original = _hit("Исходный документ", 7)
    thematic = _hit("3.1 Лечение", 20)
    unrelated = replace(_hit("1.2 Диагностика", 30), reason="anchor")
    assert compact_hits((original, unrelated, thematic, thematic)) == (
        (thematic, unrelated),
        {20: (7,), 21: (8,)},
    )


@pytest.mark.parametrize(
    "change",
    [
        {"reason": "group"},
        {"caution": True},
        {"related": ()},
    ],
)
def test_keeps_different_bundle_roles_and_isolated_hits(change):
    original = replace(_hit("Исходный документ", 7), **change)
    thematic = _hit("3.1 Лечение", 20)
    assert compact_hits((original, thematic)) == ((original, thematic), {})


@pytest.mark.parametrize(
    "change",
    [
        {"text": "Рекомендация [2]"},
        {"context": "Только при другом условии"},
        {"table_id": "table", "row": 1, "column": 2},
        {"context_ordinals": (99,)},
    ],
)
def test_keeps_distinct_text_and_table_context(change):
    original = _hit("Исходный документ", 7)
    original = replace(original, block=replace(original.block, **change))
    thematic = _hit("3.1 Лечение", 20)
    assert compact_hits((original, thematic)) == ((original, thematic), {})


def test_keeps_ambiguous_theme_duplicates_and_multiple_editions():
    original = _hit("Исходный документ", 7)
    thematic = _hit("3.1 Лечение", 20)
    another_section = _hit("3.2 Лечение", 30)
    another_edition = _hit("3.1 Лечение", 20, "1_2")
    assert compact_hits((original, thematic, another_section)) == (
        (original, thematic, another_section),
        {},
    )
    assert compact_hits((original, another_edition)) == ((original, another_edition), {})


def test_keeps_group_proof_at_original_address():
    original = _hit("Исходный документ", 7)
    thematic = _hit("3.1 Лечение", 20)
    group = replace(_hit("3.1 Лечение", 30), reason="group", related=(original.block,))
    assert compact_hits((original, thematic, group)) == ((original, thematic, group), {})

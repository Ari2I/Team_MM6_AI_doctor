import pytest

from llm_rag.clinical_rag.groups import find_groups, mentions
from llm_rag.clinical_rag.models import Block, GroupLink


def block(ordinal: int, text: str, edition: str = "sample_1") -> Block:
    return Block(edition, ordinal, "Синтетический раздел", f"Абзац {ordinal}", text)


@pytest.mark.parametrize(
    ("text", "inn", "expected"),
    [
        ("Выдержка о САЛЬБУТАМОЛЕ**.", "сальбутамол", True),
        ("Исследование фиктозола¹.", "фиктозол", True),
        ("Новый фторфиктозол и фиктозолат", "фиктозол", False),
        ("фтор-фиктозол", "фиктозол", False),
        ("Фиктозол + Моксатин", "фиктозол", False),
        ("Моксатин/Фиктозол", "фиктозол", False),
        ("Фиктозол** / Моксатин", "фиктозол+моксатин", True),
        ("Фиктозол и Моксатин", "фиктозол+моксатин", False),
        ("Нужны данные о Фиктозоле", "", False),
    ],
)
def test_mentions(text: str, inn: str, expected: bool) -> None:
    assert mentions(text, inn) is expected


def test_explicit_member_and_glossary_include_original_ordinals() -> None:
    blocks = [
        block(4, "МБА – модельные бета-агонисты (некоторые препараты группы АТХ R03AC)."),
        block(15, "К группе МБА относятся Фиктозол и Моксатин."),
    ]
    assert set(find_groups(blocks, "фиктозол")) == {
        GroupLink("МБА", (15,), "explicit"),
        GroupLink("модельные бета-агонисты", (4, 15), "explicit"),
    }


@pytest.mark.parametrize(
    "text",
    [
        "Фиктозол не относится к группе МБА.",
        "Группа МБА включает все перечисленные препараты, кроме Фиктозола.",
        "При применении Фиктозола назначается препарат группы МБА.",
        "Также обсуждаются Фиктозол и группа МБА.",
        "Фиктозол — R03AC01; МБА — некоторые препараты группы АТХ R03AC.",
        "Группа МБА включает Фиктозол + Моксатин.",
        "В группу МБА входит Моксатин, который применяют после Фиктозола.",
    ],
)
def test_unsupported_membership(text: str) -> None:
    assert find_groups([block(1, text)], "фиктозол") == []


def test_anaphoric_group_remains_a_context_candidate() -> None:
    item = block(
        8,
        "Эта группа препаратов называется – модельные бета-агонисты (МБА). "
        "В качестве средства быстрого действия используется фиктозол. "
        "Препараты данной группы обсуждаются отдельно.",
    )
    assert set(find_groups([item], "фиктозол")) == {
        GroupLink("МБА", (8,), "context"),
        GroupLink("модельные бета-агонисты", (8,), "context"),
    }


def test_ambiguous_abbreviation_is_not_expanded() -> None:
    blocks = [
        block(1, "МБА – модельные бета-агонисты."),
        block(2, "МБА – медленные бета-агонисты."),
        block(3, "Фиктозол относится к группе МБА."),
    ]
    assert find_groups(blocks, "фиктозол") == [GroupLink("МБА", (3,), "context")]


def test_blocks_from_different_editions_are_rejected() -> None:
    blocks = [block(1, "Фиктозол относится к группе МБА."), block(1, "МБА", "sample_2")]
    with pytest.raises(ValueError, match="one edition"):
        find_groups(blocks, "фиктозол")

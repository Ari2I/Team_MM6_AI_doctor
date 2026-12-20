import pytest

from llm_rag.clinical_rag.group_evidence import group_proofs
from llm_rag.clinical_rag.groups import find_groups
from llm_rag.clinical_rag.models import Block, GroupLink


def block(ordinal: int, text: str, edition: str = "sample") -> Block:
    return Block(edition, ordinal, "3. Лечение", f"Абзац {ordinal}", text)


def verify(anchor: Block, quote: str, *other: Block) -> list:
    blocks = [anchor, *other]
    groups = tuple(find_groups(blocks, "фиктозол"))
    return group_proofs("фиктозол", anchor, quote, {item.ordinal: item for item in blocks}, groups)


def test_group_proof_uses_exact_sentences() -> None:
    quote = "Рекомендуется применение модельных бета-агонистов для лечения заболевания."
    member = "Группа модельные бета-агонисты включает Фиктозол и Моксатин."
    anchor = block(3, f"Вводный текст. {quote}")
    assert verify(anchor, quote, block(2, f"{member} Далее другой абзац.")) == [
        ((3, quote), (2, member))
    ]


@pytest.mark.parametrize("alias", ["МБА — модельные бета-агонисты.", "Модельные бета-агонисты (МБА)."])
def test_alias_proof_contains_explicit_expansion(alias: str) -> None:
    quote = "Рекомендуются МБА для лечения заболевания."
    member = "К группе модельные бета-агонисты относятся Фиктозол и Моксатин."
    assert GroupLink("МБА", (1, 2), "explicit") in find_groups([block(2, member), block(1, alias)], "фиктозол")
    assert verify(block(3, quote), quote, block(2, member), block(1, alias)) == [
        ((3, quote), (2, member), (1, alias))
    ]


@pytest.mark.parametrize(
    "quote",
    [
        "Рекомендуются не МБА для лечения заболевания.",
        "Рекомендуется исследование МБА для лечения заболевания.",
        "Рекомендуется Другойпрепарат для лечения заболевания с МБА.",
        "Рекомендуются АМБА для лечения заболевания.",
        "Рекомендуются МБА, кроме Фиктозола, для лечения заболевания.",
        "Рекомендуются МБА только для лечения заболевания.",
        "Рекомендуются МБА для профилактики заболевания.",
        "Рекомендуются МБА для облегчения симптомов заболевания.",
        "Рекомендуются МБА для контроля симптомов.",
        "Рекомендуются МБА для лечения заболевания в исследовании.",
    ],
)
def test_group_must_be_object_of_positive_recommendation(quote: str) -> None:
    assert verify(block(3, quote), quote, block(2, "К группе МБА относится Фиктозол.")) == []


def test_membership_must_be_exact_and_from_same_edition() -> None:
    quote = "Рекомендуются МБА для лечения заболевания."
    anchor = block(3, quote)
    membership = "К группе МБА относится Фиктозол."
    group = GroupLink("МБА", (2,), "explicit")
    assert group_proofs("фиктозол", anchor, quote, {2: block(2, membership, "other")}, (group,)) == []
    assert verify(anchor, quote.casefold(), block(2, membership)) == []
    assert verify(anchor, quote, block(2, membership.replace("Фиктозол", "Фиктозолат"))) == []


@pytest.mark.parametrize(
    "other",
    [
        "МБА — медленные бета-агонисты.",
        "Фиктозол не относится к группе МБА.",
    ],
)
def test_conflicting_definition_or_membership_blocks_proof(other: str) -> None:
    quote = "Рекомендуются МБА для лечения заболевания."
    assert verify(
        block(4, quote),
        quote,
        block(3, "К группе МБА относится Фиктозол."),
        block(2, "МБА — модельные бета-агонисты."),
        block(1, other),
    ) == []

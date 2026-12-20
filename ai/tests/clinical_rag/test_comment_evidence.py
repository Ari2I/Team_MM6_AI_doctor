import pytest

from llm_rag.clinical_rag.comment_evidence import comment_proofs
from llm_rag.clinical_rag.models import Block

THESIS = "Рекомендовано назначение препаратов из группы модельных средств для лечения заболевания."
ROUTED = "Рекомендуется парентеральное введение примеринов для лечения заболевания."
GROUP = "Комментарии: К группе модельных средств относится тестонол."
CHOICE = "Комментарии: Препаратом выбора является тестонол."
USE = "При проявлениях II стадии тестонол используется в дозе 100 мг per os."


def source(parent, comment, bridge="Уровень убедительности рекомендаций С."):
    return {
        ordinal: Block("edition", ordinal, "3. Лечение", str(ordinal), text)
        for ordinal, text in enumerate((parent, bridge, comment), start=1)
    }


def test_comment_explicitly_links_drug_to_recommended_group():
    blocks = source(THESIS, GROUP)
    assert comment_proofs("тестонол", blocks[1], THESIS, blocks) == [
        ((1, THESIS), (3, GROUP))
    ]


def test_comment_with_explicit_choice_and_separate_named_regimen():
    blocks = source(THESIS, f"{CHOICE} {USE}")
    assert comment_proofs("тестонол", blocks[3], USE, blocks) == [
        ((1, THESIS), (3, CHOICE), (3, USE))
    ]


def test_routes_accept_specific_parenteral_route():
    comment = "Комментарии: К примеринам для в/в введения относятся фиктозол, макетол."
    blocks = source(ROUTED, comment)
    for inn in ("фиктозол", "макетол"):
        assert comment_proofs(inn, blocks[1], ROUTED, blocks) == [((1, ROUTED), (3, comment))]


@pytest.mark.parametrize(("parent", "comment", "bridge"), [
    (THESIS, GROUP, "Другой абзац."),
    (THESIS, "Комментарии: К группе АТХ A01 относится тестонол.", "УУР С."),
    (THESIS, "Комментарии: Например, к группе модельных средств относится тестонол.", "УУР С."),
    (THESIS, GROUP.removeprefix("Комментарии: "), "УУР С."),
    (THESIS, "Комментарии: К группе прочих средств относится тестонол.", "УУР С."),
    (THESIS, "Комментарии: К группе модельных средств не относится тестонол.", "УУР С."),
    (THESIS, "Комментарии: В исследовании использовался тестонол.", "УУР С."),
    (THESIS, "Комментарии: Тестонол — 100 мг.", "УУР С."),
    (THESIS, "Комментарии: К группе модельных средств относится другозол.", "УУР С."),
    (THESIS, "Комментарии: К группе модельных средств относится тестонол + препарат.", "УУР С."),
    (THESIS, "Комментарии: К группе модельных средств относится тестонол в сочетании с А.", "УУР С."),
    ("Рекомендуется при применении препаратов группы модельных средств назначить другое средство.",
     GROUP, "УУР С."),
    ("Рекомендуется назначение другозола.", CHOICE, "УУР С."),
    ("Рекомендуется назначение препаратов группы модельных средств. Рекомендуется другое лечение.",
     CHOICE, "УУР С."),
    (ROUTED, "Комментарии: К примеринам для приема внутрь относится тестонол.", "УУР С."),
    (ROUTED, "Комментарии: К препаратам для в/в введения относится тестонол.", "УУР С."),
])
def test_unproven_clinical_relationship(parent, comment, bridge):
    blocks = source(parent, comment, bridge)
    assert comment_proofs("тестонол", blocks[1], parent, blocks) == []
    assert comment_proofs("тестонол", blocks[3], comment, blocks) == []


def test_later_step_does_not_identify_group_by_order_alone():
    thesis = "Рекомендовано начинать лечение с втирания препарата для устранения проявлений."
    comment = "Комментарии: После подсыхания антисептика проводят обработку эмульсией тестонола."
    blocks = source(thesis, comment)
    assert comment_proofs("тестонол", blocks[1], thesis, blocks) == []

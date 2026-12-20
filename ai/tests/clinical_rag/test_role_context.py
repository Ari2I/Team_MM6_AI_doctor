from llm_rag.clinical_rag.models import Block, GroupLink
from llm_rag.clinical_rag.retriever import Hit, Retrieval
from llm_rag.clinical_rag.role_context import context_blocks


def block(ordinal, text, *, section="Лечение", **fields):
    return Block("test", ordinal, section, f"Абзац {ordinal}", text, **fields)


def retrieval(*hits, groups=()):
    return Retrieval("test", "fingerprint", "Тестол", "CANDIDATES", groups=groups, hits=hits)


def test_list_keeps_preceding_recommendation_across_intervening_paragraphs():
    source = (
        block(1, "Рекомендуется первая схема лечения."),
        block(2, "Варианты для этой схемы:"),
        block(3, "• Тестол."),
        block(4, "Рекомендуется вторая схема лечения."),
    )
    limit = sum(len(part.text) for part in source[:3])
    selected, omitted = context_blocks(
        retrieval(Hit(source[2], "direct", False, ())), reversed(source), max_chars=limit
    )
    assert selected == source[:3]
    assert not omitted


def test_comment_does_not_inherit_the_recommendation_from_a_sibling_heading():
    source = (
        block(1, "Первый подраздел", heading_level=2),
        block(2, "Рекомендуется первая схема лечения."),
        block(3, "Второй подраздел", heading_level=2),
        block(4, "Комментарий: сведения о Тестоле."),
        block(5, "Рекомендуется вторая схема лечения."),
    )
    selected, omitted = context_blocks(retrieval(Hit(source[3], "direct", False, ())), source)
    assert selected == (source[2], source[3])
    assert not omitted


def test_table_evidence_reserves_headers_and_complete_row_before_optional_hits():
    source = (
        block(1, "Вещество", table_id="table", row=1, column=1),
        block(2, "Условия", table_id="table", row=1, column=2),
        block(3, "Тестол", table_id="table", row=2, column=1, context_ordinals=(1,)),
        block(4, "Только при условии наблюдения", table_id="table", row=2, column=2, context_ordinals=(2,)),
        block(5, "Дополнительный абзац по той же теме."),
    )
    hits = retrieval(Hit(source[4], "semantic", False, ()), Hit(source[2], "direct", False, ()))
    limit = sum(len(part.text) for part in source[:4])
    assert context_blocks(hits, source, max_chars=limit) == (source[:4], False)
    selected, omitted = context_blocks(hits, source, max_chars=limit - 1)
    assert source[2] not in selected
    assert sum(len(part.text) for part in selected) <= limit - 1
    assert omitted


def test_group_recommendation_includes_membership_and_reports_when_it_does_not_fit():
    source = (
        block(1, "К группе Альфа относятся Тестол и Другол.", section="Определения"),
        block(2, "Рекомендуется применять группу Альфа для лечения."),
    )
    hits = retrieval(
        Hit(source[1], "group", False, (source[0],)), groups=(GroupLink("группу Альфа", (1,), "explicit"),)
    )
    assert context_blocks(hits, source) == (source, False)
    assert context_blocks(hits, source, max_chars=len(source[0].text)) == ((source[0],), True)


def test_plain_list_adds_advice_only_within_the_same_heading_and_remaining_budget():
    source = (
        block(1, "Раздел один", heading_level=2),
        block(2, "Рекомендуется другая группа."),
        block(3, "Раздел два", heading_level=2),
        block(4, "Группу рекомендуется использовать для контроля заболевания."),
        block(5, "Рекомендуется учитывать переносимость."),
        block(6, "Другол в таблетках."),
        block(7, "Тестол в таблетках."),
        block(8, "Рекомендуется другая схема."),
    )
    hits = retrieval(Hit(source[6], "direct", False, ()))
    selected, omitted = context_blocks(hits, source)
    assert selected == source[2:7] and not omitted
    essential = (source[2], source[6])
    assert context_blocks(hits, source, max_chars=sum(len(b.text) for b in essential)) == (essential, False)

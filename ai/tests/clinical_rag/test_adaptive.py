from dataclasses import replace

import pytest

from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.pro import adaptive_packets, packets_for
from llm_rag.clinical_rag.retriever import Hit, Retrieval
from llm_rag.ml2.classifier import MAX_QUOTE_CHARS
from llm_rag.ml2.evidence_selection import EvidenceContextLimit


TITLE = "Учебная КР"


def block(i, text="Фиктозол"):
    return Block("1_1", i, "Раздел", f"пункт {i}", text)


def direct(n):
    hits = tuple(Hit(block(i), "direct", False, ()) for i in range(1, n + 1))
    return Retrieval("1_1", "hash", "Фиктозол", "CANDIDATES", n, hits=hits)


def locations(packet):
    return {f.location for f in packet}


def test_drop_lowest_ranked_supplement_and_keep_group_with_evidence():
    result = direct(8)
    hits = (
        Hit(block(21, "Пример"), "semantic", False, ()),
        Hit(block(20, "Пример"), "semantic", False, ()),
        Hit(block(11, "Правило для группы"), "group", False, (block(9, "Условие"), block(10, "Связь"))),
    )
    result = replace(result, hits=result.hits + hits)
    assert len(packets_for(result, TITLE, focused=True)) == 2
    (packet,) = adaptive_packets(result, TITLE, max_packets=1)
    assert locations(packet) == {f"пункт {i}" for i in (*range(1, 12), 21)}
    assert len(adaptive_packets(result, TITLE, max_packets=2)) == 2


def test_skip_whole_oversize_semantic_bundle_and_try_smaller_supplement():
    result = direct(1)
    hits = (
        Hit(block(3, "Сходный текст"), "semantic", False, (block(2, "а" * (MAX_QUOTE_CHARS + 1)),)),
        Hit(block(4, "Короткий текст"), "semantic", False, ()),
    )
    result = replace(result, hits=result.hits + hits)
    (packet,) = adaptive_packets(result, TITLE)
    assert locations(packet) == {"пункт 1", "пункт 4"}


@pytest.mark.parametrize(
    "protected",
    [
        Hit(block(13, "Фиктозол"), "direct", False, ()),
        Hit(block(13, "Определение"), "anchor", False, ()),
        Hit(block(13, "Условие"), "group", False, ()),
        Hit(block(13, "Применение ограничено"), "context", True, ()),
        Hit(block(13, "Исключение"), "semantic", True, ()),
        Hit(block(13, "Если выполнено условие"), "semantic", False, ()),
        Hit(block(13, "После 12 лет"), "semantic", False, ()),
        Hit(block(13, "Таблица"), "semantic", False, (block(14, "При непереносимости"),)),
        Hit(block(13, "Фрагмент"), "semantic", False, (block(14, "Только при условии"),)),
    ],
)
def test_over_budget_required_evidence_stops_the_pair(protected):
    result = direct(12)
    result = replace(result, hits=(*result.hits, protected))
    with pytest.raises(EvidenceContextLimit):
        adaptive_packets(result, TITLE, max_packets=1)


def test_removing_semantic_hit_does_not_remove_its_use_as_direct_context():
    result = direct(11)
    shared = block(12, "Соседнее условие")
    main = replace(result.hits[0], related=(shared,))
    extra = Hit(shared, "semantic", False, (block(13, "Дополнительная строка"),))
    result = replace(result, hits=(main, *result.hits[1:], extra))
    (packet,) = adaptive_packets(result, TITLE, max_packets=1)
    assert locations(packet) == {f"пункт {i}" for i in range(1, 13)}


def test_missing_inn_returns_no_packets():
    assert adaptive_packets(replace(direct(0), status="NO_MENTION"), TITLE) == ()


def test_invalid_edition_of_supplement_is_not_treated_as_overflow():
    result = direct(1)
    other = Hit(replace(block(3), edition="1_2"), "semantic", False, ())
    with pytest.raises(ValueError, match="редакции"):
        adaptive_packets(replace(result, hits=(*result.hits, other)), TITLE)


def test_anchor_and_proof_must_be_visible_in_the_same_packet():
    # Earlier packets already include the two fragments separately.
    # The complete proof must be repeated together in a later packet.
    result = direct(25)
    first, second = result.hits[0].block, result.hits[12].block
    hits = (
        replace(result.hits[0], related=(block(26),)),
        *result.hits[1:12],
        replace(result.hits[12], related=(block(27),)),
        *result.hits[13:],
        Hit(block(26), "group", False, (block(27), first, second)),
    )
    packets = adaptive_packets(replace(result, hits=hits), TITLE)
    proof = {f"пункт {i}" for i in (1, 13, 26, 27)}
    assert sum(proof <= locations(packet) for packet in packets) == 1
    assert all(len(packet) <= 12 for packet in packets)


def test_oversize_bundle_is_not_covered_by_scattered_fragments():
    result = direct(25)
    proof = tuple(hit.block for hit in result.hits[:13])
    linked = Hit(proof[0], "group", False, proof[1:])
    with pytest.raises(EvidenceContextLimit, match="EVIDENCE_BUNDLE_EXCEEDS_CONTEXT"):
        adaptive_packets(replace(result, hits=(*result.hits, linked)), TITLE)


def test_weak_group_can_yield_space_but_its_restriction_cannot():
    result = direct(12)
    hint = Hit(block(14, "Группа средств"), "group", False, (result.hits[0].block,), weak_group=True)
    (packet,) = adaptive_packets(replace(result, hits=(*result.hits, hint)), TITLE, max_packets=1)
    assert locations(packet) == {f"пункт {i}" for i in range(1, 13)}
    for mandatory in (
        replace(hint, weak_group=False),
        replace(hint, related=(*hint.related, block(15, "У взрослых"))),
        replace(hint, block=block(14, "Не рекомендуется группа средств")),
    ):
        with pytest.raises(EvidenceContextLimit):
            adaptive_packets(replace(result, hits=(*result.hits, mandatory)), TITLE, max_packets=1)

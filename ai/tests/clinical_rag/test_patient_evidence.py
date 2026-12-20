from dataclasses import replace
import json

import pytest

from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.pro import evaluate, packets_for, select_packets
from llm_rag.clinical_rag.retriever import Hit, Retrieval
from llm_rag.ml2.classifier import ClassificationRequest, MAX_QUOTE_CHARS
from llm_rag.ml2.pro_evidence import pro_prompt

TITLE = "Учебная КР"
ADVICE = "Фиктозол рекомендуется для лечения заболевания."


def block(i, text=ADVICE, section="Лечение"):
    return Block("42_1", i, section, f"{section}, абз. {i}", text)


def direct(i, *context, text=ADVICE, caution=False):
    return Hit(block(i, text), "direct", caution, context)


def result(*hits):
    return Retrieval("42_1", "hash", "Фиктозол", "CANDIDATES", len(hits), hits=hits)


def recommendation(system, payload):
    assert "PRIVATE" not in system + payload
    ref = next(
        s["id"] for f in json.loads(payload)["fragments"] for s in f["sentences"] if ADVICE in s["text"]
    )
    return {
        "claims": [
            dict(
                ref=ref,
                role="CORE_TREATMENT",
                action="recommend",
                category="А",
                purpose="для лечения заболевания",
                explanation="Пример",
                target_ref=None,
                conditions=[],
            )
        ]
    }


def test_second_pass_combines_priorities_without_losing_restriction_or_context():
    sample = result(direct(2, block(1, "Только взрослым."), caution=True), direct(8))
    assert len(packets_for(sample, TITLE)) == 2
    selected, (packet,) = select_packets(sample, TITLE, {"age": "25"}, max_packets=1)
    assert not selected.review_only and not selected.deferred
    assert {f.location for f in packet} == {block(i).locator for i in [1, 2, 8]}


def test_duplicate_bundles_recover_budget_and_remain_addressable():
    original = "Исходный документ"
    copy = Hit(block(101, section=original), "direct", False, (block(102, "Пример.", original),))
    sample = result(copy, direct(1, block(2, "Пример.")), *(direct(i) for i in range(10, 20)))
    selected, (packet,) = select_packets(sample, TITLE, {}, max_packets=1)
    assert not selected.review_only
    assert dict(selected.aliases) == {1: (101,), 2: (102,)}
    assert copy in selected.hits and len(packet) == 12


@pytest.mark.parametrize("large", [False, True])
def test_overflow_is_local_only_even_if_a_valid_subset_fits(large):
    extra = direct(50, block(49, "я" * (MAX_QUOTE_CHARS + 1))) if large else direct(50)
    sample = result(*(direct(i) for i in range(1, 13)), extra)
    selected, packets = select_packets(sample, TITLE, {}, max_packets=1)
    assert selected.review_only and selected.deferred == (50,)
    assert extra in selected.hits and len(packets) == 1
    assert len(packets[0]) == 12 and block(50).locator not in {f.location for f in packets[0]}
    answer = evaluate(selected, TITLE, lambda *_: pytest.fail("partial prompt"), prepared=packets)
    assert answer.status == "NEEDS_REVIEW" and answer.proposed_category is None


def test_byte_budget_uses_the_serialized_prompt():
    sample = result(*(direct(i, text=("Учебная фраза " * 55)) for i in range(1, 13)))
    selected, packets = select_packets(sample, TITLE, {}, max_packets=1)
    assert selected.review_only and selected.deferred
    assert len(packets) == 1
    for packet in packets:
        req = ClassificationRequest("local", "pair", TITLE, selected.inn, packet, {})
        assert len(pro_prompt(req)[1].encode()) <= 24000


@pytest.mark.parametrize(
    "heading, facts, expected",
    [
        ("Для пациентов старше 10 лет:", {"age": "10"}, "NOT_MET"),
        ("Для пациентов старше 10 лет:", {}, "UNKNOWN"),
        ("Для пациентов старше 10 лет:", {"age": "11"}, "MET"),
        ("При положительном тесте на маркер-X:", {"test": "тест на маркер-Y положительный"}, "UNKNOWN"),
        ("При вирусной этиологии:", {"diagnosis": "Бактериальное заболевание PRIVATE"}, "NOT_MET"),
        ("При наличии симптома X:", {"diagnosis": "PRIVATE; симптома X нет"}, "NOT_MET"),
        ("В составе комбинированной терапии:", {"purpose": "монотерапия"}, "NOT_MET"),
        ("Не рекомендуется применять:", {}, "UNKNOWN"),
    ],
)
def test_parent_condition_cannot_be_ignored_by_model(heading, facts, expected):
    sample = result(direct(2, block(1, heading), text="- " + ADVICE))
    selected, packets = select_packets(sample, TITLE, facts)
    answer = evaluate(selected, TITLE, recommendation, context=facts, prepared=packets)
    assert answer.grounds[0]["applicability"] == expected
    assert (answer.proposed_category == "А") == (expected == "MET")
    assert any(block(1).locator in c["text"] for c in answer.grounds[0]["conditions"])


def test_age_in_table_header_is_local_and_checked_even_if_pro_omits_it():
    header = replace(block(3, "Детям младше 6 лет"), table_id="table")
    cell = replace(block(8), table_id="table", context_ordinals=(3,))
    sample = result(Hit(cell, "direct", False, (header,)))
    answer = evaluate(sample, TITLE, recommendation, context={"age": "7"})
    assert answer.grounds[0]["applicability"] == "NOT_MET" and not answer.proposed_category


def test_another_independent_thesis_in_packet_does_not_change_applicability():
    sample = result(direct(1), direct(2, text="Взрослым рекомендуется другой препарат."))
    answer = evaluate(sample, TITLE, recommendation, context={"age": "8"})
    assert answer.proposed_category == "А"


def test_rank_reflects_local_facts_without_deleting_the_other_population():
    sample = result(
        direct(1, text="Взрослым назначают Фиктозол."), direct(8, text="Детям назначают Фиктозол.")
    )
    for age, expected in [("17", 8), ("18", 1)]:
        selected, (packet,) = select_packets(sample, TITLE, {"age": age})
        assert selected.hits[0].block.ordinal == expected
        assert len(packet) == 2


def test_repeated_table_heading_does_not_promote_every_dosage_cell():
    header = replace(block(1, "При остром течении"), table_id="t")
    rows = tuple(
        Hit(replace(block(i, "Доза"), table_id="t", context_ordinals=(1,)), "context", False, (header,))
        for i in range(3, 30)
    )
    age = replace(rows[-1], block=replace(rows[-1].block, text="Пациентам младше 5 лет"))
    anchor = replace(block(2), table_id="t", context_ordinals=(1,))
    selected, (packet,) = select_packets(
        result(Hit(anchor, "direct", False, (header,)), *rows[:-1], age),
        TITLE,
        {"diagnosis": "Острое течение"},
        max_packets=1,
    )
    assert not selected.review_only
    assert {f.location for f in packet} == {header.locator, anchor.locator, age.block.locator}


def test_age_restriction_on_sibling_is_not_assigned_to_the_other_option():
    parent = block(1, "Доступны варианты:")
    first = block(2, "- Взрослым предлагается другое средство.")
    sample = result(direct(3, parent, first, text="- " + ADVICE))
    answer = evaluate(sample, TITLE, recommendation, context={"age": "9"})
    assert answer.proposed_category == "А"


def test_whole_local_bundle_count_is_separate_from_any_subset_sent_to_pro():
    from llm_rag.clinical_rag.benchmark import covered_locally

    a, b = block(5, "Условие."), block(6, "Тезис.")
    excerpt = {
        "edition": "42_1",
        "official": {"paragraphs": [{"text": p.text, "locator": p.locator} for p in (a, b)]},
    }
    assert not covered_locally(excerpt, (Hit(a, "direct", False, ()), Hit(b, "direct", False, ())))
    assert covered_locally(excerpt, (Hit(a, "direct", False, (b,)),))
    assert not covered_locally(excerpt, (Hit(a, "direct", False, (replace(b, edition="42_2"),)),))


def test_repeated_anchor_cannot_bypass_condition_when_only_neighbour_was_quoted():
    sample = result(direct(2, block(1, "Только для взрослых:"), text="- " + ADVICE))
    (full,) = packets_for(sample, TITLE)
    isolated = (full[1],)

    def overlook_first(system, payload):
        if len(json.loads(payload)["fragments"]) == 2:
            return {"claims": []}
        return recommendation(system, payload)

    answer = evaluate(sample, TITLE, overlook_first, context={"age": "11"}, prepared=(full, isolated))
    assert answer.proposed_category is None and answer.grounds[0]["applicability"] == "UNKNOWN"
    assert "отсутствует в пакете" in answer.grounds[0]["conditions"][0]["text"]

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

@pytest.mark.parametrize(
    "facts, states",
    [
        ({}, {"pregnancy": "UNKNOWN", "age": "UNKNOWN", "stage": "UNKNOWN", "complications": "UNKNOWN"}),
        (
            {"pregnant": "true", "age": "24", "diagnosis": "Болезнь тестовая, стадия II, с осложнениями"},
            {"pregnancy": "MET", "age": "MET", "stage": "MET", "complications": "MET"},
        ),
        (
            {"pregnant": "false", "age": "14", "diagnosis": "Болезнь тестовая, стадия I, без осложнений"},
            {"pregnancy": "NOT_MET", "age": "NOT_MET", "stage": "NOT_MET", "complications": "NOT_MET"},
        ),
    ],
)
def test_nested_headings_are_packet_context_and_independent_local_conditions(facts, states):
    from llm_rag.clinical_rag.applicability import _LABELS, local_claims
    from llm_rag.ml2.classifier import Citation
    from llm_rag.ml2.pro_evidence import Claim

    items = blocks(
        "3.1 Лечение у беременных",
        "Вводное замечание.",
        "3.1.2 Стадия II у взрослых с осложнениями",
        "Вводное замечание.",
        "Рекомендуется использовать Фиктозол.",
        "3.2 Общие меры",
        "Рекомендуется использовать Фиктозол.",
    )
    result = retrieve(Index(items), "5_1", "Фиктозол")
    packets = adaptive_packets(result, "Учебная КР")
    for item in (items[4], items[6]):
        packet = next(p for p in packets if any(f.location == item.locator for f in p))
        citation = Citation("example", "source", "КР", item.edition, "", item.locator, item.text)
        # Test independent diagnosis even if role grounding rejects the citation.
        claim = Claim("example", "А", "recommend", None, "", None, "", False, (citation,), ())
        (checked,) = local_claims([claim], packet, result, facts)
        if item == items[4]:
            assert {items[0].locator, items[2].locator} <= {fragment.location for fragment in packet}
            assert {condition["text"].split(" · ")[0]: condition["status"] for condition in checked.conditions} == {
                _LABELS[key]: status for key, status in states.items()
            }
            # If a contextual heading was omitted from the prompt it remains an unknown.
            cropped = [f for f in packet if f.location != items[0].locator]
            (checked,) = local_claims([claim], cropped, result, facts)
            assert any(c["text"].startswith(_LABELS["pregnancy"]) and c["status"] == "UNKNOWN" for c in checked.conditions)
        else:
            assert not checked.conditions


@pytest.mark.parametrize(
    "purpose, expected", [("", "unknown"), ("лечение", "contradicted"), ("профилактика", "unknown"),
                           ("вторичная профилактика", "confirmed")]
)
def test_prevention_purpose_in_section_title(purpose, expected):
    from llm_rag.clinical_rag.applicability import rank_for_patient

    (item,) = blocks("Рекомендуется использовать Фиктозол.")
    item = replace(item, section="4. Вторичная профилактика", locator="4. Вторичная профилактика, абз. 1")
    result = retrieve(Index([item]), "5_1", "Фиктозол")
    assert rank_for_patient(result, {"purpose": purpose}).hits[0].checks == ((1, "section.purpose", expected),)


def test_html_headings_survive_database_round_trip_and_keep_independent_hierarchies(tmp_path):
    from llm_rag.clinical_rag.applicability import rank_for_patient
    from llm_rag.clinical_rag.database import ClinicalIndex
    from llm_rag.clinical_rag.parser import parse_edition

    parsed = parse_edition({"id": "5_1", "obj": {"sections": [{"title": "Лечение", "content": (
        "<h2>Лечение у беременных</h2>"
        "<h4>Осложненное течение</h4>"
        "<p>3.1.2 Стадия II у взрослых</p>"
        "<p>Рекомендуется использовать Фиктозол.</p>"
        "<h4>Общие меры</h4>"
        "<p>Рекомендуется использовать Фиктозол.</p>"
        "<h2>Другой раздел</h2>"
        "<p>Рекомендуется использовать Фиктозол.</p>"
    )}]}})
    path = tmp_path / "clinical.sqlite"
    with ClinicalIndex(path) as index:
        index.replace("5_1", f"{PARSER_VERSION}:eligible:hash", parsed)
    with ClinicalIndex(path, readonly=True) as index:
        assert index.blocks("5_1") == parsed
        assert [block.heading_level for block in index.search("5_1", ["Лечение"])] == [2]
        result = retrieve(index, "5_1", "Фиктозол")

    assert [block.heading_level for block in parsed] == [2, 4, 0, 0, 4, 0, 2, 0]
    assert dict(result.headings)[4] == (1, 2, 3)
    assert dict(result.headings)[6] == (1, 5)
    assert dict(result.headings)[8] == (7,)
    ranked = rank_for_patient(result, {})
    checks = {hit.block.ordinal: {name for _, name, _ in hit.checks} for hit in ranked.hits}
    assert checks[4] == {"pregnancy", "complications", "age", "stage"}
    assert checks[6] == {"pregnancy"}
    assert not checks[8]


def test_index_without_heading_table_can_open_readonly_then_upgrade(tmp_path):
    import sqlite3

    from llm_rag.clinical_rag.database import ClinicalIndex

    original = blocks("Фиктозол.")
    path = tmp_path / "legacy.sqlite"
    with ClinicalIndex(path) as index:
        index.replace("5_1", "legacy", original)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE block_headings")
    with ClinicalIndex(path, readonly=True) as index:
        assert index.blocks("5_1") == original
        assert index.search("5_1", ["Фиктозол"]) == original
    replacement = [replace(original[0], heading_level=3)]
    with ClinicalIndex(path) as index:
        assert index.blocks("5_1") == original
        index.replace("5_1", "current", replacement)
    with ClinicalIndex(path, readonly=True) as index:
        assert index.blocks("5_1") == replacement


def test_numbered_prose_can_leave_a_numbered_html_branch():
    from llm_rag.clinical_rag.structure import heading_context

    items = blocks(
        "3. Лечение",
        "3.1 Лечение у беременных",
        "Уточнение",
        "3.2 Общие меры",
        "Рекомендуется использовать Фиктозол.",
    )
    items[0] = replace(items[0], heading_level=2)
    items[1] = replace(items[1], heading_level=3)
    items[2] = replace(items[2], heading_level=4)
    assert heading_context(items)[5] == (1, 4)

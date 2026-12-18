import json

import pytest

from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.indexer import prepare
from llm_rag.clinical_rag.parser import parse_edition
from llm_rag.clinical_rag.pro import select_packets
from llm_rag.clinical_rag.retriever import retrieve
from llm_rag.clinical_rag.table_evidence import table_proof


INN = "Фиктозол"


def _raw(html):
    return {
        "id": "1_1",
        "status": 0,
        "apply_status": "Применяется",
        "name": "Учебная КР",
        "obj": {"sections": [{"title": "3. Лечение", "content": html}]},
    }


def _table(headers, row, tail=""):
    head = "".join(f"<th>{text}</th>" for text in headers)
    cells = "".join(f"<td>{text}</td>" for text in row)
    return f"<table><thead><tr>{head}</tr></thead><tbody><tr>{cells}</tr>{tail}</tbody></table>"


def test_original_row_parts_and_headers_are_required():
    html = "<p>Таблица 1. Основное лечение</p>" + _table(
        ["МНН", "Клиническая рекомендация", "Контекст"],
        [INN, "Рекомендуется для лечения", "<p>При стадии I</p><p>Для взрослых</p>"],
        "<tr><td>Другозол</td><td>Не рекомендуется</td></tr>",
    )
    blocks = {block.ordinal: block for block in parse_edition(_raw(html))}
    drug = next(block for block in blocks.values() if block.text == INN)
    recommendation = next(block for block in blocks.values() if block.text == "Рекомендуется для лечения")
    proof = table_proof(INN, drug, blocks)
    assert proof == table_proof(INN, recommendation, blocks)
    assert [blocks[i].text for i in proof] == [
        "Таблица 1. Основное лечение", "МНН", "Клиническая рекомендация", "Контекст",
        INN, "Рекомендуется для лечения", "При стадии I", "Для взрослых",
    ]


@pytest.mark.parametrize(
    ("headers", "row", "tail"),
    [
        (["МНН", "Применение"], [INN, "Рекомендуется для лечения"], ""),
        (["МНН", "Доза"], [INN, "100 мг"], ""),
        (["Применение препаратов"], [INN], ""),
        (["Рекомендуемые препараты для лечения"], ["Фиктозол + Другозол"], ""),
        (["Рекомендуемые препараты для лечения"], ["Фиктозол*"], ""),
        (["Рекомендуемые препараты для лечения"], [INN], "<tr><td>Примечание. Ограничения</td></tr>"),
        (["Рекомендуемые препараты для лечения", "Статус"], [INN, "Не рекомендуется"], ""),
        (["МНН", "МНН", "Рекомендация"], [INN, "Другозол", "Рекомендуется для лечения"], ""),
    ],
)
def test_ambiguous_or_reference_cells_have_no_proof(headers, row, tail):
    blocks = {block.ordinal: block for block in parse_edition(_raw(_table(headers, row, tail)))}
    assert not any(table_proof(INN, block, blocks) for block in blocks.values())


def test_different_tables_cannot_complete_row():
    html = _table(["МНН"], [INN]) + _table(["Рекомендация"], ["Рекомендуется для лечения"])
    blocks = {block.ordinal: block for block in parse_edition(_raw(html))}
    assert not any(table_proof(INN, block, blocks) for block in blocks.values())


def test_over_budget_complete_row_is_deferred(tmp_path):
    html = _table(
        ["Рекомендуемые препараты для лечения", "Контекст"],
        [INN, "".join(f"<p>Фрагмент {i}</p>" for i in range(13))],
    )
    source = tmp_path / "edition.raw.json"
    source.write_text(json.dumps(_raw(html)), encoding="utf-8")
    with ClinicalIndex(":memory:") as index:
        prepare(index, source)
        result = retrieve(index, "1_1", INN, extra=0)

    hit = next(hit for hit in result.hits if hit.block.text == INN)
    proof = dict(result.table_proofs)[hit.block.ordinal]
    assert set(proof) == {part.ordinal for part in (hit.block, *hit.related)}
    selected, packets = select_packets(result, "Учебная КР", {}, max_packets=1)
    assert selected.review_only and hit.block.ordinal in selected.deferred
    assert all(INN != fragment.text for packet in packets for fragment in packet)

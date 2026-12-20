"""Conservative core-treatment proof using original table cells."""

import re
import unicodedata

from .models import Block


_COLUMN_RECOMMENDATION = re.compile(
    r"рекомендуемые (?:препараты|лекарственные препараты) для лечения(?: [^.!?;:]+)?"
    r"|(?:препараты|лекарственные препараты) первой линии(?: лечения)?"
)
_ROW_RECOMMENDATION = re.compile(
    r"рекомендуется (?:для лечения|в качестве терапии первой линии)"
)
_DRUG_COLUMN = re.compile(r"мнн|препарат(?:ы)?|лекарственн(?:ый препарат|ые препараты)")
_RECOMMENDATION_COLUMN = re.compile(r"(?:клиническая )?рекомендация|(?:клинические )?рекомендации")
_RESTRICTION = re.compile(
    r"\b(?:не|противопоказ\w*|запрещ\w*|запрет\w*|избега\w*|отмен\w*|исключ\w*|"
    r"кроме|вместо|альтернатив\w*|опциональн\w*|вспомогательн\w*|симптоматическ\w*|"
    r"сравнени\w*|плацебо|наблюдени\w*|диагностик\w*|исследован\w*|сочетани\w*|комбинаци\w*|"
    r"профилакти\w*|сопутств\w*|поддержива\w*)\b"
)
_NOTE = re.compile(r"^(?:примечани[ея]|сноск[аи])\b")
_FOOTNOTE = re.compile(r"[*†‡⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]")


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().replace("ё", "е").split())


def _label(text: str) -> str:
    return _normalized(text).rstrip(".:")


def age_label(block: Block) -> bool:
    return bool(block.table_id) and _label(block.text) in {"возраст", "возрастная группа"}


def reference_row(inn: str, anchor: Block, blocks: dict[int, Block]) -> tuple[int, ...]:
    """Keep the original drug row available for review without inferring a treatment role."""
    if not anchor.row or not anchor.table_id or _normalized(inn) != _normalized(anchor.text):
        return ()
    if not any(
        (header := blocks.get(i))
        and header.table_id == anchor.table_id
        and header.column == anchor.column
        and 0 < header.row < anchor.row
        and _DRUG_COLUMN.fullmatch(_label(header.text))
        for i in anchor.context_ordinals
    ):
        return ()
    row = [
        b for b in blocks.values()
        if b.edition == anchor.edition and b.table_id == anchor.table_id and b.row == anchor.row
    ]
    return tuple(sorted({i for cell in row for i in (cell.ordinal, *cell.context_ordinals)}))


def table_proof(inn: str, anchor: Block, blocks: dict[int, Block]) -> tuple[int, ...]:
    """Return original row and header ordinals for an explicit core-treatment recommendation.

    Retrieval must call this with the full table and retain the resulting row
    atomically. At validation time the packet must contain that same proof.
    """
    if not anchor.table_id or not anchor.row or not anchor.column or blocks.get(anchor.ordinal) != anchor:
        return ()
    name = _normalized(inn)
    if not name or _FOOTNOTE.search(inn):
        return ()
    table = [
        block for block in blocks.values()
        if block.edition == anchor.edition and block.table_id == anchor.table_id
    ]
    row = [block for block in table if block.row == anchor.row]
    named = [block for block in row if _normalized(block.text) == name]
    if len(named) != 1:
        return ()
    drug = named[0]
    # A split name cell could also carry another name, a form or a condition.
    if sum(block.column == drug.column for block in row) != 1:
        return ()

    required = {block.ordinal for block in row}
    # A row-spanning label can make the next physical row part of the same
    # recommendation. The stored coordinates do not encode the cell span.
    following = [block for block in table if block.row == anchor.row + 1]
    if following and (
        not any(block.column == drug.column for block in following)
        or any(required.intersection(block.context_ordinals) for block in following)
    ):
        return ()
    for cell in row:
        required.update(cell.context_ordinals)
    if not required <= blocks.keys():
        return ()
    evidence = [blocks[ordinal] for ordinal in required]
    row_start = min(cell.ordinal for cell in row)
    if any(
        block.edition != anchor.edition
        or (
            block.table_id != anchor.table_id
            and (block.table_id or block.row or block.ordinal >= row_start)
        )
        for block in evidence
    ):
        return ()
    if any(_RESTRICTION.search(_normalized(block.text)) or _FOOTNOTE.search(block.text) for block in evidence):
        return ()
    if any(_NOTE.match(_normalized(block.text)) for block in table):
        return ()

    drug_headers = [
        blocks[ordinal] for ordinal in drug.context_ordinals
        if 0 < blocks[ordinal].row < drug.row and blocks[ordinal].column == drug.column
    ]
    if any(
        0 < block.row < drug.row and block.column != drug.column
        and (_DRUG_COLUMN.fullmatch(_label(block.text)) or _COLUMN_RECOMMENDATION.fullmatch(_label(block.text)))
        for block in evidence
    ):
        return ()
    # A missing qualifier cell cannot be recovered from another row.
    for header in table:
        if header.row >= drug.row or not header.column:
            continue
        if age_label(header) and not any(header.ordinal in cell.context_ordinals for cell in row):
            return ()
    if anchor == drug and any(_COLUMN_RECOMMENDATION.fullmatch(_label(b.text)) for b in drug_headers):
        return tuple(sorted(required))
    if not any(_DRUG_COLUMN.fullmatch(_label(b.text)) for b in drug_headers):
        return ()
    recommendations = [
        block for block in row
        if block.column != drug.column
        and _ROW_RECOMMENDATION.fullmatch(_label(block.text))
        and any(
            0 < header.row < block.row and header.column == block.column
            and _RECOMMENDATION_COLUMN.fullmatch(_label(header.text))
            for header in (blocks[ordinal] for ordinal in block.context_ordinals)
        )
    ]
    if len(recommendations) == 1 and anchor in (drug, recommendations[0]):
        return tuple(sorted(required))
    return ()

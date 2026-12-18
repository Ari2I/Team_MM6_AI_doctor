"""Recover paragraph relationships without changing the indexed quotes or their IDs."""

import re
from collections.abc import Iterable

from .models import Block

_ITEM = re.compile(r"(?:[-‐‑–—•·●▪]|\(?\d{1,3}[.)]|[а-яa-z]\))\s+\S", re.I)
_GRADE = re.compile(r"^(?:уровень (?:убедительности|достоверности)|УУР\b|УДД\b)", re.I)
_COMMENT = re.compile(r"^комментари[ий]\s*[:.–—-]", re.I)
_ADVICE = re.compile(r"\b(?:рекоменду(?:ется|ются)|рекомендован[аоы]?|следует)\b", re.I)


def structural_context(blocks: Iterable[Block]) -> dict[int, tuple[int, ...]]:
    """Each contiguous list or thesis with grade/comment forms one indivisible bundle."""
    result = {}
    group = []
    previous = None
    in_list = False

    def flush():
        if len(group) > 1:
            members = tuple(group)
            for ordinal in members:
                result[ordinal] = members
        group.clear()

    for block in blocks:
        if block.table_id:
            flush()
            previous = None
            continue
        text = block.text.strip()
        adjacent = (
            previous is not None
            and previous.edition == block.edition
            and previous.section == block.section
            and previous.ordinal + 1 == block.ordinal
        )
        before = previous.text.strip() if adjacent else ""
        item = bool(adjacent and _ITEM.match(text) and (before.endswith(":") or in_list))
        grade = bool(adjacent and _GRADE.match(text) and not _COMMENT.match(before))
        comment = bool(adjacent and _COMMENT.match(text) and (_GRADE.match(before) or _ADVICE.search(before)))
        if not (item or grade or comment):
            flush()
        group.append(block.ordinal)
        in_list = item
        previous = block
    flush()
    return result

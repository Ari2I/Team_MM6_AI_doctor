"""Recover paragraph relationships without changing the indexed quotes or their IDs."""

import re
from collections.abc import Iterable

from .models import Block

_ITEM = re.compile(r"(?:[-‐‑–—•·●▪]|\(?\d{1,3}[.)]|[а-яa-z]\))\s+\S", re.I)
_GRADE = re.compile(r"^(?:уровень (?:убедительности|достоверности)|УУР\b|УДД\b)", re.I)
_COMMENT = re.compile(r"^комментари[ий]\s*[:.–—-]", re.I)
_ADVICE = re.compile(r"\b(?:рекоменду(?:ется|ются)|рекомендован[аоы]?|следует)\b", re.I)


_NUMBERED_HEADING = re.compile(r"^(?P<number>\d{1,2}(?:\.\d{1,2})+)\.?\s+[А-ЯЁA-Z]")
_MAJOR_HEADING = re.compile(
    r"^(?P<number>\d{1,2})\.\s+(?:Лечение|Диагностика|Профилактика|Реабилитация|"
    r"Наблюдение|Организация|Дополнительная информация)\b"
)


def heading_number(block: Block) -> tuple[int, ...] | None:
    if block.table_id:
        return None
    text = block.text.strip()
    match = _NUMBERED_HEADING.match(text) or _MAJOR_HEADING.match(text)
    if match and not text.endswith(("!", "?")) and not _ADVICE.search(text):
        return tuple(int(part) for part in match["number"].split("."))
    return None


def _is_heading(block: Block) -> bool:
    return not block.table_id and (bool(block.heading_level) or heading_number(block) is not None)


def heading_context(blocks: Iterable[Block]) -> dict[int, tuple[int, ...]]:
    """Resolve explicit HTML hierarchy and nested numbered headings in source order."""
    result = {}
    html = []
    numbered = []
    previous = None
    for block in blocks:
        if previous is not None and (
            block.edition != previous.edition
            or block.section != previous.section
            or block.ordinal != previous.ordinal + 1
        ):
            html.clear()
            numbered.clear()
        level = block.heading_level if not block.table_id else 0
        number = heading_number(block) if not level else None
        if level:
            numbered.clear()
            while html and html[-1][0] >= level:
                html.pop()
        elif number is not None:
            # Numbered prose can open a sibling of a numbered HTML heading.
            # Compare their paths directly, never with the HTML heading level.
            for index, (_, _, html_number) in enumerate(html):
                if html_number is not None and (
                    len(html_number) >= len(number) or number[: len(html_number)] != html_number
                ):
                    del html[index:]
                    break
            while numbered and (
                len(numbered[-1][0]) >= len(number)
                or number[: len(numbered[-1][0])] != numbered[-1][0]
            ):
                numbered.pop()
        if html or numbered:
            result[block.ordinal] = tuple(ordinal for _, ordinal, _ in html) + tuple(
                ordinal for _, ordinal in numbered
            )
        if level:
            html.append((level, block.ordinal, heading_number(block)))
        elif number is not None:
            numbered.append((number, block.ordinal))
        previous = block
    return result


def same_branch(left: Block, right: Block, headings: dict[int, tuple[int, ...]]) -> bool:
    return (
        left.edition == right.edition
        and left.section == right.section
        and not _is_heading(left)
        and not _is_heading(right)
        and headings.get(left.ordinal, ()) == headings.get(right.ordinal, ())
    )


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
        if block.table_id or _is_heading(block):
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

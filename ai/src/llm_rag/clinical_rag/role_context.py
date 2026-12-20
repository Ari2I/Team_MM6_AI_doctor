"""Assemble the public guideline excerpts for one treatment-role assessment."""

import re
from collections import defaultdict
from collections.abc import Iterable

from .groups import group_pattern, mentions
from .models import Block
from .retriever import Retrieval, _protected
from .structure import _ADVICE, _COMMENT, _GRADE, _ITEM, heading_context, same_branch, structural_context

_THERAPY_SECTION = re.compile(r"\b(?:лечени\w*|терапи\w*|реабилитаци\w*|профилактик\w*)\b", re.I)


def _preceding_advice(
    blocks: tuple[Block, ...], headings: dict[int, tuple[int, ...]]
) -> tuple[dict[int, int], dict[int, tuple[int, ...]]]:
    prior = {}
    introductions = {}
    first = None
    previous = None
    advice = None
    for block in blocks:
        if (
            previous is None
            or previous.ordinal + 1 != block.ordinal
            or previous.table_id
            or block.table_id
            or not same_branch(previous, block, headings)
        ):
            advice = first = None
        content = block.text.lstrip()
        if advice is not None and (_ITEM.match(content) or _COMMENT.match(content)):
            prior[block.ordinal] = advice
        if advice is not None and headings.get(block.ordinal):
            introductions[block.ordinal] = (advice,) if first == advice else (advice, first)
        if (
            not block.table_id
            and _ADVICE.search(content)
            and not (_COMMENT.match(content) or _GRADE.match(content))
        ):
            advice = block.ordinal
            if first is None:
                first = advice
        previous = block
    return prior, introductions


def context_blocks(
    retrieval: Retrieval, blocks: Iterable[Block], *, max_chars: int = 24_000
) -> tuple[tuple[Block, ...], bool]:
    """Return source-ordered excerpts and flag omitted required evidence or context.

    The budget counts source text characters. Each required excerpt and its
    supporting blocks are selected together. Optional search hits and prose
    neighbours can use the space left by direct and group evidence.
    """
    if max_chars < 0:
        raise ValueError("Лимит символов должен быть неотрицательным")
    ordered = tuple(sorted((b for b in blocks if b.edition == retrieval.edition), key=lambda b: b.ordinal))
    by_id = {block.ordinal: block for block in ordered}
    headings = heading_context(ordered)
    structures = structural_context(ordered)
    parent, introductions = _preceding_advice(ordered, headings)
    rows = defaultdict(set)
    for block in ordered:
        if block.table_id and block.row:
            rows[block.table_id, block.row].add(block.ordinal)

    group_patterns = [
        (re.compile(rf"(?<![\w-]){pattern}(?![\w-])", re.I), link)
        for link in retrieval.groups
        if link.term
        and (
            pattern := group_pattern(link.term.casefold())
            if link.kind == "explicit"
            else re.escape(link.term)
        )
    ]
    table_proofs = dict(retrieval.table_proofs)
    hits = {hit.block.ordinal: hit for hit in retrieval.hits if hit.block.edition == retrieval.edition}
    ranks = {ordinal: rank for rank, ordinal in enumerate(hits)}
    direct = {block.ordinal for block in ordered if mentions(block.search_text or block.text, retrieval.inn)}
    direct.update(ordinal for ordinal, hit in hits.items() if hit.reason == "direct")

    def dependencies(ordinal: int) -> set[int]:
        block = by_id[ordinal]
        needed = {
            ordinal,
            *headings.get(ordinal, ()),
            *block.context_ordinals,
            *table_proofs.get(ordinal, ()),
        }
        if block.table_id:
            for cell in rows[block.table_id, block.row]:
                needed.add(cell)
                needed.update(by_id[cell].context_ordinals)
            return needed
        if ordinal in parent:
            needed.add(parent[ordinal])
        if members := structures.get(ordinal):
            needed.add(members[0])
            needed.update(
                p for p in members if _COMMENT.match(by_id[p].text.lstrip()) or _protected(by_id[p])
            )
        for candidate in (ordinal - 1, ordinal + 1):
            neighbour = by_id.get(candidate)
            if (
                neighbour
                and not neighbour.table_id
                and same_branch(block, neighbour, headings)
                and not _ADVICE.search(neighbour.text)
                and _protected(neighbour)
                and not (_ITEM.match(neighbour.text.lstrip()) or _COMMENT.match(neighbour.text.lstrip()))
            ):
                needed.add(candidate)
        return needed

    selected = set()
    remaining = max_chars

    def add(bundle: set[int]) -> bool:
        nonlocal remaining
        missing = bundle - selected
        if not missing <= by_id.keys():
            return False
        cost = sum(len(by_id[ordinal].text) for ordinal in missing)
        if cost > remaining:
            return False
        selected.update(missing)
        remaining -= cost
        return True

    required = []
    optional = []
    for ordinal in direct | hits.keys():
        if ordinal not in by_id:
            continue
        block = by_id[ordinal]
        hit = hits.get(ordinal)
        therapeutic = bool(_THERAPY_SECTION.search(block.section))
        restrictive = _protected(block) or bool(hit and hit.caution)
        priority = (not restrictive, not therapeutic, ranks.get(ordinal, len(hits)), ordinal)
        if ordinal in direct:
            required.append((priority, ordinal, ()))
        elif hit.reason in {"group", "anchor"}:
            links = [link for pattern, link in group_patterns if pattern.search(block.text)]
            proof = tuple(sorted({p for link in links for p in link.proof}))
            if proof and not hit.weak_group and (_ADVICE.search(block.text) or restrictive):
                required.append((priority, ordinal, proof))
            elif hit.reason == "anchor" or links:
                optional.append((priority, ordinal, proof))
        elif hit.reason == "semantic" or (hit.focused and not block.table_id):
            optional.append((priority, ordinal, ()))

    omitted = not direct <= by_id.keys() or (not direct and retrieval.direct_count > 0)
    # Keep direct mentions ahead of derived group hits, even if the group hit has a high search rank.
    for _, ordinal, proof in sorted(
        required, key=lambda candidate: (candidate[1] not in direct, candidate[0])
    ):
        bundle = dependencies(ordinal)
        for source in proof:
            bundle.update(dependencies(source) if source in by_id else {source})
        if not add(bundle):
            omitted = True

    for _, ordinal, proof in sorted(optional):
        bundle = dependencies(ordinal)
        for source in proof:
            bundle.update(dependencies(source) if source in by_id else {source})
        add(bundle)

    for _, ordinal, _ in sorted(required):
        if ordinal not in selected:
            continue
        block = by_id[ordinal]
        if block.table_id:
            continue
        for near in (ordinal - 1, ordinal + 1):
            if (other := by_id.get(near)) and not other.table_id and same_branch(block, other, headings):
                if near not in direct and (not _ADVICE.search(other.text) or near in hits):
                    add(dependencies(near))

    # Unmarked enumeration paragraphs can be separated from their group advice
    # by several sibling paragraphs. Only spend leftover space on this context.
    # Proximity alone never creates a group link or proves that the advice applies.
    for ordinal in sorted(direct & selected):
        item = by_id[ordinal]
        if not headings.get(ordinal) or item.table_id or _ADVICE.search(item.text):
            continue
        # Use the nearest advice and the opening thesis, not the whole subsection.
        for previous in introductions.get(ordinal, ()):
            add(dependencies(previous))

    return tuple(block for block in ordered if block.ordinal in selected), omitted

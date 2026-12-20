"""Conservative compaction of ranked evidence bundles for one edition."""

from collections import defaultdict

from .retriever import Hit


_ORIGINAL_SECTION = "исходный документ"


def _parts(hit: Hit):
    return (hit.block, *hit.related)


def _signature(hit: Hit):
    block = hit.block
    parts = _parts(hit)
    offsets = {part.ordinal - block.ordinal for part in parts}
    if (
        not hit.related
        or hit.reason not in {"direct", "context"}
        or hit.weak_group
        or len(offsets) != len(parts)
        or offsets != set(range(min(offsets), max(offsets) + 1))
        or any(
            part.edition != block.edition
            or part.section != block.section
            or part.table_id
            or part.row
            or part.column
            or part.context_ordinals
            for part in parts
        )
    ):
        return None
    return (
        block.edition,
        hit.reason,
        hit.caution,
        tuple((i - block.ordinal, field, status) for i, field, status in hit.checks),
        tuple((part.ordinal - block.ordinal, part.text, part.context, part.search_text) for part in parts),
    )


def compact_hits(hits: tuple[Hit, ...]) -> tuple[tuple[Hit, ...], dict[int, tuple[int, ...]]]:
    """Keep complete bundles; record original-document ordinals under thematic addresses.

    Cross-address compaction requires a unique thematic match and identical contiguous
    prose context. Exact duplicates at the same address require no alias.
    """
    ranked = tuple(dict.fromkeys(hits))
    if len({part.edition for hit in ranked for part in _parts(hit)}) > 1:
        return ranked, {}
    signatures = [_signature(hit) for hit in ranked]
    protected = {
        ordinal
        for hit, signature in zip(ranked, signatures, strict=True)
        if signature is None
        for part in _parts(hit)
        for ordinal in (part.ordinal, *part.context_ordinals)
    }
    thematic = defaultdict(list)
    originals = []
    for rank, (hit, signature) in enumerate(zip(ranked, signatures, strict=True)):
        if signature is None or any(part.ordinal in protected for part in _parts(hit)):
            continue
        if hit.block.section.strip().casefold() == _ORIGINAL_SECTION:
            originals.append((rank, signature))
        elif hit.block.section.strip():
            thematic[signature].append(rank)

    proposals = {}
    destinations = defaultdict(set)
    for original_rank, signature in originals:
        if len(thematic[signature]) != 1:
            continue
        (canonical_rank,) = thematic[signature]
        pairs = tuple(
            (canonical.ordinal, original.ordinal)
            for canonical, original in zip(
                _parts(ranked[canonical_rank]), _parts(ranked[original_rank]), strict=True
            )
        )
        proposals[original_rank] = canonical_rank, pairs
        for canonical, original in pairs:
            destinations[original].add(canonical)

    positions = dict(enumerate(range(len(ranked))))
    aliases = defaultdict(set)
    for original_rank, (canonical_rank, pairs) in proposals.items():
        if any(len(destinations[original]) != 1 for _, original in pairs):
            continue
        del positions[original_rank]
        positions[canonical_rank] = min(positions[canonical_rank], original_rank)
        for canonical, original in pairs:
            aliases[canonical].add(original)
    retained = tuple(ranked[i] for i in sorted(positions, key=positions.__getitem__))
    return retained, {canonical: tuple(sorted(originals)) for canonical, originals in aliases.items()}

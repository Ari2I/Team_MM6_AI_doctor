"""Single-edition retrieval. Scores order candidates and never establish a category."""

from collections import defaultdict
from dataclasses import dataclass
import re

from llm_rag.embeddings import Embedder
from llm_rag.vector_index import VectorIndex

from .database import ClinicalIndex
from .lsa import LocalLSA
from .groups import find_groups, mentions
from .indexer import PARSER_VERSION, vector_key
from .models import Block, GroupLink

_CAUTION = re.compile(
    r"\b(?:не\s+(?:рекоменд|назнач|следует|примен|показан)|противопоказ|избег|кроме|"
    r"только|огранич|запрещ|исключ|нецелесообраз|неэффектив)",
    re.I,
)


_CONDITION = re.compile(
    r"\b(?:если|при условии|при наличии|при отсутствии|в случае|во время беременности|"
    r"детям|взрослым|младше|старше|до достижения|в возрасте|при непереносимости)\b"
    r"|\b\d+(?:[.,]\d+)?\s*(?:лет|год[а]?|месяц(?:а|ев)?)\b",
    re.I,
)


@dataclass(frozen=True)
class Hit:
    block: Block
    reason: str
    caution: bool
    related: tuple[Block, ...]

    @property
    def optional_semantic(self) -> bool:
        """Only an independent semantic supplement can yield space to evidence."""
        return (
            self.reason == "semantic"
            and not self.caution
            and not any(
                _CAUTION.search(text) or _CONDITION.search(text)
                for b in (self.block, *self.related)
                for text in (b.text, b.context)
            )
        )


@dataclass(frozen=True)
class Retrieval:
    edition: str
    fingerprint: str
    inn: str
    status: str
    direct_count: int = 0
    groups: tuple[GroupLink, ...] = ()
    hits: tuple[Hit, ...] = ()


def _neighbours(block, by_id):
    if block.table_id:
        return list(block.context_ordinals)
    return [
        i
        for i in (block.ordinal - 1, block.ordinal + 1)
        if (other := by_id.get(i)) and not other.table_id and other.section == block.section
    ]


def retrieve(
    index: ClinicalIndex,
    edition: str,
    inn: str,
    embedder: Embedder | LocalLSA | None = None,
    *,
    extra: int = 5,
    dense=None,
    links=(),
) -> Retrieval:
    """Input is one resolved INN and one selected edition. No application data is accepted."""
    if not inn.strip() or not re.search(r"\w", inn) or "+" in inn or "/" in inn or extra < 0:
        raise ValueError("Ожидается одно определённое МНН и неотрицательный лимит")
    fingerprint = index.fingerprint(edition)
    if not fingerprint or not fingerprint.startswith(PARSER_VERSION + ":"):
        return Retrieval(edition, fingerprint or "", inn, "INDEX_UNAVAILABLE")
    if not fingerprint.startswith(PARSER_VERSION + ":eligible:"):
        return Retrieval(edition, fingerprint, inn, "EDITION_EXCLUDED")
    blocks = index.blocks(edition)
    if not blocks or index.fingerprint(edition) != fingerprint:
        return Retrieval(edition, fingerprint, inn, "INDEX_UNAVAILABLE")
    direct = {b.ordinal for b in blocks if mentions(b.search_text or b.text, inn)}
    if not direct:
        return Retrieval(edition, fingerprint, inn, "NO_MENTION")

    groups = tuple(find_groups(blocks, inn))
    by_id = {b.ordinal: b for b in blocks}
    existing = {g.term.casefold() for g in groups}
    groups += tuple(
        GroupLink(term, (i,), "lite")
        for term, i in links
        if i in direct and term and term in by_id[i].text and term.casefold() not in existing
    )
    terms = list(dict.fromkeys([inn, *(g.term for g in groups)]))
    ranks = defaultdict(float)
    lexical = index.search(edition, terms, limit=len(blocks))
    for rank, block in enumerate(lexical, 1):
        ranks[block.ordinal] += 1 / (60 + rank)
    if dense is not None:
        from .dense import similarities

        scores = similarities(dense.materialize(blocks), sorted(direct))
        for rank, i in enumerate(sorted(scores, key=scores.get, reverse=True), 1):
            if scores[i] > 0:
                ranks[i] += 1 / (60 + rank)
    elif embedder is not None:
        vectors = index.vectors(edition, vector_key(embedder))
        if vectors.keys() != by_id.keys():
            return Retrieval(edition, fingerprint, inn, "VECTORS_UNAVAILABLE", len(direct), groups)
        vector_index = VectorIndex([str(i) for i in vectors], list(vectors.values()))
        if isinstance(embedder, LocalLSA):
            seeds = list(dict.fromkeys([*sorted(direct), *(b.ordinal for b in lexical[:5])]))
            query = embedder.centroid(vectors, seeds)
        else:
            query = embedder.embed_query(" ".join(terms))
        scores = vector_index.similarities(query)
        for rank, key in enumerate(sorted(scores, key=scores.get, reverse=True), 1):
            if scores[key] > 0:
                ranks[int(key)] += 1 / (60 + rank)
    if index.fingerprint(edition) != fingerprint:
        return Retrieval(edition, fingerprint, inn, "INDEX_UNAVAILABLE")

    # Retain ALL literal mentions, restrictions and group anchors outside the top-k budget.
    anchors = {i for link in groups for i in link.proof}
    patterns = [(re.compile(r"(?<!\w)" + re.escape(link.term) + r"(?!\w)", re.I), link) for link in groups]
    matched = {}
    for block in blocks:
        links = [g for pattern, g in patterns if pattern.search(block.text) or pattern.search(block.context)]
        if links:
            matched[block.ordinal] = links
    # FTS also finds variants with punctuation or a mention in a table header.
    selected = direct | anchors | set(matched) | {b.ordinal for b in lexical}
    others = (i for i in sorted(ranks, key=lambda i: (-ranks[i], i)) if i not in selected)
    semantic = set()
    for _ in range(extra):
        if (i := next(others, None)) is None:
            break
        selected.add(i)
        if dense is not None:
            semantic.add(i)

    hits = []
    for i in sorted(selected):
        b = by_id[i]
        reason = (
            "direct"
            if i in direct
            else "anchor"
            if i in anchors
            else "group"
            if i in matched
            else "semantic"
            if i in semantic
            else "context"
        )
        related = {p for link in matched.get(i, ()) for p in link.proof}
        if i not in semantic or b.table_id:
            related.update(_neighbours(b, by_id))
        related.discard(i)
        caution = bool(_CAUTION.search(b.text + " " + b.context))
        hits.append(Hit(b, reason, caution, tuple(by_id[p] for p in sorted(related))))
    hits.sort(
        key=lambda hit: (
            not hit.caution,
            hit.reason == "context",
            -ranks[hit.block.ordinal],
            hit.block.ordinal,
        )
    )
    return Retrieval(edition, fingerprint, inn, "CANDIDATES", len(direct), groups, tuple(hits))

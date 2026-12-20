"""Single-edition retrieval. Scores order candidates and never establish a category."""

from collections import defaultdict
from dataclasses import dataclass
import re

from llm_rag.embeddings import Embedder
from llm_rag.vector_index import VectorIndex

from .database import ClinicalIndex
from .lsa import LocalLSA
from .groups import find_groups, group_pattern, mentions
from .indexer import PARSER_VERSION, vector_key
from .models import Block, GroupLink
from .structure import heading_context, same_branch, structural_context
from .table_evidence import reference_row, table_proof

_CAUTION = re.compile(
    r"\b(?:не\s+(?:рекоменд|назнач|следует|примен|показан)|противопоказ|избег|кроме|"
    r"только|огранич|запрещ|исключ|нецелесообраз|неэффектив)",
    re.I,
)


_CONDITION = re.compile(
    r"\b(?:если|при условии|при наличии|при отсутствии|в случае|во время беременности|"
    r"детям|детей|дети|ребенк[ау]|ребёнк[ау]|взросл(?:ые|ых|ым)|младше|старше|"
    r"до достижения|в возрасте|при непереносимости|беременн\w*|стади\w*|осложнени\w*|профилактик\w*)\b"
    r"|\b\d+(?:[.,]\d+)?\s*(?:лет|год[а]?|месяц(?:а|ев)?)\b",
    re.I,
)


def _protected(block: Block) -> bool:
    return any(_CAUTION.search(text) or _CONDITION.search(text) for text in (block.text, block.context))


@dataclass(frozen=True)
class Hit:
    block: Block
    reason: str
    caution: bool
    related: tuple[Block, ...]
    weak_group: bool = False
    # (source ordinal, condition name, local status), never copied into prompts.
    checks: tuple[tuple[int, str, str], ...] = ()

    @property
    def focused(self) -> bool:
        # FTS also finds every dosage cell carrying a matching table header.
        # Its inherited checks belong to that header, not to every dose.
        return (
            self.reason != "context"
            or self.caution
            or any(
                ordinal == self.block.ordinal and status != "confirmed" for ordinal, _, status in self.checks
            )
        )

    @property
    def optional_semantic(self) -> bool:
        """Only an independent semantic supplement can yield space to evidence."""
        return self.reason == "semantic" and self.optional_supplement

    @property
    def optional_supplement(self) -> bool:
        """A search hint without explicit membership can yield space like a dense hit."""
        return (
            (self.reason == "semantic" or (self.reason == "group" and self.weak_group))
            and not self.caution
            and not self.checks
            and not any(_protected(b) for b in (self.block, *self.related))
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
    # Keep every original hit for local audit, including any omitted by the budget.
    aliases: tuple[tuple[int, tuple[int, ...]], ...] = ()
    deferred: tuple[int, ...] = ()
    review_only: bool = False
    headings: tuple[tuple[int, tuple[int, ...]], ...] = ()
    table_proofs: tuple[tuple[int, tuple[int, ...]], ...] = ()
    # Local-only facts. A newly resolved title requires independent proof
    # of the indication before any automatic category can be returned.
    diagnosis_facts: tuple[tuple[str, str], ...] | None = None
    require_direct_proof: bool = False


def _neighbours(block, by_id, headings):
    if block.table_id:
        return list(block.context_ordinals)
    return [
        i
        for i in (block.ordinal - 1, block.ordinal + 1)
        if (other := by_id.get(i)) and not other.table_id and same_branch(block, other, headings)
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
    patterns = []
    for link in groups:
        pattern = group_pattern(link.term.casefold()) if link.kind == "explicit" else re.escape(link.term)
        patterns.append((re.compile(r"(?<![\w-])" + pattern + r"(?![\w-])", re.I), link))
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

    structures = structural_context(blocks)
    headings = heading_context(blocks)
    tables = defaultdict(dict)
    for block in blocks:
        if block.table_id:
            tables[block.table_id][block.ordinal] = block
            tables[block.table_id].update((p, by_id[p]) for p in block.context_ordinals)
    table_bundles = {}
    table_proofs = {}
    for i in sorted(direct):
        block = by_id[i]
        if not block.table_id:
            continue
        table = tables[block.table_id]
        if proof := table_proof(inn, block, table):
            for ordinal in proof:
                member = by_id[ordinal]
                if member.row == block.row and member.table_id == block.table_id:
                    table_bundles[ordinal] = proof
                    if table_proof(inn, member, tables[block.table_id]) == proof:
                        table_proofs[ordinal] = proof
        elif context := reference_row(inn, block, table):
            table_bundles[i] = context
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
        matches = matched.get(i, ())
        weak = reason == "group" and all(link.kind in {"lite", "context"} for link in matches)
        # A literal INN does not depend on inferred group membership. The
        # primary mentions behind those hints are mandatory in their own right.
        related = {p for link in matches if reason != "direct" or link.kind == "explicit" for p in link.proof}
        related.update(table_bundles.get(i, ()))
        if i in structures:
            related.update(structures[i])
            # An unlabelled condition just outside the structure may still
            # qualify it. Do not lose that neighbour when replacing the window.
            for edge in (structures[i][0], structures[i][-1]):
                related.update(
                    p for p in _neighbours(by_id[edge], by_id, headings) if p not in structures and _protected(by_id[p])
                )
        elif i not in semantic or b.table_id:
            related.update(_neighbours(b, by_id, headings))
        # An adjacent comment or a group proof may itself depend on a thesis.
        for ordinal in tuple(related):
            related.update(structures.get(ordinal, ()))
        for ordinal in (i, *related):
            related.update(headings.get(ordinal, ()))
        related.discard(i)
        context = tuple(by_id[p] for p in sorted(related))
        # Priority belongs to the whole bundle. A restriction in the parent
        # clause or proof is as important as one in the matching paragraph.
        caution = any(_CAUTION.search(part.text + " " + part.context) for part in (b, *context))
        hits.append(Hit(b, reason, caution, context, weak))
    hits.sort(
        key=lambda hit: (
            not hit.caution,
            hit.reason == "context",
            -ranks[hit.block.ordinal],
            hit.block.ordinal,
        )
    )
    retained = {part.ordinal for hit in hits for part in (hit.block, *hit.related)}
    return Retrieval(
        edition, fingerprint, inn, "CANDIDATES", len(direct), groups, tuple(hits),
        headings=tuple((ordinal, parents) for ordinal, parents in headings.items() if ordinal in retained),
        table_proofs=tuple(sorted(table_proofs.items())),
    )

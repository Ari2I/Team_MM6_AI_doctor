"""Verify multi-sentence treatment evidence locally, inside one immutable prompt."""

from collections import defaultdict
from dataclasses import replace

from llm_rag.ml2.classifier import Assessment, InvalidModelResponse, _quote_options
from llm_rag.ml2.pro_conditions import check_conditions
from llm_rag.ml2.pro_evidence import Claim, sentence_index

from .age_conditions import assess_age
from .comment_evidence import comment_proofs
from .group_evidence import group_proofs
from .groups import mentions
from .table_evidence import age_label, reference_row, table_proof


# An alternative proof may repair a missing link, never an invalid model contract.
_LINK_FAILURES = {"NO_ACTION", "NO_INN_LINK", "UNVERIFIED_ROLE", "UNLINKED_CLAUSE", "UNVERIFIED_STRUCTURE"}


class PacketEvidence:
    """Resolve source positions to exact sentence IDs, including bridge-scoped fragment IDs."""

    def __init__(self, request, result, fragment_builder):
        self.result = result
        self.request = request
        self.blocks = {b.ordinal: b for h in result.hits for b in (h.block, *h.related)}
        by_address = defaultdict(list)
        for block in self.blocks.values():
            by_address[(block.edition, block.locator, block.text)].append(block)
        self.visible = {}
        self.sentences = sentence_index(request)
        self.refs = {}
        self.positions = {}
        ordinals = {}
        for fragment in request.fragments:
            matches = by_address[fragment.version, fragment.location, fragment.text]
            if len(matches) != 1 or fragment.fragment_id in ordinals:
                raise InvalidModelResponse("Неоднозначный адрес фрагмента пакета.")
            block = matches[0]
            if block.edition != result.edition:
                raise InvalidModelResponse("Пакет содержит другую редакцию.")
            original = fragment_builder(block)
            # The team bridge namespaces only the fragment ID. All public fields
            # must still match the selected edition and the indexed source text.
            if replace(original, fragment_id=fragment.fragment_id) != fragment or block.ordinal in self.visible:
                raise InvalidModelResponse("Фрагмент не совпадает с выбранным снимком.")
            ordinals[fragment.fragment_id] = block.ordinal
            self.visible[block.ordinal] = block
        for ref, citation in self.sentences.items():
            pos = (ordinals[citation.fragment_id], citation.quote)
            self.refs[pos] = ref
            self.positions[ref] = pos

    def _proofs(self, anchor, quote):
        inn = self.result.inn
        if anchor.table_id:
            # Size and constraints of a row come from the full retrieval. A row
            # cannot become admissible by dropping a cell from the prompt.
            row = dict(self.result.table_proofs).get(anchor.ordinal)
            if row and all(i in self.visible for i in row) and table_proof(inn, anchor, self.blocks) == row:
                yield "TABLE", tuple((i, text) for i in row for text in _quote_options(self.blocks[i].text))
            return
        for path in comment_proofs(inn, anchor, quote, self.blocks):
            yield "COMMENT", path
        # A conflicting definition elsewhere in the retrieval must not vanish
        # on packet boundaries. Only complete in-packet paths pass resolve().
        for path in group_proofs(inn, anchor, quote, self.blocks, self.result.groups):
            yield "GROUP", path

    def local_candidates(self, existing):
        """Supplement the offline extractor only. Never invent claims for a model response."""
        seen = {claim["ref"] for claim in existing}
        for ref, (ordinal, text) in self.positions.items():
            block = self.visible[ordinal]
            if ref in seen or not block.section.casefold().startswith("3. лечение"):
                continue
            # Emit one primary claim per bundle. Supplemental sentences remain evidence.
            if block.table_id:
                if not mentions(text, self.result.inn):
                    continue
            elif "рекоменд" not in text.casefold():
                continue
            if not any(path and all(p in self.refs for p in path) for _, path in self._proofs(block, text)):
                continue
            yield dict(
                ref=ref, role="CORE_TREATMENT", action="recommend", category="А",
                purpose="", conditions=[], target_ref=None,
                explanation="В разделе лечения найдено составное основание.",
            )

    def resolve(self, claim: Claim) -> Claim:
        if claim.role != Assessment.CORE_TREATMENT or claim.action != "recommend" or claim.category != "А":
            return claim
        pos = self.positions[claim.ref]
        anchor = self.visible[pos[0]]
        if not claim.grounded and claim.grounding_reason not in _LINK_FAILURES:
            return claim
        if claim.grounded and not anchor.table_id and claim.grounding_reason != "GROUP":
            return claim

        paths = {}
        for kind, path in self._proofs(anchor, pos[1]):
            if pos not in path or len(set(path)) < 2 or not all(p in self.refs for p in path):
                continue
            if not any(mentions(text, self.result.inn) for _, text in path):
                continue
            # Repeated identical proof paths are one observation. Never silently
            # pick the shortest of two distinct paths with different conditions.
            refs = tuple(dict.fromkeys([claim.ref, *(self.refs[p] for p in path)]))
            paths.setdefault(frozenset(refs), (kind, refs))

        if not paths:
            if anchor.table_id:
                row = reference_row(self.result.inn, anchor, self.blocks)
                if row and all(i in self.visible for i in row):
                    context = [c for ref, c in self.sentences.items() if self.positions[ref][0] in row]
                    return replace(
                        claim, grounded=False, grounding_reason="REFERENCE_ROW",
                        citations=tuple(dict.fromkeys([*claim.citations, *context])),
                    )
                return replace(claim, grounded=False, grounding_reason="INCOMPLETE_TABLE")
            if claim.grounded:
                return replace(claim, grounded=False, grounding_reason="NO_INN_LINK")
            return claim
        if len(paths) > 1:
            return replace(claim, grounded=False, grounding_reason="AMBIGUOUS_EVIDENCE")
        kind, refs = next(iter(paths.values()))
        citations = [self.sentences[ref] for ref in refs]
        checks = list(claim.conditions)
        for ref, citation in zip(refs[1:], citations[1:], strict=True):
            block = self.visible[self.positions[ref][0]]
            if kind == "TABLE" and age_label(block):
                continue
            for condition in check_conditions(citation.quote, self.request.context):
                # The local age resolver uses both numeric age and population.
                # A missing age_group alone cannot invalidate a known age.
                if (kind == "TABLE" and condition["field"] == "age_group"
                        and assess_age(citation.quote, self.request.context) is not None):
                    continue
                if condition not in checks:
                    checks.append(condition)
        return replace(
            claim,
            grounded=True,
            grounding_reason=kind,
            proof_refs=refs,
            citations=tuple(dict.fromkeys([*citations, *claim.citations])),
            conditions=tuple(checks),
        )

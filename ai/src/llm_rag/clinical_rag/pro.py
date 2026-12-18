"""Experimental bridge to existing ML-2 Pro prompts and validators.

No transport or credentials here. Only use an approved completion callback and
public, already verified edition metadata. Context stays local to parse_claims.
"""

from dataclasses import replace
from hashlib import sha256
import re

from llm_rag.ml2.classifier import (
    ClassificationRequest,
    ClassificationResult,
    ClassificationStatus,
    EvidenceFragment,
    InvalidModelResponse,
    MAX_QUOTE_CHARS,
    MAX_QUOTE_OPTIONS,
)
from llm_rag.ml2.evidence_selection import EvidenceBundle, EvidenceContextLimit, pack_evidence
from llm_rag.ml2.pro_evidence import merge_claims, parse_claims, pro_prompt

from .retriever import Retrieval


def packets_for(result: Retrieval, title: str, *, focused=False):
    """Preserve selected bundles instead of passing them through the old lexical gate again."""
    if result.status != "CANDIDATES":
        return ()
    if not result.hits or result.direct_count < 1:
        raise ValueError("Нет первичного упоминания МНН")
    url = f"https://cr.minzdrav.gov.ru/preview-cr/{result.edition}"
    source_id = sha256(f"{url}:{result.fingerprint}".encode()).hexdigest()[:24]

    def fragment(block):
        if block.edition != result.edition:
            raise ValueError("Смешаны редакции КР")
        # pro_prompt only indexes the first MAX_QUOTE_OPTIONS non-oversize sentences.
        parts = re.split(r"(?<=[.!?])\s+", block.text.strip())
        if len(parts) > MAX_QUOTE_OPTIONS or any(len(p) > MAX_QUOTE_CHARS for p in parts):
            raise EvidenceContextLimit("Невозможно передать исходную цитату целиком")
        key = sha256(f"{source_id}:{block.ordinal}".encode()).hexdigest()[:24]
        return EvidenceFragment(key, source_id, title, result.edition, url, block.locator, block.text)

    # Pack supersets first within each priority. The packer can then reuse
    # their proofs and comments instead of emitting them in separate packets.
    bundles = []
    for hit in sorted(result.hits, key=lambda h: (not h.caution, -len(h.related), h.block.ordinal)):
        # Skip unflagged lexical context in focused mode. Each selected anchor
        # still carries its own complete local context.
        if focused and hit.reason == "context" and not hit.caution:
            continue
        members = tuple(fragment(b) for b in sorted((hit.block, *hit.related), key=lambda b: b.ordinal))
        bundles.append(EvidenceBundle(members, 0 if hit.caution else 1))
    packets = pack_evidence(
        bundles,
        inn=result.inn,
        diagnosis=title,
        context={},
        max_context_bytes=24000,
        max_fragments=12,
        format_prompt=pro_prompt,
    )
    # Check the final prompts independently of the shared packer.
    locations = {}
    for number, packet in enumerate(packets):
        for fragment in packet:
            locations.setdefault(fragment.fragment_id, set()).add(number)
    for bundle in bundles:
        if not set.intersection(*(locations.get(f.fragment_id, set()) for f in bundle.fragments)):
            raise EvidenceContextLimit("EVIDENCE_BUNDLE_SPLIT")
    return packets


def adaptive_packets(result: Retrieval, title: str, max_packets: int = 4):
    """Fit whole ranked supplements around the complete focused evidence.

    Each trial uses the real prompt formatter, including table headers, group
    proofs and neighbours. Removing a supplement never edits another bundle.
    """
    if result.status != "CANDIDATES":
        return ()
    mandatory = tuple(h for h in result.hits if not h.optional_supplement)
    packets = packets_for(replace(result, hits=mandatory), title, focused=True)
    if not packets or len(packets) > max_packets:
        raise EvidenceContextLimit("MANDATORY_EVIDENCE_EXCEEDS_BUDGET")

    selected = mandatory
    for hit in result.hits:
        if not hit.optional_supplement:
            continue
        trial = (*selected, hit)
        try:
            expanded = packets_for(replace(result, hits=trial), title, focused=True)
        except EvidenceContextLimit:
            continue
        if len(expanded) <= max_packets:
            packets, selected = expanded, trial
    return packets


def evaluate(
    result: Retrieval,
    title: str,
    complete,
    *,
    context=None,
    max_packets: int = 4,
    focused=False,
    prepared=None,
) -> ClassificationResult:
    """Offline replay or caller-supplied guarded Pro. Never infer a letter from retrieval."""
    request = ClassificationRequest("local", "pair", title, result.inn, (), context or {})

    def stop(status, reason):
        return merge_claims(request, [], [(status, reason)])

    if result.status == "NO_MENTION":
        return stop(ClassificationStatus.NO_EVIDENCE, "МНН не найдено в тексте выбранной редакции.")
    if result.status != "CANDIDATES":
        return stop(ClassificationStatus.SOURCE_ERROR, f"Нужна проверка источника: {result.status}")
    try:
        packets = prepared if prepared is not None else packets_for(result, title, focused=focused)
    except EvidenceContextLimit:
        return stop(ClassificationStatus.NEEDS_REVIEW, "Комплект цитат превышает предел контекста.")
    if len(packets) > max_packets:
        return stop(
            ClassificationStatus.NEEDS_REVIEW,
            f"Требуется {len(packets)} пакетов при лимите {max_packets}. Вызовов не было.",
        )
    claims = []
    for packet in packets:
        scoped = replace(request, fragments=packet)
        system, payload = pro_prompt(scoped)
        try:
            response = complete(system, payload)
        except Exception:
            return stop(ClassificationStatus.PROVIDER_ERROR, "Не все пакеты удалось проверить.")
        try:
            claims.extend(parse_claims(scoped, response))
        except InvalidModelResponse:
            return stop(ClassificationStatus.INVALID_RESPONSE, "Ответ не прошёл проверку цитат и схемы.")
    # The historic validator supports ATC prefixes. This MVP requires a direct
    # anchor or explicit membership in this very edition, never just a prefix.
    merged = merge_claims(request, claims, [])
    if merged.proposed_category:
        from .groups import mentions

        for claim in claims:
            if not claim.grounded or not claim.category:
                continue
            if not mentions(claim.citations[0].quote, result.inn):
                evidence = {c.location for c in claim.citations[1:]}
                sources = {h.block.ordinal: h.block.locator for h in result.hits}
                if not any(
                    link.kind == "explicit"
                    and re.search(
                        r"(?<!\w)" + re.escape(link.term) + r"(?!\w)", claim.citations[0].quote, re.I
                    )
                    and all(sources.get(i) in evidence for i in link.proof)
                    for link in result.groups
                ):
                    return replace(
                        merged,
                        status=ClassificationStatus.NEEDS_REVIEW,
                        proposed_category=None,
                        assessment=None,
                        review_reason="Принадлежность к группе требует подтверждения.",
                    )
    return merged

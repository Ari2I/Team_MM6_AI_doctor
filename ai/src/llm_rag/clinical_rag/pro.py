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

from .applicability import local_claims, rank_for_patient
from .compaction import compact_hits
from .compound import PacketEvidence
from .engines import local_extract
from .groups import mentions
from .retriever import Retrieval


def _fragment_builder(result, title):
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

    return fragment


def packets_for(result: Retrieval, title: str, *, focused=False):
    """Preserve selected bundles instead of passing them through the old lexical gate again."""
    if result.status != "CANDIDATES":
        return ()
    if not result.hits or result.direct_count < 1:
        raise ValueError("Нет первичного упоминания МНН")
    fragment = _fragment_builder(result, title)

    # Pack supersets first within each priority. The packer can then reuse
    # their proofs and comments instead of emitting them in separate packets.
    bundles = []
    for hit in sorted(result.hits, key=lambda h: (not h.caution, -len(h.related), h.block.ordinal)):
        # Skip unflagged lexical context in focused mode. Each selected anchor
        # still carries its own complete local context.
        if focused and not hit.focused:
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


def _repack(result, title, hits, limit):
    """Reuse space across priorities, without breaking a bundle or shortening any text."""
    fragment = _fragment_builder(result, title)
    packets = []
    deferred = []
    cache = {}

    def member(block):
        if block not in cache:
            cache[block] = fragment(block)
        return cache[block]

    def fits(candidate):
        if len(candidate) > 12:
            return False
        request = ClassificationRequest("local", "pair", title, result.inn, tuple(candidate.values()), {})
        try:
            return len(pro_prompt(request)[1].encode()) <= 24000
        except ValueError:
            return False

    for hit in hits:
        if not hit.focused:
            continue
        optional = hit.optional_supplement
        if deferred and optional:
            continue
        try:
            bundle = {b.ordinal: member(b) for b in (hit.block, *hit.related)}
        except EvidenceContextLimit:
            if not optional:
                deferred.append(hit.block.ordinal)
            continue
        # Prefer reusing the same headers, group proofs and surrounding paragraphs.
        order = sorted(packets, key=lambda p: (-len(p.keys() & bundle.keys()), -len(p)))
        for packet in order:
            if bundle.keys() <= packet.keys():
                break
            if fits(packet | bundle):
                packet.update(bundle)
                break
        else:
            if len(packets) < limit and fits(bundle):
                packets.append(bundle)
            elif not optional:
                deferred.append(hit.block.ordinal)
    return tuple(tuple(p[i] for i in sorted(p)) for p in packets), tuple(deferred)


def select_packets(result: Retrieval, title: str, facts: dict, max_packets: int = 4, *, manual=False):
    """Return all local evidence plus bounded packets. A partial set is strictly review-only."""
    if max_packets < 1:
        raise ValueError("Ожидается положительный лимит пакетов")
    ranked = rank_for_patient(result, facts)
    ranked = replace(ranked, review_only=ranked.review_only or manual)
    try:
        return ranked, adaptive_packets(ranked, title, max_packets)
    except EvidenceContextLimit:
        pass

    compact, aliases = compact_hits(ranked.hits)
    required = tuple(h for h in compact if not h.optional_supplement)
    extra = tuple(h for h in compact if h.optional_supplement)
    packets, deferred = _repack(ranked, title, (*required, *extra), max_packets)
    if deferred:
        # Large bundles first can remove fragmentation. A partial alternative
        # must never displace the clinically ranked local review set.
        largest = sorted(required, key=lambda hit: -len(hit.related))
        other, missing = _repack(ranked, title, (*largest, *extra), max_packets)
        if not missing:
            packets, deferred = other, ()
    return replace(
        ranked,
        aliases=tuple(aliases.items()),
        deferred=deferred,
        review_only=ranked.review_only or bool(deferred),
    ), packets


def _check_membership(claim, result):
    """A model hint or an ATC prefix alone cannot prove membership in the selected edition."""
    if claim.proof_refs or not claim.grounded or not claim.category:
        return claim
    quote = claim.citations[0].quote
    if mentions(quote, result.inn):
        return claim
    evidence = {c.location for c in claim.citations[1:]}
    sources = {h.block.ordinal: h.block.locator for h in result.hits}
    if any(
        link.kind == "explicit"
        and link.proof
        and re.search(r"(?<!\w)" + re.escape(link.term) + r"(?!\w)", quote, re.I)
        and all(sources.get(i) in evidence for i in link.proof)
        for link in result.groups
    ):
        return claim
    return replace(claim, grounded=False, grounding_reason="NO_INN_LINK")


def evaluate(
    result: Retrieval,
    title: str,
    complete,
    *,
    context=None,
    max_packets: int = 4,
    focused=False,
    prepared=None,
    local_diagnosis=None,
    diagnostics=True,
) -> ClassificationResult:
    """Offline replay or caller-supplied guarded Pro. Never infer a letter from retrieval."""
    request = ClassificationRequest("local", "pair", title, result.inn, (), context or {})

    def stop(status, reason):
        return merge_claims(request, [], [(status, reason)])

    if result.review_only or result.deferred:
        return stop(ClassificationStatus.NEEDS_REVIEW, "Фрагменты подготовлены только для локальной сверки.")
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
    local = dict(request.context)
    if local_diagnosis:
        local["diagnosis"] = local_diagnosis
    claims = []
    build_fragment = _fragment_builder(result, title)
    for packet in packets:
        scoped = replace(request, fragments=packet)
        try:
            proof = PacketEvidence(scoped, result, build_fragment)
        except (InvalidModelResponse, EvidenceContextLimit):
            return stop(ClassificationStatus.SOURCE_ERROR, "Нельзя подтвердить адреса фрагментов в снимке.")
        system, payload = pro_prompt(scoped)
        try:
            response = complete(system, payload)
        except Exception:
            return stop(ClassificationStatus.PROVIDER_ERROR, "Не все пакеты удалось проверить.")
        try:
            if complete is local_extract:
                response["claims"].extend(proof.local_candidates(response["claims"]))
            parsed = parse_claims(scoped, response, clinical=True)
            checked = (_check_membership(proof.resolve(claim), result) for claim in parsed)
            claims.extend(local_claims(checked, packet, result, local))
        except InvalidModelResponse:
            return stop(ClassificationStatus.INVALID_RESPONSE, "Ответ не прошёл проверку цитат и схемы.")
    merged = merge_claims(request, claims, [])
    if result.require_direct_proof or result.diagnosis_facts is not None:
        from ..clinical_decision.direct import adjudicate

        merged = adjudicate(request, result, claims, merged)
    if diagnostics:
        # The integration bridge uses a closed external schema. The standalone
        # report also records why the role passed or failed, independently of facts.
        grounds = tuple(
            dict(
                ground,
                grounding_reason=claim.grounding_reason,
                proof=[
                    dict(ref=ref, fragment_id=c.fragment_id, version=c.version, location=c.location, quote=c.quote)
                    for ref, c in zip(claim.proof_refs, claim.citations)
                ],
            )
            for ground, claim in zip(merged.grounds, claims, strict=True)
        )
        return replace(merged, grounds=grounds)
    return merged

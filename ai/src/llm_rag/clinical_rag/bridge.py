"""Read one immutable generation for the entire team request."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import re
from time import monotonic
from types import SimpleNamespace
from functools import lru_cache

from llm_rag.evidence_snapshot import EvidenceDocument, EvidenceSnapshot
from llm_rag.ml2.classifier import ClassificationStatus
from llm_rag.ml2.evidence_selection import EvidenceContextLimit
from llm_rag.ml2.registry import RegistryIndex
from .application import MESSAGES, catalog, choose, facts
from .applicability import review_conditions
from .diagnosis import coding_aliases, match_title
from .diagnosis_context import parse_diagnosis
from .diagnosis_review import review_candidate
from .database import ClinicalIndex
from .dense import Dense
from .indexer import PARSER_VERSION
from .pro import evaluate, select_packets
from .retriever import retrieve
from .sync import current


def classify(prepared, base, complete, context):
    result, title, packets = prepared
    c = base.classification
    # An applicable rule, conflicting rules and missing rule conditions
    # are all terminal. Only the empty-fragment fallback needs Pro.
    if base.rule_applied or c.inn != result.inn or c.status != ClassificationStatus.NO_EVIDENCE:
        return base
    value = evaluate(
        result, title, complete, context=context, prepared=packets,
        local_diagnosis=c.diagnosis, diagnostics=False,
    )
    return replace(
        base,
        classification=replace(
            value,
            request_id=c.request_id,
            item_id=c.item_id,
            diagnosis=c.diagnosis,
            registry_citations=c.registry_citations,
            candidate_mnns=c.candidate_mnns,
        ),
    )


def _review_action(result):
    message = MESSAGES["NEEDS_REVIEW"]
    if result.status == "NO_MENTION":
        return f"{message} {MESSAGES['NO_MENTION']}"
    if result.deferred:
        message = (
            MESSAGES["REVIEW_LIMIT"] + f" Вне подборки обязательных комплектов — {len(result.deferred)}."
        )
    message += review_conditions(result)
    direct = [hit.block for hit in result.hits if hit.reason == "direct"]
    locations = ", ".join(block.locator for block in direct[:3])
    return f"{message} Упоминания МНН в КР {result.edition} для сверки: {locations}."


def prepare(request, registry, deadline, links, aliases, root, cfg):
    return prepare_snapshot(request, registry, deadline, links, aliases, root, cfg, current(root, cfg))


def prepare_snapshot(
    request, registry, deadline, links, aliases, root, cfg, snapshot, *, with_vectors=True, with_lite=True
):
    """Select evidence from a checked snapshot. No client or network access here."""
    folder, state = snapshot
    if not (root / "dense.sqlite").is_file():
        raise ValueError("Missing vector store")
    if state["registry"] != registry.version:
        raise ValueError("Registry changed")
    editions = catalog(folder)
    edges = json.loads((folder / "links.json").read_bytes())
    index = RegistryIndex(registry)
    diagnoses = {d.diagnosis_id: d for d in request.diagnoses}
    purchases = {p.item_id: p for p in request.purchases}
    actions = {}
    issues, documents, prepared, cache = {}, {}, {}, {}
    titles = set()
    with (
        ClinicalIndex(folder / "index.sqlite", readonly=True) as db,
        closing(Dense(root / "dense.sqlite", cfg, readonly=True)) as dense,
    ):

        @lru_cache(maxsize=None)
        def local_names(key):
            return tuple(coding_aliases(db.blocks(key), editions[key]))

        if dense.version != state["model"]:
            raise ValueError("Embedding version changed")
        for link in links:
            key = link.item_id, link.diagnosis_id
            if monotonic() >= deadline:
                break
            d = diagnoses[link.diagnosis_id]
            p = purchases[link.item_id]
            e, error = choose(d, editions)
            if error:
                actions[key] = MESSAGES[error]
                if error == "EDITION_MISSING" and d.recommendation_edition:
                    requested = re.fullmatch(r"([0-9]+)_[0-9]+", d.recommendation_edition)
                    if requested:
                        actions[key] += f" Запрошена редакция {requested[0]}."
                        unpinned = d.model_copy(update={"recommendation_edition": None})
                        confirmed, review = [], []
                        for candidate in sorted(editions.values(), key=lambda edition: edition.key):
                            if not re.fullmatch(rf"{requested[1]}_[0-9]+", candidate.key):
                                continue
                            alternative, problem = choose(unpinned, {candidate.key: candidate})
                            if problem:
                                continue
                            if match_title(unpinned, alternative, aliases) or match_title(
                                unpinned, alternative, local_names(alternative.key)
                            ):
                                confirmed.append(alternative.key)
                            else:
                                review.append(alternative.key)
                        if confirmed:
                            actions[key] += f" Название подтверждено для редакций {', '.join(confirmed)}."
                        if review:
                            actions[key] += f" Сверьте название вручную для редакций {', '.join(review)}."
                        if confirmed or review:
                            actions[key] += " Автозамена отключена."
                issues[key] = (
                    "DIAGNOSIS_MISMATCH"
                    if error == "ICD_MISMATCH"
                    else "NEEDS_CONTEXT"
                    if error in ("AGE_MISSING", "ICD_MISSING")
                    else "NEEDS_REVIEW"
                )
                continue
            title = match_title(d, e, aliases) or match_title(d, e, local_names(e.key))
            manual = not title
            if manual:
                names = (*aliases, *local_names(e.key))
                parsed = parse_diagnosis(d, e, names)
                if not parsed and not review_candidate(d, e, names):
                    actions[key] = MESSAGES["DIAGNOSIS_MISMATCH"]
                    issues[key] = "DIAGNOSIS_MISMATCH"
                    continue
                title = parsed.title if parsed else e.title
            else:
                titles.add(title)
            inn = index.resolve(p.name, p.dosage or "").mnn
            if not inn or "+" in inn or "/" in inn:
                continue
            local = facts(d)
            identity = e.key, inn, d.name, d.icd10, d.recommendation_edition, tuple(sorted(local.items()))
            if identity in cache:
                prepared[key] = cache[identity]
                if prepared[key][0].review_only:
                    issues[key] = "NEEDS_REVIEW"
                    actions[key] = _review_action(prepared[key][0])
                continue
            try:
                result = retrieve(
                    db,
                    e.key,
                    inn,
                    dense=dense if with_vectors else None,
                    extra=2 if with_vectors else 0,
                    links=edges[e.key].get(inn.casefold().replace("ё", "е"), []) if with_lite else (),
                )
                if result.fingerprint != f"{PARSER_VERSION}:eligible:{e.digest}" or result.status not in (
                    "CANDIDATES",
                    "NO_MENTION",
                ):
                    raise ValueError("Invalid retrieval")
                result, packets = select_packets(result, title, local, manual=manual)
                required = {"icd10": d.icd10}
                if d.recommendation_edition:
                    required["recommendation_edition"] = e.key
                if e.population in {"Дети", "Взрослые"}:
                    required["age_group"] = e.population

                # Keep disjoint citation IDs for distinct local contexts. No part of
                # the user's diagnosis, even a digest, goes into the public prompt.
                def scoped(f, namespace=len(cache)):
                    return replace(
                        f, fragment_id=sha256(f"{namespace}/{f.fragment_id}".encode()).hexdigest()[:24]
                    )

                packets = tuple(tuple(scoped(f) for f in packet) for packet in packets)
                for packet in packets:
                    for f in packet:
                        documents[f.fragment_id] = EvidenceDocument(
                            **vars(f),
                            diagnosis=d.name,
                            inn=inn,
                            required_context=required,
                            retrieved_at=state["retrieved_at"],
                        )
                cache[identity] = prepared[key] = (result, title, packets)
                if result.review_only:
                    issues[key] = "NEEDS_REVIEW"
                    actions[key] = _review_action(result)
            except EvidenceContextLimit:
                issues[key] = "CONTEXT_LIMIT"
            except (ValueError, KeyError, TypeError):
                issues[key] = "SOURCE_ERROR"
        meta = SimpleNamespace(model_id=dense.model_id, revision=dense.revision, dimension=dense.dimension)
    snapshot = EvidenceSnapshot(
        snapshot_version="clinical-" + state["generation"],
        documents=[documents[k] for k in sorted(documents)],
    )
    return snapshot, issues, titles, prepared, meta, actions

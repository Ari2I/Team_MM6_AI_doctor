"""Read one immutable generation for the entire team request."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from time import monotonic
from types import SimpleNamespace
from llm_rag.corpus import normalize
from llm_rag.evidence_snapshot import EvidenceDocument, EvidenceSnapshot
from llm_rag.ml2.evidence_selection import EvidenceContextLimit
from llm_rag.ml2.registry import RegistryIndex
from .application import catalog, choose
from .database import ClinicalIndex
from .dense import Dense
from .indexer import PARSER_VERSION
from .pro import evaluate, packets_for
from .retriever import retrieve
from .sync import current


def classify(prepared, base, complete, context):
    result, title, packets = prepared
    c = base.classification
    if base.rule_applied or c.inn != result.inn:
        return base
    value = evaluate(result, title, complete, context=context, prepared=packets)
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


def prepare(request, registry, deadline, links, aliases, root, cfg):
    folder, state = current(root, cfg)
    if not (root / "dense.sqlite").is_file():
        raise ValueError("Missing vector store")
    if state["registry"] != registry.version:
        raise ValueError("Registry changed")
    editions = catalog(folder)
    edges = json.loads((folder / "links.json").read_bytes())
    index = RegistryIndex(registry)
    diagnoses = {d.diagnosis_id: d for d in request.diagnoses}
    purchases = {p.item_id: p for p in request.purchases}
    names = {(a.icd10, a.edition, normalize(a.name)): a.name for a in aliases}
    issues, documents, prepared, cache = {}, {}, {}, {}
    titles = set()
    with ClinicalIndex(folder / "index.sqlite") as db, closing(Dense(root / "dense.sqlite", cfg)) as dense:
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
                issues[key] = (
                    "DIAGNOSIS_MISMATCH"
                    if error == "ICD_MISMATCH"
                    else "NEEDS_CONTEXT"
                    if error in ("AGE_MISSING", "ICD_MISSING")
                    else "NEEDS_REVIEW"
                )
                continue
            title = (
                e.title
                if normalize(d.name) == normalize(e.title)
                else names.get((d.icd10, e.key, normalize(d.name)))
            )
            if not title:
                issues[key] = "DIAGNOSIS_MISMATCH"
                continue
            titles.add(title)
            inn = index.resolve(p.name, p.dosage or "").mnn
            if not inn or "+" in inn or "/" in inn:
                continue
            identity = e.key, inn, d.name, d.icd10, d.recommendation_edition
            if identity in cache:
                prepared[key] = cache[identity]
                continue
            try:
                result = retrieve(
                    db,
                    e.key,
                    inn,
                    dense=dense,
                    extra=2,
                    links=edges[e.key].get(inn.casefold().replace("ё", "е"), []),
                )
                if result.fingerprint != f"{PARSER_VERSION}:eligible:{e.digest}" or result.status not in (
                    "CANDIDATES",
                    "NO_MENTION",
                ):
                    raise ValueError("Invalid retrieval")
                packets = packets_for(result, title, focused=True)
                if len(packets) > 4:
                    raise EvidenceContextLimit("Too many packets")
                required = {"icd10": d.icd10}
                if d.recommendation_edition:
                    required["recommendation_edition"] = e.key
                if e.population in {"Дети", "Взрослые"}:
                    required["age_group"] = e.population

                def scoped(f, identity=identity):
                    return replace(
                        f, fragment_id=sha256(repr((identity, f.fragment_id)).encode()).hexdigest()[:24]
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
            except EvidenceContextLimit:
                issues[key] = "CONTEXT_LIMIT"
            except (ValueError, KeyError, TypeError):
                issues[key] = "SOURCE_ERROR"
        meta = SimpleNamespace(model_id=dense.model_id, revision=dense.revision, dimension=dense.dimension)
    snapshot = EvidenceSnapshot(
        snapshot_version="clinical-" + state["generation"],
        documents=[documents[k] for k in sorted(documents)],
    )
    return snapshot, issues, titles, prepared, meta

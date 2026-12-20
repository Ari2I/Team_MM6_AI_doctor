"""Replay annotated workbooks against an existing index. No model calls or downloads."""

import argparse
from collections import Counter
import json
from pathlib import Path
from time import time

from llm_rag.integration_excel import read_integration_card
from llm_rag.ml2.registry import RegistrySnapshot
from llm_rag.network_policy import NetworkPolicy
from .bridge import prepare_snapshot
from .sync import age_limit, config, current, paths


def _norm(text):
    return "".join(text.casefold().split()).replace("ё", "е")


def _reference_paragraphs(excerpt):
    paragraphs = tuple(
        (_norm(p["text"]), _norm(p.get("locator") or "")) for p in excerpt["official"]["paragraphs"]
    )
    if not paragraphs or not all(text for text, _ in paragraphs):
        raise ValueError("Missing official reference paragraph")
    return paragraphs


def covered(excerpt, packets):
    """Match complete official paragraphs across all packets."""
    paragraphs = _reference_paragraphs(excerpt)
    texts = [_norm(f.text) for packet in packets for f in packet if f.version == excerpt["edition"]]
    return all(any(part in text for text in texts) for part, _ in paragraphs)


def covered_in_one_packet(excerpt, packets):
    """Match all official paragraphs and available locators in a single packet."""
    paragraphs = _reference_paragraphs(excerpt)
    for packet in packets:
        fragments = [
            (_norm(f.text), _norm(getattr(f, "location", "") or ""))
            for f in packet
            if f.version == excerpt["edition"]
        ]
        if _contains(paragraphs, fragments):
            return True
    return False


def _contains(paragraphs, fragments):
    return all(
        any(part in text and (not locator or locator == location) for text, location in fragments)
        for part, locator in paragraphs
    )


def covered_locally(excerpt, hits):
    """Match one full local bundle, including material withheld from Pro."""
    paragraphs = _reference_paragraphs(excerpt)
    return any(
        _contains(
            paragraphs,
            [
                (_norm(b.text), _norm(b.locator))
                for b in (h.block, *h.related)
                if b.edition == excerpt["edition"]
            ],
        )
        for h in hits
    )


def replay(cards, gold, root, cfg, registry, *, archived=False, compare=False):
    # Pin a single generation even if the updater publishes during the replay.
    snapshot = current(root, cfg, allow_expired=archived)
    if not compare:
        return _measure(cards, gold, root, cfg, registry, snapshot)
    cards = tuple(cards)
    variants = {"fts": (False, False), "fts_lite": (False, True), "hybrid": (True, True)}
    return {
        method: _measure(cards, gold, root, cfg, registry, snapshot, with_vectors=vectors, with_lite=lite)
        for method, (vectors, lite) in variants.items()
    }


def _measure(cards, gold, root, cfg, registry, snapshot, *, with_vectors=True, with_lite=True):
    _, state = snapshot
    policy = NetworkPolicy.load(cfg["RAG_NETWORK_TERMS"]) if cfg.get("RAG_NETWORK_TERMS") else NetworkPolicy()
    reference = {}
    for row in gold["links"]:
        key = (row["request_id"], row["item_id"], row["diagnosis_id"])
        if key in reference:
            raise ValueError("Duplicate reference pair")
        reference[key] = row
    outcomes = Counter()
    counts = Counter(
        pairs=0,
        packets=0,
        with_expected_category=0,
        ready_with_expected_category=0,
        ready_with_manual_review=0,
        overflow_review=0,
        deferred_bundles=0,
        aliased_fragments=0,
        intact_ready=0,
        intact_manual=0,
        intact_local_bundles=0,
        packets_for_review=0,
        excerpts=0,
        available=0,
        delivered=0,
        intact_delivered=0,
        positive_available=0,
        positive_delivered=0,
        positive_intact_delivered=0,
    )
    seen = set()
    for request in cards:
        _, issues, _, prepared, _, _ = prepare_snapshot(
            request,
            registry,
            float("inf"),
            request.links,
            policy.diagnosis_aliases,
            root,
            cfg,
            snapshot,
            with_vectors=with_vectors,
            with_lite=with_lite,
        )
        for link in request.links:
            pair = (link.item_id, link.diagnosis_id)
            key = (request.request_id, *pair)
            if key in seen or key not in reference:
                raise ValueError("Duplicate or unknown input pair")
            seen.add(key)
            row = reference[key]
            counts["pairs"] += 1
            issue = issues.get(pair)
            packets = ()
            hits = ()
            if pair in prepared:
                result, _, packets = prepared[pair]
                hits = getattr(result, "hits", ())
                deferred = getattr(result, "deferred", ())
                counts["overflow_review"] += bool(deferred)
                counts["deferred_bundles"] += len(deferred)
                counts["aliased_fragments"] += sum(len(ids) for _, ids in getattr(result, "aliases", ()))
                status = "READY" if packets else result.status
                if deferred or getattr(result, "review_only", False):
                    status = "NEEDS_REVIEW"
            else:
                status = issue or "INN_UNRESOLVED"
            if issue == "NEEDS_REVIEW":
                status = issue
            counts["packets"] += len(packets)
            if status == "NEEDS_REVIEW":
                counts["packets_for_review"] += len(packets)
            counts["ready_with_manual_review"] += bool(packets) and status == "NEEDS_REVIEW"
            outcomes[status] += 1
            if row["expected_category"]:
                counts["with_expected_category"] += 1
                counts["ready_with_expected_category"] += bool(packets) and status == "READY"
            for excerpt in row["excerpts"]:
                counts["excerpts"] += 1
                if excerpt["edition"] != excerpt["official"]["edition"]:
                    raise ValueError("Reference edition mismatch")
                if excerpt["edition"] not in state["counts"]:
                    continue
                counts["available"] += 1
                counts["intact_local_bundles"] += covered_locally(excerpt, hits)
                found = covered(excerpt, packets)
                intact = found and covered_in_one_packet(excerpt, packets)
                counts["delivered"] += found
                counts["intact_delivered"] += intact
                if intact:
                    counts["intact_manual" if status == "NEEDS_REVIEW" else "intact_ready"] += 1
                if excerpt["id"] in row["supporting_ids"]:
                    counts["positive_available"] += 1
                    counts["positive_delivered"] += found
                    counts["positive_intact_delivered"] += intact
    if not seen or seen != set(reference):
        raise ValueError("The reference set must match the input pairs")
    return dict(
        generation=state["generation"],
        expired=time() - state["checked"] >= age_limit(cfg),
        outcomes=dict(outcomes),
        **counts,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cards", type=Path, required=True, help="Directory containing the XLSX cards")
    parser.add_argument(
        "--gold", type=Path, required=True, help="Local reference JSON with official paragraphs"
    )
    parser.add_argument(
        "--archived", action="store_true", help="Allow expired snapshot for offline metrics only"
    )
    parser.add_argument(
        "--compare", action="store_true", help="Compare FTS with structural rules, FTS + Lite and full hybrid"
    )
    args = parser.parse_args()
    base, cfg = config()
    root, path = paths(base, cfg)
    cards = (
        read_integration_card(f) for f in sorted(args.cards.rglob("*.xlsx")) if not f.name.startswith("~$")
    )
    result = replay(
        cards,
        json.loads(args.gold.read_bytes()),
        root,
        cfg,
        RegistrySnapshot.load(path),
        archived=args.archived,
        compare=args.compare,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

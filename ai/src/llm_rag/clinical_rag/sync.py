"""Build a complete generation off the request path and atomically switch readers."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256, file_digest
import json
import os
from math import isfinite
from pathlib import Path
import tempfile
from time import sleep, time
from uuid import uuid4

from llm_rag.file_lock import exclusive_file_lock
from llm_rag.ml2.registry import RegistrySnapshot
from llm_rag.paths import source_root
from .application import catalog
from .database import ClinicalIndex
from .dense import Dense
from .engines import settings
from .indexer import prepare, PARSER_VERSION
from .lite import Lite, lexicon, PROMPT
from .sources import scope, download


def config():
    base = source_root() or Path.cwd()
    cfg = {**settings(base.parent), **settings(base)}
    return base, cfg


def paths(base, cfg):
    return (
        base / (cfg.get("RAG_CLINICAL_DIR") or ".local/clinical-rag/managed"),
        base / (cfg.get("RAG_CLINICAL_REGISTRY") or "../.local/official-inputs/grls/registry.json"),
    )


def signature(cfg):
    return [
        PARSER_VERSION,
        scope(cfg),
        cfg.get("RAG_LITE_MODEL") or "GigaChat-2",
        sha256(PROMPT.encode()).hexdigest(),
        *[cfg.get("GIGACHAT_EMBEDDING_" + k) or None for k in ("MODEL", "DIMENSION", "REVISION")],
    ]


def age_limit(cfg):
    hours = float(cfg.get("RAG_CLINICAL_HOURS") or 24)
    if not 0.01 <= hours <= 720:
        raise ValueError("Invalid RAG_CLINICAL_HOURS")
    return hours * 3600


def file_checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def current(root, cfg, *, allow_expired=False):
    state = json.loads((root / "current.json").read_bytes())
    age = time() - state["checked"]
    if not isfinite(age) or age < 0:
        raise ValueError("Invalid snapshot timestamp")
    if (age >= age_limit(cfg) and not allow_expired) or state["config"] != signature(cfg):
        raise ValueError("Clinical index refresh required")
    generation = state["generation"]
    if len(generation) != 32 or not all(c in "0123456789abcdef" for c in generation):
        raise ValueError("Invalid generation")
    folder = root / generation
    for name in ("index.sqlite", "links.json", "manifest.json"):
        if file_checksum(folder / name) != state["checksums"][name]:
            raise ValueError("Damaged snapshot")
    return folder, state


def build(root, folder, cfg, registry):
    editions = catalog(folder)
    names = lexicon(registry)
    edges = {}
    counts = {}
    with (
        ClinicalIndex(folder / "index.sqlite") as db,
        closing(Dense(root / "dense.sqlite", cfg)) as dense,
        closing(Lite(root / "lite.sqlite", cfg)) as lite,
    ):
        for key, e in editions.items():
            if not e.active:
                raise ValueError("Inactive edition")
            prepared = prepare(db, e.path, expected_sha256=e.digest)
            if not prepared["eligible"]:
                edges[key] = {}
                counts[key] = [0, 0]
                continue
            blocks = db.blocks(key)
            dense.warm(blocks)
            dense.materialize(blocks)
            edges[key], _ = lite.extract(blocks, names, e.title)
            counts[key] = [len(blocks), sum(map(len, edges[key].values()))]
    (folder / "links.json").write_text(json.dumps(edges, ensure_ascii=False), encoding="utf-8")
    return dict(
        checked=time(),
        retrieved_at=datetime.now(timezone.utc).isoformat(),
        config=signature(cfg),
        registry=registry.version,
        counts=counts,
        model=dense.version,
        embedding_calls=dense.calls,
        embedding_tokens=dense.tokens,
        lite_calls=lite.calls,
        lite_skipped=lite.skipped,
        lite_skip_reasons=lite.skip_reasons,
        lite_tokens=lite.tokens,
        lite_calls_without_usage=lite.unmetered,
        checksums={
            name: file_checksum(folder / name) for name in ("index.sqlite", "links.json", "manifest.json")
        },
    )


def publish(root, folder, state):
    generation = uuid4().hex
    target = root / generation
    folder.rename(target)
    state["generation"] = generation
    return switch(root, target, state)


def switch(root, target, state):
    generation = state["generation"]
    tmp = root / (generation + ".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, root / "current.json")
    return target, state


def refresh(root, cfg, registry, force=False):
    with exclusive_file_lock(root / "update.lock", timeout=10):
        if not force:
            try:
                folder, state = current(root, cfg)
                catalog(folder)
                if state["registry"] == registry.version and (root / "dense.sqlite").is_file():
                    return folder, state
            except (OSError, ValueError, KeyError):
                pass
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder = Path(tmp) / "stage"
            folder.mkdir()
            download(folder, scope(cfg))
            state = build(root, folder, cfg, registry)
            try:
                prior, old = current(root, cfg, allow_expired=True)
                catalog(prior)
            except (OSError, ValueError, KeyError):
                pass
            else:
                if old["checksums"] == state["checksums"] and old["registry"] == registry.version:
                    state["generation"] = old["generation"]
                    return switch(root, prior, state)
            return publish(root, folder, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    while True:
        base, cfg = config()
        root, registry = paths(base, cfg)
        try:
            folder, state = refresh(root, cfg, RegistrySnapshot.load(registry), args.force)
            print(
                folder, json.dumps(state["counts"]), "Lite skipped:", len(state["lite_skipped"]), flush=True
            )
            # Start early so readers retain a valid generation while the next one builds.
            ttl = age_limit(cfg)
            delay = max(1, state["checked"] + ttl - min(900, ttl / 10) - time())
            args.force = True
        except Exception as error:
            if not args.watch:
                raise
            print("Refresh failed:", type(error).__name__, flush=True)
            delay = min(300, age_limit(cfg))
        if not args.watch:
            break
        sleep(delay)


if __name__ == "__main__":
    main()

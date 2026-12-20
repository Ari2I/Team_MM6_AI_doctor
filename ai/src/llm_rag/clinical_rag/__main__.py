"""Local-only command line. No credentials, uploads or inference calls."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from .database import ClinicalIndex
from .lsa import LocalLSA
from .indexer import LocalTrigrams, prepare
from .retriever import retrieve


def build(index, folder, embedder):
    sources = sorted(folder.glob("*.raw.json"))
    if not sources:
        raise ValueError("В папке нет файлов *.raw.json")
    manifest = folder / "manifest.json"
    hashes = {}
    if manifest.is_file():
        hashes = {
            row["edition"]: row["source_sha256"]
            for row in json.loads(manifest.read_text(encoding="utf-8-sig"))
            if "edition" in row
        }
    for path in sources:
        key = path.name.removesuffix(".raw.json")
        if manifest.is_file() and key not in hashes:
            raise ValueError(f"{key} отсутствует в manifest.json")
        yield prepare(index, path, embedder, expected_sha256=hashes.get(key))


def main():
    parser = argparse.ArgumentParser(description="Поиск по одной сохранённой редакции КР")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument(
        "--mode",
        choices=["fts", "trigrams", "lsa"],
        default="trigrams",
        help="lsa требует NumPy, все режимы работают без сети",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("build").add_argument("folder", type=Path)
    query = actions.add_parser("search")
    query.add_argument("edition")
    query.add_argument("inn")
    query.add_argument("--limit", type=int, default=5, help="Сколько совпадений показать в консоли")
    args = parser.parse_args()
    embedder = {"fts": None, "trigrams": LocalTrigrams(), "lsa": LocalLSA()}[args.mode]
    try:
        if args.action == "build":
            args.db.parent.mkdir(exist_ok=True, parents=True)
            with ClinicalIndex(args.db) as index:
                for summary in build(index, args.folder, embedder):
                    print(json.dumps(summary, ensure_ascii=False))
            return
        if not args.db.is_file() or args.limit < 0:
            parser.error("Нужна существующая база и неотрицательный --limit")
        with ClinicalIndex(args.db) as index:
            result = retrieve(index, args.edition, args.inn, embedder)
        data = dict(
            edition=result.edition,
            fingerprint=result.fingerprint,
            inn=result.inn,
            status=result.status,
            direct_count=result.direct_count,
            groups=[asdict(g) for g in result.groups],
            total_hits=len(result.hits),
            hits=[asdict(h) for h in result.hits[: args.limit]],
            category=None,
        )
        print(json.dumps(data, ensure_ascii=False, indent=2))
    except (ImportError, OSError, sqlite3.Error, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

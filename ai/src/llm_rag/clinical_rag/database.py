"""Persistent source blocks and retrieval caches keyed by edition."""

import json
import sqlite3
from pathlib import Path

from .models import Block

_BLOCK_FIELDS = "edition, ordinal, section, locator, text, table_id, row, column, context"


def _read_block(row):
    *fields, ordinals, search_text, heading_level = row
    return Block(
        *fields, tuple(json.loads(ordinals or "[]")), search_text if search_text != fields[4] else "", heading_level
    )


class ClinicalIndex:
    def __init__(self, path: str | Path, *, readonly=False):
        if readonly:
            self._db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
            self._has_headings = bool(self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='block_headings'"
            ).fetchone())
            return
        self._db = sqlite3.connect(path)
        try:
            self._db.executescript("""
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS editions (
                    edition TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS blocks (
                    id INTEGER PRIMARY KEY,
                    edition TEXT NOT NULL REFERENCES editions(edition),
                    ordinal INTEGER NOT NULL,
                    section TEXT NOT NULL,
                    locator TEXT NOT NULL,
                    text TEXT NOT NULL,
                    table_id TEXT NOT NULL,
                    row INTEGER NOT NULL,
                    column INTEGER NOT NULL,
                    context TEXT NOT NULL,
                    UNIQUE (edition, ordinal)
                );
                CREATE TABLE IF NOT EXISTS context_refs (
                    block_id INTEGER PRIMARY KEY REFERENCES blocks(id) ON DELETE CASCADE,
                    ordinals TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS block_headings (
                    block_id INTEGER PRIMARY KEY REFERENCES blocks(id) ON DELETE CASCADE,
                    level INTEGER NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS block_search USING fts5(text, context);
                CREATE TABLE IF NOT EXISTS vector_sets (
                    edition TEXT NOT NULL REFERENCES editions(edition),
                    model TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (edition, model)
                );
            """)
            self._has_headings = True
        except Exception:
            self.close()
            raise

    def __enter__(self) -> "ClinicalIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def fingerprint(self, edition: str) -> str | None:
        row = self._db.execute("SELECT fingerprint FROM editions WHERE edition = ?", (edition,)).fetchone()
        return row[0] if row else None

    def replace(self, edition: str, fingerprint: str, blocks: list[Block]) -> None:
        if not blocks or any(block.edition != edition for block in blocks):
            raise ValueError("Replacement requires blocks from the selected edition")
        if len({block.ordinal for block in blocks}) != len(blocks):
            raise ValueError("Block ordinals must be unique within an edition")
        self._replace(edition, fingerprint, blocks)

    def exclude(self, edition: str, fingerprint: str) -> None:
        self._replace(edition, fingerprint, [])

    def _replace(self, edition: str, fingerprint: str, blocks: list[Block]) -> None:
        values = [
            (
                block.edition,
                block.ordinal,
                block.section,
                block.locator,
                block.text,
                block.table_id,
                block.row,
                block.column,
                block.context,
            )
            for block in blocks
        ]
        with self._db:
            self._db.execute(
                """INSERT INTO editions VALUES (?, ?)
                   ON CONFLICT(edition) DO UPDATE SET fingerprint = excluded.fingerprint""",
                (edition, fingerprint),
            )
            self._db.execute("DELETE FROM vector_sets WHERE edition = ?", (edition,))
            self._db.execute(
                "DELETE FROM block_search WHERE rowid IN (SELECT id FROM blocks WHERE edition = ?)",
                (edition,),
            )
            self._db.execute("DELETE FROM blocks WHERE edition = ?", (edition,))
            self._db.executemany(
                f"INSERT INTO blocks ({_BLOCK_FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            ids = dict(self._db.execute("SELECT ordinal,id FROM blocks WHERE edition=?", (edition,)))
            self._db.executemany(
                "INSERT INTO context_refs VALUES (?, ?)",
                [(ids[b.ordinal], json.dumps(b.context_ordinals)) for b in blocks if b.context_ordinals],
            )
            self._db.executemany(
                "INSERT INTO block_headings VALUES (?, ?)",
                [(ids[b.ordinal], b.heading_level) for b in blocks if b.heading_level],
            )
            self._db.executemany(
                "INSERT INTO block_search (rowid, text, context) VALUES (?, ?, ?)",
                [(ids[b.ordinal], b.search_text or b.text, b.context) for b in blocks],
            )

    @property
    def _heading_fields(self) -> tuple[str, str]:
        if not self._has_headings:
            return "0", ""
        return "COALESCE(h.level, 0)", "LEFT JOIN block_headings h ON h.block_id=blocks.id "

    def blocks(self, edition: str) -> list[Block]:
        level, join = self._heading_fields
        rows = self._db.execute(
            f"SELECT {_BLOCK_FIELDS}, ordinals, (SELECT s.text FROM block_search s WHERE s.rowid = blocks.id), {level} "
            f"FROM blocks LEFT JOIN context_refs ON context_refs.block_id=blocks.id {join}"
            "WHERE edition = ? ORDER BY ordinal",
            (edition,),
        )
        return [_read_block(row) for row in rows]

    def search(self, edition: str, terms: list[str], limit: int = 50) -> list[Block]:
        if limit <= 0:
            return []
        query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms if term.strip())
        if not query:
            return []
        level, join = self._heading_fields
        rows = self._db.execute(
            f"""SELECT blocks.edition, blocks.ordinal, blocks.section, blocks.locator,
                      blocks.text, blocks.table_id, blocks.row, blocks.column, blocks.context, ordinals, block_search.text, {level}
               FROM block_search
               JOIN blocks ON blocks.id = block_search.rowid
               LEFT JOIN context_refs ON context_refs.block_id=blocks.id
               {join}
               WHERE blocks.edition = ? AND block_search MATCH ?
               ORDER BY bm25(block_search), blocks.ordinal LIMIT ?""",
            (edition, query, limit),
        )
        return [_read_block(row) for row in rows]

    def put_vectors(
        self, edition: str, fingerprint: str, model: str, vectors: dict[int, list[float]]
    ) -> None:
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self.fingerprint(edition) != fingerprint:
                raise ValueError("Edition fingerprint changed while building vectors")
            ordinals = {
                row[0] for row in self._db.execute("SELECT ordinal FROM blocks WHERE edition = ?", (edition,))
            }
            if not ordinals or vectors.keys() != ordinals:
                raise ValueError("A vector is required for every block in the edition")
            self._db.execute(
                """INSERT INTO vector_sets VALUES (?, ?, ?)
                   ON CONFLICT(edition, model) DO UPDATE SET payload = excluded.payload""",
                (edition, model, json.dumps(vectors, allow_nan=False)),
            )

    def vectors(self, edition: str, model: str) -> dict[int, list[float]]:
        row = self._db.execute(
            "SELECT payload FROM vector_sets WHERE edition = ? AND model = ?", (edition, model)
        ).fetchone()
        return {int(key): vector for key, vector in json.loads(row[0]).items()} if row else {}

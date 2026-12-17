"""Resumable neural encoding of public edition blocks, including long tables."""

from array import array
from hashlib import sha256
from pathlib import Path
import math
import sqlite3
from time import sleep

from .vectors import _Transport


def segments(text, limit=3900):
    while len(text.encode()) > limit:
        piece = text.encode()[:limit].decode(errors="ignore")
        end = piece.rfind(" ")
        if end < len(piece) // 2:
            end = len(piece)
        yield text[:end]
        text = text[end:].lstrip()
    if text:
        yield text


def chunks(block):
    return tuple(segments(((block.search_text or block.text) + "\n" + block.context).strip()))


def digest(text):
    return sha256(text.encode()).hexdigest()


def validate(values, n):
    if len(values) != n or not any(values) or not all(math.isfinite(x) for x in values):
        raise ValueError("Invalid embedding")
    return array("f", values)


def similarities(vectors, seeds):
    """Cosine similarity to the mean direction of verified public anchors."""

    def unit(v):
        length = math.hypot(*v)
        if not length or not math.isfinite(length):
            raise ValueError("Invalid direction")
        return [x / length for x in v]

    anchors = [unit(vectors[i]) for i in seeds]
    mean = [sum(v) for v in zip(*anchors, strict=True)]
    query = unit(mean) if any(mean) else anchors[0]
    return {
        i: math.fsum(a * b for a, b in zip(query, v, strict=True)) / math.hypot(*v)
        for i, v in vectors.items()
    }


class Dense:
    model_id = "EmbeddingsGigaR"
    dimension = 2560
    revision = "EmbeddingsGigaR"

    def __init__(self, path, cfg, *, batch=32, transport=None, readonly=False):
        self.readonly = readonly
        if readonly:
            self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        else:
            self.db = sqlite3.connect(path, timeout=30)
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS cache (model TEXT,key TEXT,vec BLOB NOT NULL, PRIMARY KEY(model,key))"
            )
        self.cfg = cfg
        self.batch = batch
        self.client = transport
        self.calls = self.tokens = 0
        self.model_id = cfg.get("GIGACHAT_EMBEDDING_MODEL") or self.model_id
        self.dimension = int(cfg.get("GIGACHAT_EMBEDDING_DIMENSION") or self.dimension)
        self.revision = cfg.get("GIGACHAT_EMBEDDING_REVISION") or self.model_id
        self.version = f"{self.model_id}:{self.revision}:{self.dimension}"

    def _connect(self):
        if self.client is not None:
            return self.client
        cfg = self.cfg
        prefix = (
            "GIGACHAT_EMBEDDING_"
            if any(cfg.get("GIGACHAT_EMBEDDING_" + x) for x in ("CREDENTIALS", "ACCESS_TOKEN"))
            else "GIGACHAT_"
        )
        scope = cfg.get(prefix + "SCOPE") or "GIGACHAT_API_B2B"
        if scope not in ("GIGACHAT_API_B2B", "GIGACHAT_API_CORP"):
            raise ValueError("Corporate embeddings scope required")
        self.client = _Transport(
            credentials=cfg.get(prefix + "CREDENTIALS"),
            access_token=cfg.get(prefix + "ACCESS_TOKEN"),
            enabled=True,
            scope=scope,
            verify_ssl_certs=True,
            timeout=55,
            ca_bundle=cfg.get("GIGACHAT_CA_BUNDLE_FILE"),
        )
        return self.client

    def close(self):
        self.db.close()
        if self.client:
            self.client.close()

    def _request(self, group):
        for attempt in range(3):
            try:
                self.calls += 1
                result = self._connect().embeddings(group, self.model_id)
                break
            except Exception as exc:
                code = getattr(exc, "status_code", None)
                if code in (400, 413, 422) and len(group) > 1:
                    mid = len(group) // 2
                    self._request(group[:mid])
                    self._request(group[mid:])
                    return
                if attempt == 2 or code in (400, 401, 402, 403, 404, 422):
                    raise RuntimeError(f"Embedding service: {type(exc).__name__} {code or ''}") from None
                sleep(2**attempt)
        if result.model != self.revision or sorted(x.index for x in result.data) != list(range(len(group))):
            raise ValueError("Embedding response does not match model or batch")
        rows = []
        for item in result.data:
            self.tokens += getattr(getattr(item, "usage", None), "prompt_tokens", 0) or 0
            rows.append(
                (self.version, digest(group[item.index]), validate(item.embedding, self.dimension).tobytes())
            )
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO cache VALUES(?,?,?)", rows)

    def warm(self, blocks):
        if self.readonly:
            raise ValueError("This index is read-only")
        texts = {digest(t): t for b in blocks for t in chunks(b)}
        keys = list(texts)
        # Query only the hashes in this edition, even on a large shared cache.
        for start in range(0, len(keys), 500):
            part = keys[start : start + 500]
            slots = ",".join("?" for _ in part)
            rows = self.db.execute(
                f"SELECT key FROM cache WHERE model=? AND length(vec)=? AND key IN ({slots})",
                (self.version, self.dimension * array("f").itemsize, *part),
            )
            for (key,) in rows:
                del texts[key]
        missing = list(texts.values())
        for offset in range(0, len(missing), self.batch):
            self._request(missing[offset : offset + self.batch])
        return len(missing)

    def materialize(self, blocks):
        result = {}
        for b in blocks:
            parts = []
            for text in chunks(b):
                row = self.db.execute(
                    "SELECT vec FROM cache WHERE model=? AND key=?", (self.version, digest(text))
                ).fetchone()
                if not row:
                    raise ValueError("Incomplete embedding cache")
                parts.append(array("f", row[0]))
            mean = parts[0] if len(parts) == 1 else [sum(v) / len(parts) for v in zip(*parts, strict=True)]
            result[b.ordinal] = validate(mean, self.dimension)
        return result

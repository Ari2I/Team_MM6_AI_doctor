"""Build the edition cache from an explicitly selected official JSON snapshot."""

import json
import re
from hashlib import sha256
from pathlib import Path
from zlib import crc32

from llm_rag.embeddings import Embedder
from llm_rag.vector_index import VectorIndex

from .database import ClinicalIndex
from .lsa import LocalLSA
from .models import Block
from .parser import parse_edition

PARSER_VERSION = "structural-v5"


class LocalTrigrams:
    """Offline spelling baseline, not a semantic embedding model."""

    model_id = "hashed-character-trigrams"
    revision = "1"
    dimension = 384

    def embed_query(self, text: str) -> list[float]:
        vector = [0] * self.dimension
        for word in re.findall(r"\w+", text.casefold().replace("ё", "е")):
            padded = f"^{word}$"
            for i in range(len(word)):
                key = crc32(padded[i : i + 3].encode())
                vector[key % (self.dimension - 1)] += 1
        if not any(vector):
            vector[-1] = 1
        return vector

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


def vector_key(embedder: Embedder | LocalLSA) -> str:
    return json.dumps(
        [
            embedder.model_id,
            embedder.revision,
            embedder.dimension,
            getattr(embedder, "max_text_bytes", None),
            "body-context-v1",
        ]
    )


def vector_text(block: Block, embedder: Embedder | LocalLSA) -> str:
    # Only the search representation can be shortened. Never shorten the original quote.
    text = ((block.search_text or block.text) + "\n" + block.context).strip()
    limit = getattr(embedder, "max_text_bytes", None)
    return text if not limit else text.encode()[:limit].decode(errors="ignore")


def prepare(
    index: ClinicalIndex,
    source: Path,
    embedder: Embedder | LocalLSA | None = None,
    *,
    expected_sha256: str | None = None,
) -> dict:
    data = source.read_bytes()
    digest = sha256(data).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError(f"Контрольная сумма не совпадает: {source.name}")
    raw = json.loads(data.decode("utf-8-sig"))
    edition = raw["id"]
    if not re.fullmatch(r"[0-9]+_[0-9]+", edition) or not raw.get("name"):
        raise ValueError(f"Некорректная редакция: {source.name}")
    active = raw.get("status") == 0 and raw.get("apply_status") == "Применяется"
    eligible_fingerprint = f"{PARSER_VERSION}:eligible:{digest}"
    excluded_fingerprint = f"{PARSER_VERSION}:excluded:{digest}"
    previous = index.fingerprint(edition)
    if active and previous == eligible_fingerprint:
        blocks = index.blocks(edition)
    elif previous == excluded_fingerprint or not active:
        blocks = []
    else:
        blocks = parse_edition(raw)
    # A bibliography, appendix or full-document fallback by itself must not
    # turn a snapshot with an unavailable treatment section into usable evidence.
    eligible = any(b.section.casefold().startswith("3. лечение") for b in blocks)
    if not eligible:
        blocks = []
    fingerprint = eligible_fingerprint if eligible else excluded_fingerprint
    changed = previous != fingerprint
    if changed:
        if eligible:
            index.replace(edition, fingerprint, blocks)
        else:
            index.exclude(edition, fingerprint)
    encoded = False
    if eligible and embedder is not None and not index.vectors(edition, vector_key(embedder)):
        vectors = embedder.embed_documents([vector_text(b, embedder) for b in blocks])
        if not vectors or len(vectors[0]) != embedder.dimension:
            raise ValueError("Неверная размерность эмбеддингов")
        VectorIndex([str(b.ordinal) for b in blocks], vectors)
        index.put_vectors(
            edition,
            fingerprint,
            vector_key(embedder),
            dict(zip((b.ordinal for b in blocks), vectors, strict=True)),
        )
        encoded = True
    return dict(
        edition=edition,
        blocks=len(blocks),
        changed=changed,
        encoded=encoded,
        eligible=eligible,
        table_blocks=sum(bool(b.table_id) for b in blocks),
    )

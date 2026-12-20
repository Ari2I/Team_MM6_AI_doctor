"""Opt-in EmbeddingsGigaR on an approved local edition, without application fields."""

from hashlib import sha256
from llm_rag.embeddings import GigaChatEmbedder, EmbeddingError
from llm_rag.providers.gigachat import GigaChatProvider
from .indexer import vector_text
from .groups import find_groups, mentions


class _Transport(GigaChatProvider):
    def get_models(self):
        return self._client.get_models()

    def embeddings(self, texts, model):
        return self._client.embeddings(texts, model=model)


def public_encoder(cfg, blocks, inn, cache=None):
    """Allow only exact source representations and the resolved public term expansion."""
    if not blocks or len({b.edition for b in blocks}) != 1:
        raise ValueError("Нужна одна редакция")
    dedicated = bool(cfg.get("GIGACHAT_EMBEDDING_CREDENTIALS") or cfg.get("GIGACHAT_EMBEDDING_ACCESS_TOKEN"))
    prefix = "GIGACHAT_EMBEDDING_" if dedicated else "GIGACHAT_"
    scope = cfg.get(prefix + "SCOPE") or "GIGACHAT_API_B2B"
    if scope not in {"GIGACHAT_API_B2B", "GIGACHAT_API_CORP"}:
        raise EmbeddingError("Для эмбеддингов требуется корпоративный доступ.")

    def factory():
        return _Transport(
            credentials=cfg.get(prefix + "CREDENTIALS"),
            access_token=cfg.get(prefix + "ACCESS_TOKEN"),
            scope=scope,
            enabled=True,
            verify_ssl_certs=True,
            ca_bundle=cfg.get("GIGACHAT_CA_BUNDLE_FILE"),
            timeout=45,
        )

    group_terms = [g.term for g in find_groups(blocks, inn)]
    query = " ".join(dict.fromkeys([inn, *group_terms]))
    if not any(mentions(b.search_text or b.text, inn) for b in blocks):
        raise ValueError("МНН отсутствует в источнике")
    hashes = {
        sha256(vector_text(b, None).encode()[:4000].decode(errors="ignore").encode()).hexdigest()
        for b in blocks
    }
    return GigaChatEmbedder(
        model_id=cfg.get("GIGACHAT_EMBEDDING_MODEL") or "EmbeddingsGigaR",
        dimension=int(cfg.get("GIGACHAT_EMBEDDING_DIMENSION") or 2560),
        revision=cfg.get("GIGACHAT_EMBEDDING_REVISION") or None,
        client_factory=factory,
        allow_network=True,
        cache_path=cache,
        allowed_document_hashes=hashes,
        allowed_queries=[query],
        batch_size=16,
    )

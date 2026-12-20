"""Optional latent semantic indexing for an offline, single-edition experiment."""

from collections import Counter
import re


class LocalLSA:
    """TF-IDF + randomized low-rank projection, fitted separately on every edition.

    Query by example: the centroid of first-stage matches lives in the document
    space already, so no fitted vocabulary or patient query leaves the process.
    """

    model_id = "local-lsa"
    revision = "tfidf-2048-v1"
    dimension = 64

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        tokens = [Counter(re.findall(r"[а-яa-z0-9]{3,}", t.casefold().replace("ё", "е"))) for t in texts]
        df = Counter(term for counts in tokens for term in counts)
        vocabulary = {term: i for i, (term, _) in enumerate(df.most_common(2048))}
        matrix = np.zeros((len(tokens), len(vocabulary) + 1), dtype=np.float32)
        for i, counts in enumerate(tokens):
            for word, count in counts.items():
                if word in vocabulary:
                    weight = np.log((len(tokens) + 1) / (df[word] + 1)) + 1
                    matrix[i, vocabulary[word]] = (1 + np.log(count)) * weight
            if not matrix[i].any():
                matrix[i, -1] = 1
        matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)

        # A thin randomized SVD avoids a square document-document similarity matrix.
        k = min(self.dimension + 8, *matrix.shape)
        omega = np.random.default_rng(42).standard_normal((matrix.shape[1], k), dtype=np.float32)
        q, _ = np.linalg.qr(matrix @ omega, mode="reduced")
        q, _ = np.linalg.qr(matrix @ (matrix.T @ q), mode="reduced")
        u, s, _ = np.linalg.svd(q.T @ matrix, full_matrices=False)
        coords = (q @ u[:, : self.dimension]) * s[: self.dimension]
        coords = np.pad(coords, ((0, 0), (0, self.dimension - coords.shape[1])))
        coords[~coords.any(axis=1), -1] = 1
        return coords.tolist()

    @staticmethod
    def centroid(vectors: dict[int, list[float]], seeds: list[int]) -> list[float]:
        import numpy as np

        values = np.array([vectors[i] for i in seeds])
        values /= np.linalg.norm(values, axis=1, keepdims=True)
        mean = values.mean(axis=0)
        return mean.tolist() if mean.any() else values[0].tolist()

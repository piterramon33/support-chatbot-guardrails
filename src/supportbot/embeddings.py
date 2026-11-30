"""Embedders behind LangChain's ``Embeddings`` interface.

* ``TfidfEmbeddings``: TF-IDF over word stems, with the vocabulary taken from the indexed
  articles. No download, no network, fully deterministic. It matches words, not meaning.
* ``MiniLMEmbeddings``: Chroma's bundled all-MiniLM-L6-v2 ONNX model. Semantic, runs
  locally, downloads about 80 MB on first use.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from langchain_core.embeddings import Embeddings

from .text import tokenize


class TfidfEmbeddings(Embeddings):
    """One dimension per word stem or stem pair seen in the corpus, plus one for the rest.

    The last dimension collects every query word the corpus does not contain. No passage
    has weight there, so those words lengthen the query vector without matching anything,
    and an off-topic question ends up with a similarity near zero.
    """

    name = "tfidf"

    def __init__(self, bigram_weight: float = 0.5) -> None:
        self.bigram_weight = bigram_weight
        self._index: dict[str, int] = {}
        self._idf: list[float] = []
        self._unseen_idf = 1.0

    def _features(self, text: str) -> Counter[str]:
        tokens = tokenize(text)
        counts: Counter[str] = Counter()
        for token in tokens:
            counts[token] += 1.0
        for left, right in zip(tokens, tokens[1:]):
            counts[f"{left} {right}"] += self.bigram_weight
        return counts

    def fit(self, texts: Iterable[str]) -> None:
        """Take the vocabulary and inverse document frequencies from the passages."""
        document_frequency: Counter[str] = Counter()
        total = 0
        for text in texts:
            total += 1
            document_frequency.update(self._features(text).keys())
        features = sorted(document_frequency)
        self._index = {feature: position for position, feature in enumerate(features)}
        self._idf = [
            math.log((total + 1) / (document_frequency[feature] + 1)) + 1.0 for feature in features
        ]
        self._unseen_idf = math.log(total + 1) + 1.0

    def weight(self, token: str) -> float:
        """How much a word stem counts: rare in the corpus is heavy, absent is heaviest."""
        position = self._index.get(token)
        return self._unseen_idf if position is None else self._idf[position]

    def _vector(self, text: str) -> list[float]:
        if not self._index:
            raise RuntimeError("TfidfEmbeddings has no vocabulary yet: call fit() or load().")
        vector = [0.0] * (len(self._index) + 1)
        unseen = 0.0
        for feature, count in self._features(text).items():
            position = self._index.get(feature)
            if position is None:
                unseen += ((1.0 + math.log(count)) * self._unseen_idf) ** 2
            else:
                vector[position] = (1.0 + math.log(count)) * self._idf[position]
        vector[-1] = math.sqrt(unseen)
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            vector[-1] = 1.0  # Chroma rejects all-zero vectors under cosine distance
            return vector
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    def save(self, path: Path) -> None:
        state = {
            "bigram_weight": self.bigram_weight,
            "unseen_idf": self._unseen_idf,
            "features": list(self._index),
            "idf": self._idf,
        }
        path.write_text(json.dumps(state), encoding="utf-8")

    def load(self, path: Path) -> None:
        state = json.loads(path.read_text(encoding="utf-8"))
        self.bigram_weight = float(state["bigram_weight"])
        self._unseen_idf = float(state["unseen_idf"])
        self._index = {feature: position for position, feature in enumerate(state["features"])}
        self._idf = [float(value) for value in state["idf"]]


class MiniLMEmbeddings(Embeddings):
    name = "minilm"

    def __init__(self) -> None:
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

        self._model = ONNXMiniLM_L6_V2()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = self._model(list(texts))
        except Exception as exc:  # the first call downloads the model; that is what fails
            raise RuntimeError(
                "Could not load the MiniLM embedding model, which Chroma downloads on first "
                f"use (about 80 MB): {type(exc).__name__}. Check the connection and retry, "
                "or set SUPPORTBOT_EMBEDDER=tfidf to run without a download."
            ) from exc
        return [[float(value) for value in vector] for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def build_embedder(name: str) -> Embeddings:
    if name == "tfidf":
        return TfidfEmbeddings()
    if name == "minilm":
        return MiniLMEmbeddings()
    raise ValueError(f"Unknown embedder '{name}'. Use tfidf or minilm.")

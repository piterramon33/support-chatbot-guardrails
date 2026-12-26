"""The knowledge base: help-center chunks in a Chroma collection, via LangChain."""

from __future__ import annotations

import atexit
import json
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from .config import DEFAULT_THRESHOLDS, Thresholds
from .embeddings import TfidfEmbeddings
from .guardrails import scan_untrusted
from .ingest import embedding_text, load_articles, split_article
from .models import Chunk, RetrievedChunk
from .text import tokenize

COLLECTION = "help_center"
META_FILE = "meta.json"
IDF_FILE = "tfidf_vocab.json"
# Weight of the word-match score against the semantic one when picking the article. Equal
# weights, fixed in advance: it was not tuned on the evaluation questions.
LEXICAL_SHARE = 0.5


@dataclass
class IngestReport:
    articles: int = 0
    chunks: int = 0
    quarantined: list[str] = field(default_factory=list)  # "chunk_id: rule that fired"


class KnowledgeBase:
    def __init__(
        self,
        embeddings: Embeddings,
        persist_dir: Path | None = None,
        collection_name: str = COLLECTION,
    ) -> None:
        self.embeddings = embeddings
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self._store = Chroma(
            collection_name=collection_name,
            embedding_function=embeddings,
            persist_directory=str(self.persist_dir) if self.persist_dir else None,
            collection_configuration={"hnsw": {"space": "cosine"}},
        )

    @property
    def embedder_name(self) -> str:
        return getattr(self.embeddings, "name", type(self.embeddings).__name__)

    @cached_property
    def _one_section_articles(self) -> frozenset[str]:
        """Read on first search, after the index has been filled."""
        metadatas = self._store.get(include=["metadatas"])["metadatas"]
        counts = Counter(metadata["slug"] for metadata in metadatas)
        return frozenset(slug for slug, count in counts.items() if count == 1)

    # ----------------------------------------------------------------- building

    @classmethod
    def build(
        cls,
        articles_dir: Path,
        embeddings: Embeddings,
        persist_dir: Path | None = None,
        *,
        quarantine: bool = True,
    ) -> tuple["KnowledgeBase", IngestReport]:
        """Index every article in ``articles_dir``, replacing what was indexed before.

        Passages that contain instruction-like text aimed at the assistant are left out
        and listed in the report: an article is data, and one that tries to give the bot
        orders has been tampered with or badly written.
        """
        report = IngestReport()
        chunks: list[Chunk] = []
        for article in load_articles(articles_dir):
            report.articles += 1
            for chunk in split_article(article):
                rule = scan_untrusted(chunk.text) if quarantine else None
                if rule:
                    report.quarantined.append(f"{chunk.chunk_id}: {rule}")
                else:
                    chunks.append(chunk)
        report.chunks = len(chunks)

        if persist_dir is None:
            # Chroma's in-memory mode is one store shared by the whole process, and a
            # collection there can come back empty once several others exist. A throwaway
            # folder per index costs little and keeps each one independent.
            persist_dir = Path(tempfile.mkdtemp(prefix="supportbot-index-"))
            atexit.register(shutil.rmtree, persist_dir, ignore_errors=True)
        Path(persist_dir).mkdir(parents=True, exist_ok=True)
        if isinstance(embeddings, TfidfEmbeddings):
            embeddings.fit(embedding_text(chunk) for chunk in chunks)
            embeddings.save(Path(persist_dir) / IDF_FILE)

        knowledge_base = cls(embeddings, persist_dir)
        knowledge_base._store.reset_collection()  # empty what an earlier build left here
        if chunks:
            knowledge_base._store.add_documents(
                [
                    Document(page_content=embedding_text(chunk), metadata=chunk.model_dump())
                    for chunk in chunks
                ],
                ids=[chunk.chunk_id for chunk in chunks],
            )
        knowledge_base._write_meta(
            {
                "embedder": knowledge_base.embedder_name,
                "articles": report.articles,
                "chunks": report.chunks,
                "quarantined": report.quarantined,
            }
        )
        return knowledge_base, report

    @classmethod
    def open(cls, persist_dir: Path, embeddings: Embeddings) -> "KnowledgeBase":
        persist_dir = Path(persist_dir)
        meta_path = persist_dir / META_FILE
        if not meta_path.exists():
            raise FileNotFoundError(
                f"No index at {persist_dir}. Build one with: supportbot ingest"
            )
        indexed_with = json.loads(meta_path.read_text(encoding="utf-8")).get("embedder")
        name = getattr(embeddings, "name", "")
        if indexed_with and name and indexed_with != name:
            raise ValueError(
                f"The index was built with the '{indexed_with}' embedder but '{name}' is "
                "configured. Run: supportbot ingest"
            )
        if isinstance(embeddings, TfidfEmbeddings):
            embeddings.load(persist_dir / IDF_FILE)
        knowledge_base = cls(embeddings, persist_dir)
        knowledge_base.warm_up()  # whoever opens an index is about to search it
        return knowledge_base

    # ----------------------------------------------------------------- metadata

    def _read_meta(self) -> dict:
        if not self.persist_dir or not (self.persist_dir / META_FILE).exists():
            return {}
        return json.loads((self.persist_dir / META_FILE).read_text(encoding="utf-8"))

    def _write_meta(self, meta: dict) -> None:
        if self.persist_dir:
            (self.persist_dir / META_FILE).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    @property
    def thresholds(self) -> Thresholds:
        """Calibrated thresholds if `supportbot calibrate` stored any, else the defaults."""
        stored = self._read_meta().get("thresholds")
        if stored:
            return Thresholds(
                scope=float(stored["scope"]),
                answer=float(stored["answer"]),
                coverage=float(stored.get("coverage", 0.0)),
            )
        return DEFAULT_THRESHOLDS.get(self.embedder_name, DEFAULT_THRESHOLDS["tfidf"])

    def save_thresholds(self, thresholds: Thresholds) -> None:
        meta = self._read_meta()
        meta["thresholds"] = {
            "scope": thresholds.scope,
            "answer": thresholds.answer,
            "coverage": thresholds.coverage,
        }
        self._write_meta(meta)

    # ------------------------------------------------------------------- search

    def count(self) -> int:
        return len(self._store.get(include=[])["ids"])

    def warm_up(self) -> None:
        """Build what the first search would otherwise build, so no customer waits for it."""
        self._one_section_articles  # noqa: B018 - cached on first read
        self._lexical  # noqa: B018

    @cached_property
    def _lexical(self):
        """Word-match index over every section, for knowledge bases with a semantic embedder.

        ``None`` when the embedder already matches words. Built from what the store holds,
        so an index made before this existed needs no rebuild.
        """
        if hasattr(self.embeddings, "weight"):
            return None
        stored = self._store.get(include=["documents", "metadatas"])
        if not stored["documents"]:
            return None
        import numpy as np

        embedder = TfidfEmbeddings()
        embedder.fit(stored["documents"])
        matrix = np.asarray(embedder.embed_documents(stored["documents"]), dtype=np.float32)
        return embedder, matrix, [metadata["slug"] for metadata in stored["metadatas"]]

    def _lexical_scores(self, query: str, slugs: set[str]) -> dict[str, float]:
        """Each article's two best sections by word match, scored like the semantic ranking."""
        index = self._lexical
        if index is None:
            return {}
        import numpy as np

        embedder, matrix, row_slugs = index
        similarities = matrix @ np.asarray(embedder.embed_query(query), dtype=np.float32)
        per_article: dict[str, list[float]] = {}
        for slug, similarity in zip(row_slugs, similarities):
            if slug in slugs:
                per_article.setdefault(slug, []).append(float(similarity))
        scores = {}
        for slug, values in per_article.items():
            best_two = sorted(values, reverse=True)[:2]
            if slug in self._one_section_articles:
                best_two *= 2
            scores[slug] = sum(best_two)
        return scores

    def search(self, query: str, k: int = 4, pool: int = 12) -> list[RetrievedChunk]:
        """Find the best article, then return all of it.

        Sections are small, so the single closest section is often an article's overview
        instead of the section holding the answer. The search therefore ranks articles by
        their two best sections among the ``pool`` closest (a one-section article counts
        its section twice), and returns every section of
        the winning article (best first; sections outside the pool score 0), followed by
        the best sections of other articles, ``k`` of those at most minus one.
        """
        hits = [
            RetrievedChunk(
                chunk=Chunk(**document.metadata),
                score=round(max(0.0, min(1.0, 1.0 - float(distance))), 4),
            )
            for document, distance in self._store.similarity_search_with_score(query, k=max(k, pool))
        ]
        if not hits:
            return []
        by_article: dict[str, list[RetrievedChunk]] = {}
        for hit in hits:
            by_article.setdefault(hit.chunk.slug, []).append(hit)

        def article_score(slug: str) -> float:
            scores = [hit.score for hit in by_article[slug][:2]]
            if slug in self._one_section_articles:
                scores *= 2  # it has no second section to add: its only one stands for both
            return sum(scores)

        scores = {slug: article_score(slug) for slug in by_article}
        lexical = self._lexical_scores(query, set(by_article))
        if lexical:
            # A semantic embedder squeezes unrelated passages into a narrow band, so an
            # article with several loosely related sections can outscore the one that uses
            # the user's own words. Blend in a word-match score, each side scaled so the
            # best candidate counts as 1. Ties keep the semantic order.
            top_semantic = max(scores.values()) or 1.0
            top_lexical = max(lexical.values()) or 1.0
            scores = {
                slug: (1 - LEXICAL_SHARE) * score / top_semantic
                + LEXICAL_SHARE * lexical.get(slug, 0.0) / top_lexical
                for slug, score in scores.items()
            }
        best = max(scores, key=scores.__getitem__)
        article = by_article[best]
        seen = {hit.chunk.chunk_id for hit in article}
        rest = self._store.get(where={"slug": best}, include=["metadatas"])["metadatas"]
        article += [
            RetrievedChunk(chunk=Chunk(**metadata), score=0.0)
            for metadata in sorted(rest, key=lambda metadata: metadata["chunk_id"])
            if metadata["chunk_id"] not in seen
        ]
        others = [hit for hit in hits if hit.chunk.slug != best]
        return article + others[: max(0, k - 1)]

    def coverage(self, query: str, chunks: list[Chunk]) -> float | None:
        """Share of the query's words, weighted by rarity, that ``chunks`` contain.

        ``None`` when the embedder is semantic: a paraphrase shares meaning, not words,
        and a word count would wrongly call it a miss.
        """
        weight = getattr(self.embeddings, "weight", None)
        if weight is None:
            return None
        terms = set(tokenize(query))
        if not terms:
            return 0.0
        present = set(tokenize("\n".join(embedding_text(chunk) for chunk in chunks)))
        total = sum(weight(term) for term in terms)
        return round(sum(weight(term) for term in terms if term in present) / total, 4)

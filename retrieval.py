import hashlib
import json
import os
import re
from functools import cached_property, lru_cache
from pathlib import Path

import psycopg
from openai import OpenAIError
from pydantic import BaseModel, Field
from pypdf.errors import PdfReadError

from knowledge_documents import Chunk, KnowledgeKind, ProductSource, document_chunks
from knowledge_search import BM25, Embedder, cosine_similarity, normalize, tokenize
from knowledge_storage import PgVectorIndex, SearchCache
from request_trace import logger, request_id

BASE_DIR = Path(__file__).resolve().parent
TICKET_ID = re.compile(r"(?<![a-z0-9])T-[0-9]{4}(?![a-z0-9])", re.IGNORECASE)
FOLLOW_UP = re.compile(r"^(?:那|这个|它|上述|刚才|还有|再问|同样)")


class ProductContext(BaseModel):
    context: str | None = None
    sources: list[ProductSource] = Field(default_factory=list)


class KnowledgeIndex:
    def __init__(self, chunks: tuple[Chunk, ...], provider: str, database_url: str, redis_url: str):
        self.chunks = chunks
        self.embedder = Embedder(provider)
        self.lexical = BM25(chunks)
        fingerprint = hashlib.sha256(self.embedder.version.encode())
        for chunk in chunks:
            fingerprint.update(json.dumps(
                [chunk.source.model_dump(), chunk.kind, chunk.aliases, chunk.text], ensure_ascii=False,
            ).encode())
        self.version = fingerprint.hexdigest()
        self.database = PgVectorIndex(database_url, self.version) if database_url else None
        self.cache = SearchCache(redis_url) if redis_url else None

    @cached_property
    def vectors(self) -> list[list[float]]:
        vectors = []
        for offset in range(0, len(self.chunks), 64):
            vectors.extend(self.embedder.embed([chunk.search_text for chunk in self.chunks[offset:offset + 64]]))
        return vectors

    @cached_property
    def persistent_index(self) -> PgVectorIndex | None:
        if self.database is None:
            return None
        self.database.prepare(len(self.chunks), lambda: self.vectors)
        return self.database

    def vector_scores(self, query: str, candidates: list[int]) -> dict[int, float]:
        try:
            query_vector, = self.embedder.embed([query])
            try:
                database = self.persistent_index
                if database is not None:
                    return database.scores(query_vector, candidates)
            except psycopg.Error as exc:
                logger.warning("request_id=%s knowledge_pgvector_unavailable error=%s", request_id.get(), type(exc).__name__)
            return {
                index: cosine_similarity(query_vector, self.vectors[index])
                for index in candidates
            }
        except OpenAIError as exc:
            logger.warning("request_id=%s knowledge_embeddings_unavailable error=%s", request_id.get(), type(exc).__name__)
            return {}

    def exact_products(self, question: str, kind: KnowledgeKind | None) -> list[int]:
        if kind == "reference":
            return []
        question = normalize(question)
        return [
            index for index, chunk in enumerate(self.chunks)
            if any(normalize(alias) in question for alias in chunk.aliases)
        ][:8]

    def hybrid(self, query: str, kind: KnowledgeKind | None) -> list[int]:
        terms = set(tokenize(query))
        candidates = [
            index for index, chunk in enumerate(self.chunks)
            if not chunk.aliases and (kind is None or chunk.kind == kind)
        ]
        if len(terms) < 2 or not candidates or TICKET_ID.search(query):
            return []

        query_hash = hashlib.sha256(normalize(query).strip().encode()).hexdigest()
        key = f"bank-copilot:search:v1:{self.version}:{kind or 'all'}:{query_hash}"
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None and all(index in candidates for index in cached):
                return cached

        lexical = {index: self.lexical.score(terms, index) for index in candidates}
        vectors = self.vector_scores(query, candidates)
        lexical_order = sorted(
            (index for index in candidates if lexical[index][1] >= 2),
            key=lambda index: (-lexical[index][0], index),
        )
        dense_threshold = 0.46 if self.embedder.provider == "openai" else 0.0
        dense_order = sorted(
            (index for index in vectors if vectors[index] > dense_threshold
             and (self.embedder.provider == "openai" or lexical[index][1] >= 2)),
            key=lambda index: (-vectors[index], index),
        )
        scores: dict[int, float] = {}
        for order in (lexical_order, dense_order):
            for rank, index in enumerate(order[:12], start=1):
                scores[index] = scores.get(index, 0.0) + 1 / (10 + rank)

        for index in scores:
            title_hits = len(terms.intersection(tokenize(self.chunks[index].source.section)))
            coverage = lexical[index][1] / len(terms)
            scores[index] += 0.22 * coverage + 0.035 * title_hits

        ordered = sorted(scores, key=lambda index: (-scores[index], index))
        result = [index for index in ordered if scores[index] >= 0.68 * scores[ordered[0]]][:4]
        if self.cache is not None and (self.embedder.provider == "hash" or vectors):
            self.cache.put(key, result)
        return result

    def retrieve(self, question: str, history: list[dict[str, str]], kind: KnowledgeKind | None) -> ProductContext:
        previous = [item["content"] for item in reversed(history) if item["role"] == "user"]
        matched = self.exact_products(question, kind)
        if not matched and not TICKET_ID.search(question):
            if FOLLOW_UP.match(question) and previous:
                matched = next(
                    (hits for item in previous if (hits := self.exact_products(item, kind))),
                    [],
                )
                if not matched:
                    matched = self.hybrid(f"{previous[0]} {question}", kind)
            if not matched:
                matched = self.hybrid(question, kind)
            if not matched:
                matched = next(
                    (hits for item in previous if (hits := self.exact_products(item, kind))),
                    [],
                )

        sections = []
        sources = []
        for index in matched:
            chunk = self.chunks[index]
            sections.append(f"## {chunk.source.section}\n\n{chunk.text}")
            if chunk.source not in sources:
                sources.append(chunk.source)
        return ProductContext(context="\n\n".join(sections) or None, sources=sources)


@lru_cache(maxsize=4)
def _load_index(root: Path, files: tuple[tuple[str, int, int], ...], provider: str,
                database_url: str, redis_url: str) -> KnowledgeIndex:
    chunks = []
    for file, _, _ in files:
        try:
            chunks.extend(list(document_chunks(root / file, f"knowledge/{file}")))
        except (OSError, UnicodeError, PdfReadError) as exc:
            logger.warning("request_id=%s knowledge_document_skipped file=%r error=%s",
                           request_id.get(), file, type(exc).__name__)
    return KnowledgeIndex(tuple(chunks), provider, database_url, redis_url)


def get_knowledge_index() -> KnowledgeIndex:
    root = Path(os.getenv("BANK_COPILOT_KNOWLEDGE_DIR", str(BASE_DIR / "knowledge"))).resolve()
    files = []
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() in {".md", ".pdf"} and path.is_file() and path.resolve().is_relative_to(root):
            stat = path.stat()
            files.append((path.relative_to(root).as_posix(), stat.st_mtime_ns, stat.st_size))
    return _load_index(
        root, tuple(files), os.getenv("BANK_COPILOT_EMBEDDINGS", "hash"),
        os.getenv("BANK_COPILOT_VECTOR_DATABASE_URL", ""), os.getenv("BANK_COPILOT_REDIS_URL", ""),
    )


def retrieve_product_context(
    question: str,
    history: list[dict[str, str]] | None = None,
    kind: KnowledgeKind | None = None,
) -> ProductContext:
    return get_knowledge_index().retrieve(question, history or [], kind)

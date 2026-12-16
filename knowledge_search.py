import hashlib
import math
import os
import re
import unicodedata
from collections import Counter
from functools import cached_property

from openai import OpenAI

from knowledge_documents import Chunk

DIMENSIONS = 384
VECTOR_MODEL = "text-embedding-3-small"
HAN_OR_WORD = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+")
TOKEN_STOP_WORDS = frozenset({"什么", "怎么", "如何", "是否", "可以", "需要", "多少", "一下", "the", "how", "what", "do"})


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokenize(text: str) -> list[str]:
    result = []
    for token in HAN_OR_WORD.findall(normalize(text)):
        if not token.isascii() and len(token) > 1:
            result.extend(token[index:index + 2] for index in range(len(token) - 1))
        else:
            result.append(token)
    return [token for token in result if token not in TOKEN_STOP_WORDS]


class Embedder:
    def __init__(self, provider: str):
        if provider not in {"hash", "openai"}:
            raise ValueError("BANK_COPILOT_EMBEDDINGS must be hash or openai")
        self.provider = provider

    @cached_property
    def client(self) -> OpenAI:
        api_key = os.getenv("BANK_COPILOT_EMBEDDING_API_KEY")
        if not api_key:
            raise ValueError("BANK_COPILOT_EMBEDDING_API_KEY is required for OpenAI embeddings")
        return OpenAI(api_key=api_key, timeout=5.0, max_retries=0)

    @property
    def version(self) -> str:
        return f"openai:{VECTOR_MODEL}:{DIMENSIONS}" if self.provider == "openai" else f"hash-v1:{DIMENSIONS}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.provider == "openai":
            response = self.client.embeddings.create(model=VECTOR_MODEL, input=texts, dimensions=DIMENSIONS)
            return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]

        vectors = []
        for text in texts:
            vector = [0.0] * DIMENSIONS
            for token, count in Counter(tokenize(text)).items():
                digest = hashlib.blake2s(token.encode(), digest_size=4).digest()
                position = int.from_bytes(digest[:2]) % DIMENSIONS
                direction = 1 if digest[2] & 1 else -1
                vector[position] += direction * (1 + math.log(count))
            norm = math.sqrt(sum(component * component for component in vector))
            vectors.append([component / norm for component in vector] if norm else vector)
        return vectors


class BM25:
    def __init__(self, chunks: tuple[Chunk, ...]):
        self.documents = [Counter(tokenize(chunk.search_text)) for chunk in chunks]
        self.lengths = [sum(document.values()) for document in self.documents]
        self.average_length = sum(self.lengths) / len(self.lengths) if self.lengths else 1.0
        frequencies = Counter(term for document in self.documents for term in document)
        self.idf = {
            term: math.log1p((len(self.documents) - frequency + 0.5) / (frequency + 0.5))
            for term, frequency in frequencies.items()
        }

    def score(self, terms: set[str], index: int) -> tuple[float, int]:
        document = self.documents[index]
        normalizer = 1.5 * (0.25 + 0.75 * self.lengths[index] / (self.average_length or 1))
        matches = terms.intersection(document)
        score = sum(self.idf[term] * 2.5 * document[term] / (document[term] + normalizer) for term in matches)
        return score, len(matches)


def cosine_similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    scale = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
    return dot / scale if scale else 0.0

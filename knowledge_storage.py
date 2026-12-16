import json
from collections.abc import Callable

import psycopg
from redis import Redis
from redis.exceptions import RedisError

from knowledge_search import DIMENSIONS


class PgVectorIndex:
    def __init__(self, url: str, version: str):
        self.url = url
        self.version = version

    def connect(self):
        return psycopg.connect(self.url, connect_timeout=3, options="-c statement_timeout=5000")

    def prepare(self, count: int, vectors: Callable[[], list[list[float]]]) -> None:
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(1905520)")
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS bank_copilot_vectors (
                    corpus_version text NOT NULL,
                    chunk_id integer NOT NULL,
                    embedding vector({DIMENSIONS}) NOT NULL,
                    PRIMARY KEY (corpus_version, chunk_id)
                )
            """)
            cursor.execute("SELECT count(*) FROM bank_copilot_vectors WHERE corpus_version = %s", (self.version,))
            if cursor.fetchone()[0] == count:
                return

        # Compute embeddings outside the transaction so slow providers never hold database locks.
        rows = [
            (self.version, chunk_id, json.dumps(vector))
            for chunk_id, vector in zip(range(count), vectors(), strict=True)
        ]
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(1905520)")
            cursor.execute("SELECT count(*) FROM bank_copilot_vectors WHERE corpus_version = %s", (self.version,))
            if cursor.fetchone()[0] == count:
                return
            cursor.execute("DELETE FROM bank_copilot_vectors WHERE corpus_version = %s", (self.version,))
            cursor.executemany(
                "INSERT INTO bank_copilot_vectors VALUES (%s, %s, %s::vector)",
                rows,
            )

    def scores(self, vector: list[float], candidates: list[int]) -> dict[int, float]:
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("""
                SELECT chunk_id, 1 - (embedding <=> %s::vector) AS similarity
                FROM bank_copilot_vectors
                WHERE corpus_version = %s AND chunk_id = ANY(%s)
            """, (json.dumps(vector), self.version, candidates))
            return dict(cursor.fetchall())


class SearchCache:
    def __init__(self, url: str):
        self.client = Redis.from_url(url, socket_connect_timeout=0.3, socket_timeout=0.3)

    def get(self, key: str) -> list[int] | None:
        try:
            raw = self.client.get(key)
            value = json.loads(raw) if raw is not None else None
            if isinstance(value, list) and all(type(item) is int for item in value):
                return value
        except (RedisError, ValueError):
            pass
        return None

    def put(self, key: str, indices: list[int]) -> None:
        try:
            self.client.setex(key, 600, json.dumps(indices))
        except RedisError:
            pass

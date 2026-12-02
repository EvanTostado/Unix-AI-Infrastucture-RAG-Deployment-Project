"""PostgreSQL storage with atomic document replacement and safe retries."""

import json
import os
from threading import Lock #Prevents threads from changing database connection all at once

import psycopg2 #Postgre driver for SQL commands

#Embedding checks
from ingestion.validation import validate_embeddings

#Allows for vectors to be inserted
UPSERT_SQL = """ 
INSERT INTO embeddings (id, text, metadata, embedding)
VALUES (%s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    text = EXCLUDED.text,
    metadata = EXCLUDED.metadata,
    embedding = EXCLUDED.embedding
"""


class PgVectorStore: #Database interface
    def __init__(self): #Connection and settings
        self.conn = psycopg2.connect(
            host=os.getenv("DB_HOST", "postgres"),
            port=os.getenv("DB_PORT", "5432"),
            dbname=os.getenv("DB_NAME", "ragdb"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD"),
            connect_timeout=10, #Timesout in 10 seconds
        )
        self._lock = Lock()

    def close(self):
        self.conn.close()

    def document_is_current(self, source, ids): #Checks to see if document has been processed into chunks and indexes
        with self._lock, self.conn:
            with self.conn.cursor() as cursor:
                cursor.execute("""
                    SELECT id, (
                          metadata->>'ingestion_version' = '2'
                      AND metadata ? 'chunk_index'
                      AND btrim(text) <> ''
                      AND embedding IS NOT NULL
                      AND vector_dims(embedding) = 768
                      AND vector_norm(embedding) > 0
                    ) AS usable
                    FROM embeddings
                    WHERE metadata->>'source' = %s
                """, (source,))
                rows = cursor.fetchall()
                return (bool(ids) and {row[0] for row in rows} == set(ids)
                        and all(row[1] for row in rows))

    def add(self, id, embedding, text, metadata=None):
        self.add_batch([id], [embedding], [text], [metadata or {}])

    @staticmethod #Checks embeddings, text count, metadata count, IDs, empty text and creates tuples
    def _rows(ids, embeddings, texts, metadatas):
        validate_embeddings(embeddings, len(ids))
        if len(texts) != len(ids):
            raise ValueError("Text count must match chunk count")
        if metadatas is None:
            metadatas = [{} for _ in ids]
        if len(metadatas) != len(ids):
            raise ValueError("Metadata count must match chunk count")
        if len(set(ids)) != len(ids):
            raise ValueError("Chunk IDs must be unique")
        if any(not text.strip() for text in texts):
            raise ValueError("Chunk text must not be empty")
        return [(doc_id, text, json.dumps(metadata), embedding)
                for doc_id, embedding, text, metadata
                in zip(ids, embeddings, texts, metadatas)]

    def add_batch(self, ids, embeddings, texts, metadatas=None):
        rows = self._rows(ids, embeddings, texts, metadatas)
        with self._lock, self.conn:
            with self.conn.cursor() as cursor:
                cursor.executemany(UPSERT_SQL, rows)

    def replace_document(self, source, ids, embeddings, texts, metadatas): #Replaces old chunks with new ones by total deletion
        rows = self._rows(ids, embeddings, texts, metadatas)
        if not rows or any(metadata.get("source") != source for metadata in metadatas):
            raise ValueError("A document must have chunks with matching sources")
        with self._lock, self.conn:
            with self.conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM embeddings WHERE metadata->>'source' = %s",
                    (source,),
                )
                cursor.executemany(UPSERT_SQL, rows)

# Document ingestion

Run from the repository root. The AI tier supplies Ollama and the database tier
supplies PostgreSQL; neither ingestion nor the backend needs a published database
port. Database credentials are read by Compose from `database-rag/.env`.

```bash
docker compose -p ai-tier -f ai-tier/docker-compose.ai.yml up -d
docker compose -f database-rag/docker-compose.db.yml up -d --wait postgres
docker compose -f database-rag/docker-compose.db.yml build ingestion
docker compose -f database-rag/docker-compose.db.yml run --rm ingestion
```

The job extracts PDFs from the mounted `documents/` directory, splits their text,
requests 768-dimensional `nomic-embed-text` embeddings in batches of 16 through
`ai-lb:11434`, and writes chunks and citation metadata to PostgreSQL at `postgres:5432`.
Ingestion exits once, with status 1 if any document failed. Logs identify failed
files. Empty extracted documents count as failures. Connections close even when
the job fails.

Repeat the same run command to resume. The job compares expected chunk IDs
against PostgreSQL, including vector validity and metadata version, before
skipping a PDF. Local path-only checkpoints are informational and never cause a
skip. A missing chunk or an empty database triggers ingestion even with an old
checkpoint. Changed PDFs replace their previous source's chunks in one
transaction; a failed insert rolls back the replacement. Removing a PDF from the
input directory does not delete its existing database rows.

Stored metadata includes the source path, filename, title, content hash, chunk
index, character offsets in extracted text, embedding model, and ingestion
version. Page-level citations are not currently provided. Keep source paths
stable across runs so document replacement identifies the same source.

Verify stored rows directly in PostgreSQL:

```bash
docker compose -f database-rag/docker-compose.db.yml exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT count(*) AS embedding_rows FROM embeddings;"'
```

Run regression checks inside the ingestion image. The storage checks create a
session-local temporary table and do not modify the real embeddings table:

```bash
docker compose -f database-rag/docker-compose.db.yml run --rm ingestion python -m unittest discover -s tests -v
```

For a populated database, a repeat ingestion should skip both bundled PDFs and
leave the row count unchanged. Live `/api/ask` uses the indexed chunks for
retrieval and generation; explicit mock mode is available for connection checks.

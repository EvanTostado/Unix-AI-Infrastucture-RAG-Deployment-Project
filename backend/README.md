# Python troubleshooting API

FastAPI implements `POST /api/ask` using the [version 1 contract](../docs/api-contract.md).
Requests and outgoing envelopes are validated with Pydantic. Submitted code and
tracebacks remain text; they are never executed. Live requests retrieve pgvector
chunks and pass them to the Ollama client. Both blocking operations run together
in a worker thread, outside the async route event loop.

## Run with the web stack

From the repository root:

```bash
docker compose -p ai-tier -f ai-tier/docker-compose.ai.yml up -d
docker compose -f database-rag/docker-compose.db.yml up -d --wait postgres
docker compose -f docker-compose.web.yml up -d --build
```

Start the AI and database tiers first: they create `ai-tier_app_backend_net` and
`rag-network`, which the web Compose file joins as external networks. The backend
also joins the web default network for frontend access. Compose sets
`OLLAMA_BASE_URL=http://ai-lb:11434` and `DB_HOST=postgres`, `DB_PORT=5432`.
Database credentials come from `database-rag/.env`; PostgreSQL has no published
host port. The database Compose file stores data at `/mnt/rag_lvm/postgres_data`
on the Docker host. An absent data directory initializes an empty database;
the committed ingestion checkpoint does not prove that data exists there.

After rebuilding the backend, verify an authenticated, read-only database query
from inside its container:

```bash
docker compose -f docker-compose.web.yml exec -T backend python -m backend.check_database
```

The output reports reachability, pgvector version, table existence, total rows,
and rows with nonempty text and 768-dimensional embeddings. Zero rows means
ingestion is still needed. Live `/api/ask` returns `insufficient_context` without
calling generation when no chunks pass the relevance cutoff.
Stop the web stack before taking down the AI or database tiers so their shared
networks can be removed.

The backend Dockerfile uses Python 3.12, installs `requirements.txt`, copies the `backend` package under `/app`, and runs Uvicorn on `0.0.0.0:8001`. Web Nginx forwards `/api/` to `backend:8001`; only Nginx is published on host port 8080. Use `http://localhost:8080/api/ask` for the sample curl below when using Compose. In Codespaces, forward port 8080 for browser access.

Compose defaults to live mode (`API_MOCK_MODE=false`). To use the fixed
fixture instead, run:

```bash
API_MOCK_MODE=true docker compose -f docker-compose.web.yml up -d --force-recreate backend
```

Return to live mode with the same command using `API_MOCK_MODE=false`.
The variable must contain underscores, not hyphens. After changing the environment, recreate the backend with `docker compose -f docker-compose.web.yml up -d --force-recreate backend`; after source changes use `docker compose -f docker-compose.web.yml up -d --build backend`.

## Run the API directly

This alternative exposes the API on host port 8001 without the frontend proxy. From the repository root, with Python 3.11 or newer:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
API_MOCK_MODE=true python -m uvicorn backend.app:app --host 127.0.0.1 --port 8001
```

Try a request from another terminal:

```bash
curl -i http://127.0.0.1:8001/api/ask \
  -H 'Content-Type: application/json' \
  -d '{"question":"Why does this fail?","code":"\"Age: \" + 25","error":"TypeError: incompatible types"}'
```

Mock mode returns HTTP 200 with `status: "mock"`, four ordered explanation
sections, and empty `sources` and `metrics`. Its notice explicitly states that no
AI/retrieval ran. The fixed TypeError example is independent of the submitted
values and is intended only to verify the API connection.

`API_MOCK_MODE` accepts `true` or `false` and defaults to `false`. With mock mode
disabled, validated input is embedded, matched against PostgreSQL, and passed
with retrieved context to `ask_rag_llm()`. Generated outcomes use the existing
HTTP mapping: `rate_limited` → 429, `invalid_ai_response` → 502, `unavailable` →
503, and `timeout` → 504. Empty or unsupported context returns
`insufficient_context` → 200 with no sections or sources. There is no automatic
fallback to mock mode. Nginx waits up to 240 seconds for the API response so the
embedding, database, and inference timeouts can produce the API envelope.

The default complete body limit is 131072 bytes (128 KiB), including JSON syntax
and whitespace. Set `API_MAX_BODY_BYTES` to a positive integer to change it;
the current Nginx proxy enforces 128 KiB too, but proxy-rejected bodies can
return an HTML 413 before API validation. The frontend error field permits
8,000 characters. Actual streamed bytes are counted
even without `Content-Length`. Field limits are 2000 characters for `question`,
12000 for `code`, and 8000 for `error`. Validation uses whitespace checks without
trimming any submitted value. JSON must be UTF-8.

Unsupported media types return 415, oversized JSON bodies return 413, malformed
JSON returns 400, and invalid fields return 422, all using the public envelope.
When multiple rules fail, media type is checked first, followed by body size,
JSON syntax, and then fields. Unexpected failures return a generic 500 envelope.
Unknown routes return 404 with `status: "not_found"`; unsupported methods return
405 with `status: "method_not_allowed"` and preserve the `Allow` header.
Optional section `code` and source `title` fields may be omitted, but explicit
`null` is rejected; OpenAPI describes them as optional strings.
Interactive schema documentation is available at `http://127.0.0.1:8001/docs`.

Run the contract checks:

```bash
python -m pip install -r backend/requirements-dev.txt
python -m pytest backend/tests -q
```

Frontend submission, Nginx routing, and the container mock path are connected. See the [integration check record](../docs/integration-checks.md). Live retrieval and structured generation are connected through `/api/ask`; standalone generation is also available in `backend/ai_client.py`. From the repository root, run `python -m backend.ai_client` to check generation with hand-supplied Python documentation against local Ollama. The client reuses `AskRequest`, `Section`, and `AskResponse` from `backend/models.py`. Set `OLLAMA_BASE_URL` to override the default `http://127.0.0.1:11434`. The `get_embedding()` helper continues to use `nomic-embed-text`. The Compose backend port is internal, so its `/docs` page is not directly available on host port 8001; use the direct API development command above for that page.

## Retrieve documentation chunks

`backend.retrieval.retrieve_chunks(request, top_k=4)` accepts an `AskRequest` and
returns `RetrievedChunk` objects ready for `ask_rag_llm(request, chunks)`.
Database `id` maps to `chunk_id` and `text` to `content`. Citations use
`metadata.file_name`, falling back to the basename of `metadata.source` (including
Windows paths). Blank titles are omitted; hits without a citation filename are
skipped. `top_k` accepts integers from 1 through 20 and caps the candidate count;
filtering may return fewer chunks, including none.

The query reserves 1,000 characters for the question, 1,000 for the error, and
1,800 for code, staying below 4,000 characters including field labels. Code near
the last traceback line takes priority when that line fits the supplied snippet;
otherwise the query keeps the code's beginning and end. The error keeps its
beginning and end so long tracebacks retain their final exception message.
The existing `get_embedding()` supplies the 768-dimensional query vector.
The vector and result limit are bound SQL parameters, and database access uses
the backend's `DB_*` environment variables with a read-only transaction.

```python
from backend.models import AskRequest
from backend.retrieval import retrieve_chunks

request = AskRequest(
    question="Why does this raise TypeError?",
    code='"Age: " + 25',
    error='TypeError: can only concatenate str (not "int") to str',
)
chunks = retrieve_chunks(request)
for chunk in chunks:
    print(chunk.chunk_id, chunk.file_name, chunk.content)
```

`retrieve_hits(request, top_k=4)` retains raw `RetrievalHit` objects with `id`,
`text`, `metadata`, and `distance` for score and text inspection. Smaller cosine
distances mean closer matches. `retrieve_chunks` applies an inclusive provisional
cutoff of **0.30**; override it with `max_distance`, or explicitly use `None` to
disable it. Four nearest neighbors do not necessarily provide relevant context.

On 2026-11-29, six queries were inspected against the 248 committed chunks from
`python-basics-sample-chapters.pdf` while the second PDF was still ingesting:

| Query | Top-four cosine distances | Text inspection |
| --- | --- | --- |
| String/integer concatenation TypeError | 0.204–0.243 | Explanation of concatenation failure and conversion with `str()`. |
| Undefined variable NameError | 0.236–0.281 | Variable assignment and case-sensitive names, including NameError examples. |
| List IndexError | 0.272–0.331 | Related string-index examples; no direct list example. |
| Sourdough recipe | 0.455–0.491 | Unrelated Python exercises and setup instructions. |
| Mars weather | 0.445–0.458 | Unrelated book notes and Python setup examples. |
| pandas column shape mismatch | 0.397–0.410 | Unrelated string slicing and conversion examples. |

The cutoff rejects the clearly unrelated examples in this small sample. The
list query shows why even a close match does not establish answer support.
This is a smoke-test calibration, not a validated relevance boundary; recheck
with labeled questions when ingestion completes or the model/corpus changes.
The generation client's documentation support checks are still needed.

An empty knowledge base or entirely filtered candidate set returns an empty list.
Embedding and database failures
propagate to the caller. The live API invokes this function before generation
and maps dependency failures into the public response envelope.

"""Embed troubleshooting input and retrieve the nearest PostgreSQL chunks."""

from contextlib import closing
from dataclasses import dataclass
import json
import math
from numbers import Real
import os
from pathlib import PurePosixPath
import re
from typing import Any

import psycopg2

from backend.ai_client import RetrievedChunk, get_embedding
from backend.models import AskRequest


MAX_QUERY_CHARS = 4_000
QUESTION_CHARS = 1_000
ERROR_CHARS = 1_000
CODE_CHARS = 1_800
# Provisional: calibrated on six queries against the first ingested PDF.
# Recheck against a labeled query set when the corpus or embedding model changes.
DEFAULT_MAX_DISTANCE = 0.30

SEARCH_SQL = """
SELECT id, text, metadata, embedding <=> %s::vector AS distance
FROM embeddings
WHERE embedding IS NOT NULL
  AND btrim(text) <> ''
  AND vector_norm(embedding) > 0
ORDER BY distance ASC
LIMIT %s
"""


@dataclass(frozen=True)
class RetrievalHit:
    id: str
    text: str
    metadata: dict[str, Any]
    distance: float


def _head_and_tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n...\n"
    head = (limit - len(marker)) // 2
    return text[:head] + marker + text[-(limit - len(marker) - head):]


def build_retrieval_query(request: AskRequest) -> str:
    """Reserve space for each field; prefer code around the last traceback line.

    The query is at most 4,000 characters. Traceback line numbers are a hint:
    when they do not fit the submitted snippet, retain its beginning and end.
    Submitted code is only treated as text.
    """
    code = request.code
    lines = code.splitlines()
    matches = re.findall(r'File "[^"]+", line (\d{1,6})\b', request.error)
    if matches:
        line = int(matches[-1]) - 1
        if 0 <= line < len(lines):
            # Reserve space for the referenced line before adding its neighbors.
            target = _head_and_tail(lines[line], CODE_CHARS)
            before, after = [], []
            remaining = CODE_CHARS - len(target)
            for offset in range(1, 6):
                for index, destination in ((line - offset, before), (line + offset, after)):
                    if 0 <= index < len(lines) and len(lines[index]) + 1 <= remaining:
                        destination.append((index, lines[index]))
                        remaining -= len(lines[index]) + 1
            code = "\n".join(text for _, text in sorted(before + [(line, target)] + after))

    query = (
        f"Question:\n{request.question.strip()[:QUESTION_CHARS]}\n\n"
        f"Error:\n{_head_and_tail(request.error.strip(), ERROR_CHARS)}\n\n"
        f"Code:\n{_head_and_tail(code.strip(), CODE_CHARS)}"
    )
    return query[:MAX_QUERY_CHARS]


def _vector_parameter(embedding: list[float]) -> str:
    if len(embedding) != 768:
        raise ValueError("Query embedding must have 768 dimensions")
    if any(isinstance(value, bool) or not isinstance(value, Real)
           or not math.isfinite(value) for value in embedding):
        raise ValueError("Query embedding must contain finite numbers")
    if not any(embedding):
        raise ValueError("A zero query embedding cannot support cosine search")
    # psycopg2 adapts lists as SQL arrays. A bound JSON array string can instead
    # be cast to pgvector without requiring a vector adapter or SQL interpolation.
    return json.dumps([float(value) for value in embedding], allow_nan=False)


def retrieve_hits(request: AskRequest, top_k: int = 4) -> list[RetrievalHit]:
    """Return up to top_k hits ordered by increasing cosine distance.

    An empty table returns []; embedding and database failures propagate to the
    caller so an outage is distinguishable from an empty knowledge base.
    """
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise ValueError("top_k must be an integer between 1 and 20")
    vector = _vector_parameter(get_embedding(build_retrieval_query(request)))
    with closing(psycopg2.connect(
        host=os.getenv("DB_HOST", "postgres"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=10000",
    )) as connection, connection:
        with connection.cursor() as cursor:
            cursor.execute(SEARCH_SQL, (vector, top_k))
            return [RetrievalHit(id=row[0], text=row[1], metadata=row[2] or {}, distance=float(row[3]))
                    for row in cursor.fetchall()]


def _source_basename(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    name = PurePosixPath(value.strip().replace("\\", "/")).name
    return name if name and name not in {".", ".."} else None


def retrieve_chunks(
    request: AskRequest, top_k: int = 4, *, max_distance: float | None = DEFAULT_MAX_DISTANCE,
) -> list[RetrievedChunk]:
    """Return generation-ready context, preserving nearest-first order.

    Raw scores and text remain available via retrieve_hits for calibration.
    max_distance, when supplied, applies an inclusive cosine-distance cutoff.
    Missing citation filenames and nonfinite scores are never passed to the AI.
    """
    if max_distance is not None and (
        isinstance(max_distance, bool) or not isinstance(max_distance, Real)
        or not math.isfinite(max_distance) or not 0 <= max_distance <= 2
    ):
        raise ValueError("max_distance must be a finite number between 0 and 2")

    chunks = []
    for hit in retrieve_hits(request, top_k):
        if not math.isfinite(hit.distance):
            continue
        if max_distance is not None and hit.distance > max_distance:
            continue
        metadata = hit.metadata if isinstance(hit.metadata, dict) else {}
        file_name = (_source_basename(metadata.get("file_name"))
                     or _source_basename(metadata.get("source")))
        if not file_name:
            continue
        fields = dict(chunk_id=hit.id, content=hit.text, file_name=file_name)
        title = metadata.get("title")
        if isinstance(title, str) and title.strip():
            fields["title"] = title.strip()
        chunks.append(RetrievedChunk(**fields))
    return chunks

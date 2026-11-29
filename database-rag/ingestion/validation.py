"""Validate embedding responses before any database writes."""

import math
from numbers import Real


def validate_embeddings(embeddings, expected_count):
    if len(embeddings) != expected_count:
        raise ValueError("Embedding count must match chunk count")
    for embedding in embeddings:
        if not isinstance(embedding, (list, tuple)) or len(embedding) != 768:
            raise ValueError("Each embedding must have 768 dimensions")
        if any(isinstance(value, bool) or not isinstance(value, Real)
               or not math.isfinite(value) for value in embedding):
            raise ValueError("Embedding values must be finite numbers")
        if not any(embedding):
            raise ValueError("Zero embeddings cannot support cosine retrieval")

from dataclasses import dataclass
from typing import List, Dict, Any
import hashlib #Creates IDs for chunks


@dataclass
class Chunk:
    text: str
    chunk_index: int
    start_char: int
    end_char: int
    metadata: Dict[str, Any]
    chunk_id: str = ""


class RecursiveCharacterChunker:
#Recursive chunker, breaks from
#Paragraphs -> Lines -> Sentences -> Phrases -> Words -> Characters
    def __init__(
        self,
        chunk_size=1000, #Chunks into 1000 characters
        chunk_overlap=200, #Has overlap to maintain context
        separators=None
    ):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

        self.separators = separators or [ #Chunk order
            "\n\n", "\n", ". ", "? ",
            "! ", "; ", ", ", " ", ""
        ]

    def chunk(self, text, metadata=None):

        if not text.strip(): #Checks for empty text
            return []

        metadata = metadata or {}

        splits = self._split_text(
            text,
            self.separators
        )

        chunks = []
        current = []
        length = 0
        start = 0
        pos = 0

        for part in splits:

            if (
                length + len(part) > self.chunk_size
                and current
            ):
                chunk_text = "".join(current)

                chunks.append(
                    self._build_chunk(
                        chunk_text,
                        len(chunks),
                        start,
                        metadata
                    )
                )

                overlap = self._get_overlap(current)

                current = [overlap] if overlap else []

                length = len(overlap)

                start = pos - length

            current.append(part)

            length += len(part)

            pos += len(part)

        if current:
            chunks.append(
                self._build_chunk(
                    "".join(current),
                    len(chunks),
                    start,
                    metadata
                )
            )

        return chunks

    def _build_chunk( #Creates chunk object
        self,
        text,
        index,
        start,
        metadata
    ):

        chunk_id = hashlib.sha256(
            (
                metadata.get("source", "")
                + str(index)
                + text
            ).encode()
        ).hexdigest()

        return Chunk(
            text=text,
            chunk_index=index,
            start_char=start,
            end_char=start + len(text),
            metadata={
                **metadata,
                "source_name": metadata.get("file_name", metadata.get("source", "")),
                "chunk_index": index,
                "start_char": start,
                "end_char": start + len(text),
                "ingestion_version": 2,
                "embedding_model": "nomic-embed-text",
            },
            chunk_id=chunk_id
        )

    def _split_text(self, text, separators):

        if not separators:
            return [text]

        sep = separators[0]

        if sep == "":
            return list(text)

        parts = text.split(sep)

        result = [
            p + sep if i < len(parts) - 1 else p
            for i, p in enumerate(parts)
        ]

        final = []

        for part in result:
            if (
                len(part) > self.chunk_size
                and len(separators) > 1
            ):
                final.extend(
                    self._split_text(
                        part,
                        separators[1:]
                    )
                )
            else:
                final.append(part)

        return final

    def _get_overlap(self, chunks):

        text = "".join(chunks)

        return (
            text
            if len(text) <= self.chunk_overlap
            else text[-self.chunk_overlap:]
        )
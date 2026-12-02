import json #For checkpoints
import logging
import time

from pathlib import Path
from datetime import datetime
from enum import Enum
from dataclasses import dataclass, field

from concurrent.futures import ( #Allows processing multiple documents
    ThreadPoolExecutor,
    as_completed
)

from typing import ( #Type hints
    List,
    Dict,
    Any,
    Optional,
    Callable
)


class DocumentStatus(Enum): #Processing outcomes
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ProcessingResult: #Stores result of processed document

    file_path: str #Location of document
    status: DocumentStatus #Success/failure state

    chunks_created: int = 0 #Chunk generation amount
    error_message: Optional[str] = None #Exception message

    processing_time_ms: float = 0

    metadata: Dict[str, Any] = field( #Metadata info
        default_factory=dict
    )


@dataclass
class BatchProgress: #Process progression tracking

    total_documents: int #Total file amount

    processed: int = 0 #Attempted processed files
    successful: int = 0 #Status counters
    failed: int = 0
    skipped: int = 0

    start_time: datetime = field( #Records when processing starts
        default_factory=datetime.now
    )

    @property
    def completion_percentage(self):

        if not self.total_documents:
            return 100.0

        return (
            self.processed / #Computes completion percent
            self.total_documents
        ) * 100

    @property
    def elapsed_seconds(self):

        return ( #Computes elasped time, subtracts current time from start time
            datetime.now() -
            self.start_time
        ).total_seconds()

    @property
    def documents_per_second(self):

        if self.elapsed_seconds == 0:
            return 0

        return ( #Computes documents being processed per second
            self.processed /
            self.elapsed_seconds
        )


class BatchProcessor:

    def __init__( #Dependencies!!!
        self,
        extractor_registry, #Extractor type for file type
        chunker, #Chunks document
        embedding_function, #Creates embeddings
        vector_store, #Stores vectors
        metadata_extractor=None, #Metadata for quicker query processing
        max_workers=4,
        batch_size=100,
        checkpoint_dir=None #Where checkpoints get saved
    ):

        self.registry = extractor_registry
        self.chunker = chunker
        self.embed = embedding_function
        self.vector_store = vector_store
        self.metadata_extractor = metadata_extractor

        self.max_workers = max_workers
        self.batch_size = batch_size
        self.checkpoint_dir = checkpoint_dir

        self.logger = logging.getLogger(__name__)

        self.results = []
        self.progress = None

    async def process_directory(
        self,
        directory,
        recursive=True,
        file_patterns=None,
        progress_callback=None
    ):

        documents = self._discover_documents( #Finds documents
            directory,
            recursive,
            file_patterns
        )


        self.progress = BatchProgress( #Checks progress
            total_documents=len(documents)
        )

        self.results = []

        for batch_start in range( #Processes batches
            0,
            len(documents),
            self.batch_size
        ):

            batch = documents[
                batch_start:
                batch_start + self.batch_size
            ]

            batch_results = await self._process_batch( #Singular batch process
                batch
            )

            self.results.extend(batch_results)

            for result in batch_results: #Updates progress stats

                self.progress.processed += 1

                if result.status == DocumentStatus.COMPLETED:
                    self.progress.successful += 1

                elif result.status == DocumentStatus.FAILED:
                    self.progress.failed += 1

                else:
                    self.progress.skipped += 1

            self._save_checkpoint()

            if progress_callback:
                progress_callback(
                    self.progress
                )

        return self.results

    async def _process_batch( #Processes documents together
        self,
        documents
    ):

        results = []

        with ThreadPoolExecutor( #Creates worker threads of 4
            max_workers=self.max_workers
        ) as executor:

            futures = {
                executor.submit(
                    self._process_single_document,
                    doc
                ): doc
                for doc in documents
            }

            for future in as_completed(
                futures
            ):
                results.append(
                    future.result()
                )

        return results

    def _process_single_document(
        self,
        file_path
    ):

        start = time.time() #Starts a timer

        try:

            extractor = ( #Gets extractor based on file type
                self.registry
                .get_extractor(file_path)
            )

            if not extractor: #Skips files that aren't supported

                return ProcessingResult(
                    file_path=str(file_path),
                    status=DocumentStatus.SKIPPED,
                    error_message="No extractor"
                )

            document = extractor.extract( #Extraction
                file_path
            )

            if not document.content.strip(): #Does not accept empty docs

                return ProcessingResult(
                    file_path=str(file_path),
                    status=DocumentStatus.FAILED,
                    error_message="Empty content"
                )

            metadata = { #Creates metadata
                "source": str(file_path),
                "title": document.metadata.get("title") or file_path.stem,
                "file_type": document.file_type
            }

            if self.metadata_extractor:

                enriched = (
                    self.metadata_extractor.extract(
                        content=document.content,
                        file_path=file_path,
                        document_metadata=document.metadata
                    )
                )

                metadata.update(
                    enriched.to_dict()
                )

            chunks = self.chunker.chunk( #Chunks document
                document.content,
                metadata=metadata
            )

            texts = [ #Saves the chunked text
                chunk.text
                for chunk in chunks
            ]

            if not chunks:
                raise ValueError("Document produced no chunks")

            ids = [chunk.chunk_id for chunk in chunks] #Gets chunk IDS
            if self.vector_store.document_is_current(str(file_path), ids):
                return ProcessingResult(
                    file_path=str(file_path),
                    status=DocumentStatus.SKIPPED, #Checks if document was embedded already and skips
                    chunks_created=len(chunks),
                )

            embeddings = self.embed(texts) #Generates embeddings

            self.vector_store.replace_document( #Embedding storage
                source=str(file_path),
                ids=[
                    chunk.chunk_id
                    for chunk in chunks
                ],
                embeddings=embeddings,
                texts=texts,
                metadatas=[
                    chunk.metadata
                    for chunk in chunks
                ]
            )

            self.logger.info("Stored %s: %d chunks", file_path.name, len(chunks)) #Logs
            return ProcessingResult(
                file_path=str(file_path),
                status=DocumentStatus.COMPLETED,
                chunks_created=len(chunks),
                processing_time_ms=(
                    time.time() - start
                ) * 1000
            )

        except Exception as exc: #Failure

            self.logger.exception(
                f"Error processing {file_path}"
            )

            return ProcessingResult(
                file_path=str(file_path),
                status=DocumentStatus.FAILED,
                error_message=str(exc)
            )

    def _discover_documents( #Finds the files
        self,
        directory,
        recursive,
        file_patterns
    ):

        patterns = file_patterns or [ #Searches for pdfs as default
            "*.pdf"
        ]

        docs = []

        for pattern in patterns:

            if recursive:
                docs.extend(
                    directory.rglob(pattern)
                )
            else:
                docs.extend(
                    directory.glob(pattern)
                )

        return sorted(set(docs))

    def _save_checkpoint(self): #Creates a json file that shows which files have been processed

        if not self.checkpoint_dir:
            return

        self.checkpoint_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        checkpoint = (
            self.checkpoint_dir /
            "processed_files.json"
        )

        processed = sorted({
            result.file_path
            for result in self.results
            if result.status in (DocumentStatus.COMPLETED, DocumentStatus.SKIPPED)
            and result.chunks_created > 0
        })

        temporary = checkpoint.with_suffix(".tmp")
        with open(
            temporary,
            "w"
        ) as file:

            json.dump(
                processed,
                file,
                indent=2
            )
        temporary.replace(checkpoint)

    def summary(self): #Shows current stats

        if not self.progress:
            return {}

        return {
            "processed":
                self.progress.processed,
            "successful":
                self.progress.successful,
            "failed":
                self.progress.failed,
            "skipped":
                self.progress.skipped
        }
"""Document ingestion pipeline: parse -> chunk -> embed -> store (TASK-202/203/301/302/303).

The pipeline only *orchestrates*; every step is an existing module:

* OpenAPI JSON/YAML -> :func:`parse_openapi` (TASK-202) -> endpoint rows and
                       :func:`chunk_specification` (TASK-301)
* Markdown          -> :func:`parse_markdown` (TASK-203) -> :func:`chunk_markdown`
* PDF               -> :func:`extract_pdf_text_async` (TASK-203) -> :func:`chunk_text` per page
* plain text        -> :func:`chunk_text`
* embeddings        -> the injected :class:`EmbeddingService` (TASK-302)
* storage           -> :class:`EndpointRepository` (TASK-204), :class:`ChunkRepository` (TASK-303)

Status lifecycle: ``PENDING -> PARSING -> INDEXING -> READY`` or ``FAILED``. Each transition
before ``READY`` is committed so a client polling the document sees the real stage. Everything
that makes a document searchable (endpoints, chunks, vectors) and the move to ``READY`` are
written in **one** transaction, so ``READY`` is never visible without its embeddings and a failed
write leaves nothing half-stored. Re-running the pipeline replaces the previous endpoints and
chunks, so retries never duplicate data.

On failure the document is marked ``FAILED`` with a curated message (the text of a domain error,
or a generic sentence for anything unexpected; never a stack trace, path or provider message) and
the original exception is re-raised. The staged file is kept so the document can be re-ingested.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Final

import aiofiles
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.database import get_session_factory
from app.core.exceptions import (
    DocumentNotFoundError,
    DocumentParsingError,
    DocuMindException,
    IngestionError,
)
from app.ingestion.markdown_parser import parse_markdown
from app.ingestion.openapi_parser import parse_openapi
from app.ingestion.pdf_parser import extract_pdf_text_async
from app.models.document import Document, DocumentFileType, DocumentStatus
from app.rag.chunking import (
    TokenCounter,
    chunk_markdown,
    chunk_specification,
    chunk_text,
)
from app.rag.embeddings import EmbeddingService
from app.repositories.chunk import ChunkRepository
from app.repositories.document import DocumentRepository
from app.repositories.endpoint import EndpointRepository
from app.schemas.chunk import Chunk
from app.schemas.endpoint import ParsedSpecification

logger = logging.getLogger(__name__)

MAX_ERROR_MESSAGE_LENGTH: Final[int] = 500
UNEXPECTED_ERROR_MESSAGE: Final[str] = "Ingestion failed because of an unexpected internal error."

IngestionJob = Callable[[str], Awaitable[None]]
"""Runs the pipeline for one document id on its own session (used as a background task)."""


class IngestionPipeline:
    """Ingests one persisted document. Owns the transaction of the session it is given."""

    def __init__(
        self,
        session: AsyncSession,
        embedder: EmbeddingService,
        *,
        documents: DocumentRepository | None = None,
        endpoints: EndpointRepository | None = None,
        chunks: ChunkRepository | None = None,
        counter: TokenCounter | None = None,
    ) -> None:
        self._session = session
        self._embedder = embedder
        self._documents = documents or DocumentRepository(session)
        self._endpoints = endpoints or EndpointRepository(session)
        self._chunks = chunks or ChunkRepository(session)
        self._counter = counter

    async def ingest(self, document_id: str) -> None:
        """Run the whole pipeline for ``document_id``.

        Raises:
            DocumentNotFoundError: no such document (nothing to mark as failed).
            DocuMindException: the step that failed (the document is then ``FAILED``).
            Exception: anything unexpected, re-raised after the document is marked ``FAILED``.
        """
        document = await self._documents.get(document_id)
        if document is None:
            raise DocumentNotFoundError("Document not found.", "DOCUMENT_NOT_FOUND")
        try:
            await self._run(document)
        except Exception as exc:
            await self._record_failure(document_id, exc)
            raise
        logger.info("document ingested", extra={"document_id": document_id})

    async def _run(self, document: Document) -> None:
        # Plain values: the ORM object is expired by a rollback, and must not be touched then.
        document_id, project_id, filename = document.id, document.project_id, document.filename
        file_type, storage_path = document.file_type, document.storage_path

        await self._set_status(document, DocumentStatus.PARSING)
        content = await _read_staged_file(storage_path)

        specification: ParsedSpecification | None = None
        if file_type in (DocumentFileType.OPENAPI_JSON, DocumentFileType.OPENAPI_YAML):
            specification = await run_in_threadpool(parse_openapi, content)
            if not specification.endpoints:
                raise DocumentParsingError(
                    "The OpenAPI document declares no operations to index.", "NO_ENDPOINTS"
                )
            chunks = await run_in_threadpool(
                chunk_specification,
                specification,
                project_id=project_id,
                document_id=document_id,
                source_filename=filename,
                counter=self._counter,
            )
        else:
            chunks = await self._chunk_unstructured(
                file_type, content, project_id, document_id, filename
            )
        if not chunks:
            raise IngestionError("The document contains no extractable text.", "EMPTY_DOCUMENT")

        await self._set_status(document, DocumentStatus.INDEXING)
        embeddings = await self._embedder.embed_chunks(chunks)

        # One transaction: replace endpoints + chunks and flip to READY together.
        endpoint_ids: dict[int, str] = {}
        await self._endpoints.delete_for_document(document_id)
        if specification is not None:
            rows = await self._endpoints.add_parsed_specification(document_id, specification)
            # ``chunk_specification`` yields exactly one chunk per endpoint, in endpoint order.
            endpoint_ids = {index: row.id for index, row in enumerate(rows)}
        await self._chunks.replace_for_document(document_id, chunks, embeddings, endpoint_ids)
        await self._documents.set_status(document, DocumentStatus.READY)
        await self._session.commit()

    async def _chunk_unstructured(
        self,
        file_type: DocumentFileType,
        content: bytes,
        project_id: str,
        document_id: str,
        filename: str,
    ) -> list[Chunk]:
        if file_type is DocumentFileType.MARKDOWN:
            parsed = await run_in_threadpool(parse_markdown, content)
            return await run_in_threadpool(
                chunk_markdown,
                parsed,
                project_id=project_id,
                document_id=document_id,
                source_filename=filename,
                counter=self._counter,
            )
        if file_type is DocumentFileType.PDF:
            pdf = await extract_pdf_text_async(content)
            text = "\n\n".join(page.text for page in pdf.pages if page.text)
        else:  # DocumentFileType.TEXT
            text = content.decode("utf-8", errors="replace")
        if not text.strip():
            return []
        return await run_in_threadpool(
            chunk_text,
            text,
            project_id=project_id,
            document_id=document_id,
            source_filename=filename,
            counter=self._counter,
        )

    async def _set_status(self, document: Document, status: DocumentStatus) -> None:
        await self._documents.set_status(document, status)
        await self._session.commit()

    async def _record_failure(self, document_id: str, error: Exception) -> None:
        """Roll back whatever the failed step wrote, then persist ``FAILED`` with a safe message."""
        message = _safe_message(error)
        if isinstance(error, DocuMindException):
            logger.warning(
                "document ingestion failed",
                extra={"document_id": document_id, "error_code": error.code},
            )
        else:
            logger.error(
                "document ingestion failed unexpectedly",
                extra={"document_id": document_id},
                exc_info=error,
            )
        await self._session.rollback()
        document = await self._documents.get(document_id)
        if document is None:  # deleted while it was being processed
            return
        await self._documents.set_status(document, DocumentStatus.FAILED, message)
        await self._session.commit()


def _safe_message(error: Exception) -> str:
    if isinstance(error, DocuMindException):
        return error.message[:MAX_ERROR_MESSAGE_LENGTH]
    return UNEXPECTED_ERROR_MESSAGE


async def _read_staged_file(storage_path: str) -> bytes:
    try:
        async with aiofiles.open(storage_path, "rb") as handle:
            return await handle.read()
    except FileNotFoundError:
        raise IngestionError(
            "The uploaded file is no longer available.", "STAGED_FILE_MISSING"
        ) from None
    except OSError:
        raise IngestionError(
            "The uploaded file could not be read.", "STAGED_FILE_UNREADABLE"
        ) from None


def create_ingestion_job(embedder_factory: Callable[[], EmbeddingService]) -> IngestionJob:
    """Build the background job: a fresh session and pipeline per document.

    The job is the outermost boundary of a background task, so it logs and ends here rather than
    raising into nothing; the failure is already recorded on the document.
    """

    async def job(document_id: str) -> None:
        async with get_session_factory()() as session:
            pipeline = IngestionPipeline(session, embedder_factory())
            try:
                await pipeline.ingest(document_id)
            except Exception:
                logger.exception(
                    "background ingestion ended in failure", extra={"document_id": document_id}
                )

    return job

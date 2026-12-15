"""Stores embedded chunks in ``document_chunks`` (TASK-303 table).

Works on the session it is given and never commits: the caller owns the transaction, so chunk
replacement and the document's status change can be committed together.
"""

import logging
from collections.abc import Mapping, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.exceptions import PersistenceError
from app.models.chunk import EMBEDDING_DIMENSIONS, DocumentChunk
from app.rag.embeddings import Embedding
from app.schemas.chunk import Chunk

logger = logging.getLogger(__name__)


class ChunkRepository:
    """Writes the ``document_chunks`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_for_document(
        self,
        document_id: str,
        chunks: Sequence[Chunk],
        embeddings: Sequence[Embedding],
        endpoint_ids: Mapping[int, str] | None = None,
    ) -> int:
        """Replace all chunks of ``document_id`` with ``chunks`` (and their ``embeddings``).

        Deleting first makes ingestion idempotent: a retry never leaves duplicate chunks, and
        ``(document_id, chunk_index)`` stays unique. ``endpoint_ids`` maps a chunk's index to the
        catalog endpoint it describes. The tenant (``project_id``) is taken from each chunk's
        metadata envelope, which the chunker filled from the document. Returns the number stored.

        Raises:
            PersistenceError: the inputs are inconsistent or the database rejected the write.
        """
        if len(chunks) != len(embeddings):
            raise PersistenceError("Chunk and embedding counts differ.", "CHUNK_STORE_MISMATCH")
        if any(len(vector) != EMBEDDING_DIMENSIONS for vector in embeddings):
            raise PersistenceError("Unexpected embedding size.", "CHUNK_STORE_MISMATCH")
        if any(chunk.metadata.document_id != document_id for chunk in chunks):
            raise PersistenceError("Chunk belongs to another document.", "CHUNK_STORE_MISMATCH")
        links = endpoint_ids or {}
        rows = [
            DocumentChunk(
                project_id=chunk.metadata.project_id,
                document_id=document_id,
                endpoint_id=links.get(index),
                chunk_index=index,
                chunk_type=chunk.metadata.chunk_type,
                content=chunk.content,
                token_count=chunk.metadata.token_count,
                chunk_metadata=chunk.metadata.model_dump(mode="json"),
                embedding=vector,
            )
            for index, (chunk, vector) in enumerate(zip(chunks, embeddings, strict=True))
        ]
        try:
            await self._session.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
            self._session.add_all(rows)
            await self._session.flush()
        except SQLAlchemyError as exc:
            logger.exception(
                "failed to store chunks",
                extra={"document_id": document_id, "chunk_count": len(rows)},
            )
            raise PersistenceError("Failed to store document chunks.") from exc
        return len(rows)

    async def get_in_project(self, project_id: str, chunk_id: str) -> DocumentChunk | None:
        """The chunk with ``chunk_id`` if it belongs to ``project_id``, else ``None``.

        The project filter is part of the query, so another tenant's chunk is indistinguishable
        from a missing one. The embedding column is not loaded.
        """
        try:
            result = await self._session.execute(
                select(DocumentChunk)
                .options(defer(DocumentChunk.embedding))
                .where(DocumentChunk.id == chunk_id, DocumentChunk.project_id == project_id)
            )
        except SQLAlchemyError as exc:
            logger.exception("Chunk lookup failed")
            raise PersistenceError("Could not read the chunk.", "CHUNK_READ_FAILED") from exc
        return result.scalar_one_or_none()

"""Access to the ``documents`` table (TASK-204 model).

Works on the session it is given and never commits: the caller owns the transaction. After a
:class:`PersistenceError` the session's transaction is unusable until the caller rolls back.
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PersistenceError
from app.models.document import Document, DocumentFileType, DocumentStatus

logger = logging.getLogger(__name__)


class DocumentRepository:
    """Reads and writes the ``documents`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        project_id: str,
        filename: str,
        file_type: DocumentFileType,
        storage_path: str,
        content_hash: str | None = None,
    ) -> Document:
        """Insert a ``PENDING`` document and flush, so its id and timestamps are populated.

        Raises:
            PersistenceError: the database rejected the write (e.g. unknown project).
        """
        document = Document(
            project_id=project_id,
            filename=filename,
            file_type=file_type,
            storage_path=storage_path,
            content_hash=content_hash,
            status=DocumentStatus.PENDING,
        )
        self._session.add(document)
        await self._flush("Failed to save the document.", project_id=project_id)
        return document

    async def get(self, document_id: str) -> Document | None:
        """Return the document, or ``None``. Reloads the row, so state is never stale.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            return await self._session.get(Document, document_id, populate_existing=True)
        except SQLAlchemyError as exc:
            logger.exception("document lookup failed", extra={"document_id": document_id})
            raise PersistenceError("Failed to load the document.") from exc

    async def list_for_project(self, project_id: str) -> list[Document]:
        """Return a project's documents, newest first.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            result = await self._session.scalars(
                select(Document)
                .where(Document.project_id == project_id)
                .order_by(Document.created_at.desc(), Document.id)
            )
            return list(result)
        except SQLAlchemyError as exc:
            logger.exception("document listing failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to list documents.") from exc

    async def find_by_filename(self, project_id: str, filename: str) -> Document | None:
        """Return the project's document with this filename (the newest one), if any.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            found: Document | None = await self._session.scalar(
                select(Document)
                .where(Document.project_id == project_id, Document.filename == filename)
                .order_by(Document.created_at.desc())
                .limit(1)
            )
        except SQLAlchemyError as exc:
            logger.exception("document lookup failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to look up the document.") from exc
        return found

    async def find_by_content_hash(self, project_id: str, content_hash: str) -> Document | None:
        """Return a non-failed document of the project with identical content, if any.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            found: Document | None = await self._session.scalar(
                select(Document)
                .where(
                    Document.project_id == project_id,
                    Document.content_hash == content_hash,
                    Document.status != DocumentStatus.FAILED,
                )
                .order_by(Document.created_at.desc())
                .limit(1)
            )
        except SQLAlchemyError as exc:
            logger.exception("document lookup failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to look up the document.") from exc
        return found

    async def set_status(
        self, document: Document, status: DocumentStatus, error_message: str | None = None
    ) -> None:
        """Move ``document`` to ``status`` and flush. ``error_message`` is cleared unless given.

        Raises:
            PersistenceError: the database rejected the write.
        """
        document.status = status
        document.error_message = error_message
        await self._flush("Failed to update the document status.", document_id=document.id)

    async def delete(self, document: Document) -> None:
        """Delete the document; its endpoints and chunks go with it (ON DELETE CASCADE).

        Raises:
            PersistenceError: the database rejected the write.
        """
        await self._session.delete(document)
        await self._flush("Failed to delete the document.", document_id=document.id)

    async def _flush(self, message: str, **context: str) -> None:
        try:
            await self._session.flush()
        except SQLAlchemyError as exc:
            logger.exception("document write failed", extra=context)
            raise PersistenceError(message) from exc

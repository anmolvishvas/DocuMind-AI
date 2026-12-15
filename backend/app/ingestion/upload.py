"""Registers an uploaded file as a persisted document of a project.

Order of work (cheapest and safest first): the project must exist, the filename must not clash,
then the file is validated and staged (TASK-201), then the ``PENDING`` document row is committed.
If anything after staging fails, the staged file is removed, so no orphan file is left behind.
Ingestion itself (parse/chunk/embed/store) is the pipeline's job and runs afterwards.
"""

import logging
from pathlib import Path
from typing import Final

import aiofiles.os
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateDocumentError, ProjectNotFoundError
from app.ingestion.validator import SupportsAsyncRead, UploadValidator, sanitize_filename
from app.models.document import Document, DocumentFileType, DocumentStatus
from app.repositories.document import DocumentRepository
from app.repositories.project import ProjectRepository

logger = logging.getLogger(__name__)

_FILE_TYPES: Final[dict[str, DocumentFileType]] = {
    ".json": DocumentFileType.OPENAPI_JSON,
    ".yaml": DocumentFileType.OPENAPI_YAML,
    ".yml": DocumentFileType.OPENAPI_YAML,
    ".pdf": DocumentFileType.PDF,
    ".md": DocumentFileType.MARKDOWN,
    ".txt": DocumentFileType.TEXT,
}


class DocumentUploadService:
    """Validates, stages and records an upload. Owns the transaction of the given session."""

    def __init__(
        self,
        session: AsyncSession,
        validator: UploadValidator,
        *,
        projects: ProjectRepository | None = None,
        documents: DocumentRepository | None = None,
    ) -> None:
        self._session = session
        self._validator = validator
        self._projects = projects or ProjectRepository(session)
        self._documents = documents or DocumentRepository(session)

    async def register(
        self,
        project_id: str,
        file: SupportsAsyncRead,
        filename: str | None,
        content_type: str | None,
    ) -> Document:
        """Store ``file`` for ``project_id`` and return its committed ``PENDING`` document.

        A project cannot hold two documents with the same filename or the same content: that would
        index the same endpoints twice. A previous upload of that name that ``FAILED`` is replaced
        instead.

        Raises:
            ProjectNotFoundError: the project does not exist.
            DuplicateDocumentError: a non-failed document has this filename (HTTP 409).
            InvalidUploadError / FileTooLargeError: TASK-201 validation failed.
            PersistenceError: the database rejected the write.
        """
        if await self._projects.get(project_id) is None:
            raise ProjectNotFoundError()
        previous = await self._documents.find_by_filename(project_id, sanitize_filename(filename))
        if previous is not None and previous.status is not DocumentStatus.FAILED:
            raise DuplicateDocumentError()
        replaced_path = previous.storage_path if previous is not None else None

        staged = await self._validator.validate_and_stage(file, filename, content_type)
        # The same bytes under another name would index every endpoint twice. A failed document
        # is ignored by the lookup; the one being replaced (same filename) is not a duplicate.
        same_content = await self._documents.find_by_content_hash(project_id, staged.content_hash)
        if same_content is not None and (previous is None or same_content.id != previous.id):
            await _remove_file(staged.staged_path)
            raise DuplicateDocumentError(
                f'This file is identical to "{same_content.filename}", which is already in the '
                "project.",
                "DOCUMENT_CONTENT_EXISTS",
            )
        try:
            document = await self._documents.add(
                project_id,
                staged.original_filename,
                _FILE_TYPES[staged.extension],
                str(staged.staged_path),
                staged.content_hash,
            )
            if previous is not None:
                await self._documents.delete(previous)
            await self._session.commit()
        except BaseException:
            await self._session.rollback()
            await _remove_file(staged.staged_path)
            raise
        if replaced_path is not None:
            await _remove_file(Path(replaced_path))
        return document


async def _remove_file(path: Path) -> None:
    try:
        await aiofiles.os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        # Never mask the original error; the path is internal, so only the type is logged.
        logger.warning("failed to remove staged file", extra={"error_type": "OSError"})

"""Document routes: project-linked upload and ingestion status.

NOTE: the application has no authentication layer yet, so access is not checked against an owner.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import DocumentNotFoundError
from app.core.llm import get_openai_client
from app.ingestion.pipeline import IngestionJob, create_ingestion_job
from app.ingestion.upload import DocumentUploadService
from app.ingestion.validator import UploadValidator
from app.rag.embeddings import EmbeddingService, OpenAIEmbeddingService
from app.repositories.document import DocumentRepository
from app.schemas.document import DocumentResponse

router = APIRouter(prefix="/documents", tags=["documents"])

# Project ids are UUID strings (``generate_uuid``); anything else cannot name a project.
UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def get_upload_validator() -> UploadValidator:
    """Build the validator from application settings (overridable in tests)."""
    settings = get_settings()
    return UploadValidator(settings.document_storage_dir, settings.max_upload_size_bytes)


def get_embedding_service() -> EmbeddingService:
    """Embedding service on the shared OpenAI client (replaced in tests)."""
    settings = get_settings()
    return OpenAIEmbeddingService(
        get_openai_client(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
    )


def get_ingestion_job() -> IngestionJob:
    """The background ingestion job (replaced in tests)."""
    return create_ingestion_job(get_embedding_service)


@router.post("/upload", status_code=201)
async def upload_document(
    file: UploadFile,
    project_id: Annotated[str, Form(pattern=UUID_PATTERN, description="Target project id.")],
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_db),  # noqa: B008
    validator: UploadValidator = Depends(get_upload_validator),  # noqa: B008
    ingest: IngestionJob = Depends(get_ingestion_job),  # noqa: B008
) -> DocumentResponse:
    """Store an upload for a project and start ingesting it in the background.

    Responds 201 with the committed document in status ``PENDING``; poll
    ``GET /api/v1/documents/{id}`` for ``PARSING`` / ``INDEXING`` / ``READY`` / ``FAILED``.

    Errors: 400 invalid file, 404 unknown project, 409 duplicate filename, 413 too large,
    422 missing or malformed ``project_id``.
    """
    document = await DocumentUploadService(session, validator).register(
        project_id, file, file.filename, file.content_type
    )
    response = DocumentResponse.model_validate(document)
    background_tasks.add_task(ingest, document.id)
    return response


@router.get("/{document_id}")
async def get_document(
    document_id: str,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> DocumentResponse:
    """Return a document's ingestion status, or 404."""
    document = await DocumentRepository(session).get(document_id)
    if document is None:
        raise DocumentNotFoundError("Document not found.", "DOCUMENT_NOT_FOUND")
    return DocumentResponse.model_validate(document)

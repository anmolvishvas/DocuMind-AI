"""Document upload and status DTOs."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.models.document import DocumentFileType, DocumentStatus


class DocumentResponse(BaseModel):
    """A document and its ingestion state. Never includes filesystem paths or embeddings.

    ``status`` follows the ingestion lifecycle: ``PENDING`` (stored, waiting for the pipeline),
    ``PARSING``, ``INDEXING`` (chunking, embedding and storing), ``READY`` (searchable) and
    ``FAILED`` (see ``error_message``). The stages are real pipeline stages, not progress
    percentages.
    """

    model_config = ConfigDict(strict=True, from_attributes=True)

    id: str = Field(description="Document identifier (UUID string).")
    project_id: str = Field(description="Project the document belongs to.")
    filename: str = Field(description="Sanitised original filename supplied by the client.")
    file_type: DocumentFileType = Field(description="Detected document kind.")
    status: DocumentStatus = Field(description="Current ingestion status.")
    error_message: str | None = Field(
        description="Safe, human-readable failure reason; set only when status is FAILED."
    )
    created_at: datetime = Field(description="When the upload was accepted (UTC).")
    updated_at: datetime = Field(description="When the status last changed (UTC).")

    @computed_field(description="When ingestion finished (READY or FAILED); null while running.")  # type: ignore[prop-decorator]
    @property
    def completed_at(self) -> datetime | None:
        if self.status in (DocumentStatus.READY, DocumentStatus.FAILED):
            return self.updated_at
        return None

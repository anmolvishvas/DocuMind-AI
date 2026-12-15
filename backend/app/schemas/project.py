"""Project API DTOs."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_PROJECT_NAME_LENGTH = 255  # ``projects.name`` is VARCHAR(255)


class ProjectCreate(BaseModel):
    """Request body of ``POST /api/v1/projects``."""

    model_config = ConfigDict(strict=True, from_attributes=True, extra="forbid")

    name: str = Field(
        max_length=MAX_PROJECT_NAME_LENGTH,
        description="Project name; surrounding space is trimmed.",
    )
    description: str | None = Field(default=None, description="Optional free-text description.")

    @field_validator("name", mode="after")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped

    @field_validator("description", mode="after")
    @classmethod
    def _blank_description_is_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class ProjectResponse(BaseModel):
    """A project as returned by the API."""

    model_config = ConfigDict(strict=True, from_attributes=True)

    id: str = Field(description="Project identifier (UUID string).")
    name: str = Field(description="Project name.")
    description: str | None = Field(description="Optional description.")
    created_at: datetime = Field(description="Creation timestamp (UTC).")
    updated_at: datetime = Field(description="Last modification timestamp (UTC).")

"""Chat request and completion DTOs (docs/ARCHITECTURE.md section 5)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_QUERY_LENGTH = 4000


class ChatRequest(BaseModel):
    """A question about one project's documentation."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=MAX_QUERY_LENGTH, description="The user's question.")
    project_id: str = Field(min_length=1, max_length=36, description="Project to search.")

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            msg = "must not be blank"
            raise ValueError(msg)
        return value


class Citation(BaseModel):
    """A retrieved chunk the answer cites. Every field comes from the chunk, never the model."""

    model_config = ConfigDict(frozen=True)

    document_id: str = Field(description="Document the chunk belongs to.")
    document_filename: str = Field(description="Original uploaded filename.")
    http_method: str | None = Field(default=None, description="HTTP method, if the chunk has one.")
    route_path: str | None = Field(
        default=None, description="API route path, if the chunk has one."
    )
    chunk_id: str = Field(description="Unique id of the cited document chunk.")


class TokenUsagePayload(BaseModel):
    """Provider-reported token usage."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatDone(BaseModel):
    """The final SSE event of a completed answer."""

    done: Literal[True] = True
    usage: TokenUsagePayload | None = None
    citations: list[Citation] = Field(default_factory=list)


class ChunkSource(BaseModel):
    """The stored chunk a :class:`Citation` points at, for the citation source drawer.

    Metadata comes from the chunk's own envelope, exactly as :class:`Citation` does.
    """

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    document_id: str
    document_filename: str
    http_method: str | None = None
    route_path: str | None = None
    content: str = Field(description="The exact stored chunk text.")

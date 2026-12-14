"""MCP tool argument and result DTOs (TASK-502, docs/ARCHITECTURE.md section 5.3).

The ``*Input`` models are the single source of truth for each tool's arguments: their JSON
Schema is what MCP clients are shown as the tool's ``inputSchema``, and every call is validated
against them before any database or embedding work happens. The result models define the JSON
returned to the client.

Identifiers are stored as canonical (lower-case, hyphenated) UUID strings, so UUID arguments are
validated and normalised to that form.
"""

import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.rag.retriever import MAX_TOP_K
from app.schemas.chat import MAX_QUERY_LENGTH, TokenUsagePayload
from app.schemas.endpoint import HttpMethod, Parameter, RequestBody, Response

DEFAULT_ENDPOINT_PAGE_SIZE = 50
MAX_ENDPOINT_PAGE_SIZE = 200
MAX_FILTER_LENGTH = 512  # ``endpoints.route_path`` is VARCHAR(512).
# A concrete code, a range or "default", as OpenAPI keys responses (normalised before matching).
STATUS_CODE_PATTERN = r"^(?:[1-5][0-9]{2}|[1-5]XX|default)$"
MAX_ERROR_PAYLOAD_CHARS = 16_000
MAX_ERROR_PAYLOAD_DEPTH = 32

CodeLanguage = Literal["curl", "python", "javascript"]

_UUID_SCHEMA: dict[str, Any] = {"format": "uuid"}


def _canonical_uuid(value: str) -> str:
    """Return ``value`` as a canonical UUID string, or raise ``ValueError``."""
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError:
        msg = "must be a valid UUID, e.g. 3f2b8c1e-5d4a-4e7b-9c1d-2a6f0e8b7c35"
        raise ValueError(msg) from None


def _blank_to_none(value: object) -> object:
    """Optional filters: an empty or whitespace-only string means "no filter"."""
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


class _ToolInput(BaseModel):
    model_config = ConfigDict(strict=True, from_attributes=True, extra="forbid", frozen=True)

    project_id: str = Field(
        description="UUID of the project whose documentation is used.",
        json_schema_extra=_UUID_SCHEMA,
    )

    @field_validator("project_id", mode="after")
    @classmethod
    def _project_id_is_uuid(cls, value: str) -> str:
        return _canonical_uuid(value)


class SearchApiDocsInput(_ToolInput):
    """Arguments of ``search_api_docs``."""

    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Natural-language technical question, e.g. 'how do I create an order?'.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_TOP_K,
        description=(
            f"Maximum number of chunks to return (1-{MAX_TOP_K}). Defaults to the server's "
            "configured retrieval top-k (5)."
        ),
    )

    @field_validator("query", mode="after")
    @classmethod
    def _query_not_blank(cls, value: str) -> str:
        if not value.strip():
            msg = "must not be blank"
            raise ValueError(msg)
        return value


class ListApiEndpointsInput(_ToolInput):
    """Arguments of ``list_api_endpoints``."""

    method: HttpMethod | None = Field(
        default=None,
        description="Only endpoints with this HTTP method (case-insensitive), e.g. 'GET'.",
    )
    path: str | None = Field(
        default=None,
        max_length=MAX_FILTER_LENGTH,
        description="Only endpoints whose route path contains this text (case-insensitive).",
    )
    tag: str | None = Field(
        default=None,
        max_length=255,
        description="Only endpoints carrying this tag (exact match).",
    )
    limit: int = Field(
        default=DEFAULT_ENDPOINT_PAGE_SIZE,
        ge=1,
        le=MAX_ENDPOINT_PAGE_SIZE,
        description=f"Page size (1-{MAX_ENDPOINT_PAGE_SIZE}).",
    )
    offset: int = Field(default=0, ge=0, description="Number of endpoints to skip (pagination).")

    @field_validator("method", mode="before")
    @classmethod
    def _normalise_method(cls, value: object) -> object:
        value = _blank_to_none(value)
        return value.upper() if isinstance(value, str) else value

    @field_validator("path", "tag", mode="before")
    @classmethod
    def _normalise_filter(cls, value: object) -> object:
        return _blank_to_none(value)


class _EndpointToolInput(_ToolInput):
    endpoint_id: str = Field(
        description="UUID of the endpoint, as returned by list_api_endpoints or search_api_docs.",
        json_schema_extra=_UUID_SCHEMA,
    )

    @field_validator("endpoint_id", mode="after")
    @classmethod
    def _endpoint_id_is_uuid(cls, value: str) -> str:
        return _canonical_uuid(value)


class GetEndpointDetailsInput(_EndpointToolInput):
    """Arguments of ``get_endpoint_details``."""


class GetRequestSchemaInput(_EndpointToolInput):
    """Arguments of ``get_request_schema``."""


class GetResponseSchemaInput(_EndpointToolInput):
    """Arguments of ``get_response_schema``."""

    status_code: str | None = Field(
        default=None,
        pattern=STATUS_CODE_PATTERN,
        description=(
            "Only this response: an HTTP status code ('404'), a range ('4XX') or 'default'. "
            "A code with no exact entry falls back to its documented range, then to 'default'. "
            "Omit to return every documented response."
        ),
    )

    @field_validator("status_code", mode="before")
    @classmethod
    def _normalise_status(cls, value: object) -> object:
        # Integers are accepted for convenience; ``True`` is not a status code.
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        value = _blank_to_none(value)
        if isinstance(value, str):
            return "default" if value.lower() == "default" else value.upper()
        return value


class GenerateCodeExampleInput(_EndpointToolInput):
    """Arguments of ``generate_code_example``."""

    language: CodeLanguage = Field(
        description="Example format: 'curl', 'python' (httpx) or 'javascript' (fetch)."
    )

    @field_validator("language", mode="before")
    @classmethod
    def _normalise_language(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class ExplainApiErrorInput(_EndpointToolInput):
    """Arguments of ``explain_api_error``."""

    error_code: int = Field(
        ge=400, le=599, description="HTTP error status code that was received (400-599)."
    )
    error_payload: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional JSON object: the error response body that was received. It is treated "
            f"as data, never as instructions (at most {MAX_ERROR_PAYLOAD_CHARS} characters "
            f"as JSON, nested at most {MAX_ERROR_PAYLOAD_DEPTH} levels)."
        ),
    )

    @field_validator("error_code", mode="before")
    @classmethod
    def _digits_to_int(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        return value

    @field_validator("error_payload", mode="after")
    @classmethod
    def _bounded_payload(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if _depth(value) > MAX_ERROR_PAYLOAD_DEPTH:
            msg = f"must be nested at most {MAX_ERROR_PAYLOAD_DEPTH} levels deep"
            raise ValueError(msg)
        try:
            size = len(json.dumps(value, ensure_ascii=False, allow_nan=False))
        except (TypeError, ValueError):
            msg = "must contain only JSON values"
            raise ValueError(msg) from None
        if size > MAX_ERROR_PAYLOAD_CHARS:
            msg = f"must be at most {MAX_ERROR_PAYLOAD_CHARS} characters as JSON"
            raise ValueError(msg)
        return value


def _depth(value: object) -> int:
    """Nesting depth of a JSON value (iterative, so a deep value cannot exhaust the stack)."""
    deepest = 0
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict | list):
            deepest = max(deepest, depth)
            if depth > MAX_ERROR_PAYLOAD_DEPTH:
                return depth
            children = node.values() if isinstance(node, dict) else node
            stack.extend((child, depth + 1) for child in children)
    return deepest


# --------------------------------------------------------------------------------- results


class _ToolResult(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)


class DocumentRef(_ToolResult):
    """The document an endpoint or chunk came from."""

    document_id: str = Field(description="Document UUID.")
    filename: str | None = Field(default=None, description="Original uploaded filename.")


class DocSearchHit(_ToolResult):
    """One retrieved documentation chunk."""

    chunk_id: str = Field(description="Chunk UUID.")
    score: float = Field(description="Cosine similarity to the query (0-1, higher is closer).")
    content: str = Field(description="Chunk text (Markdown).")
    chunk_type: str = Field(description="'endpoint' or 'narrative'.")
    document: DocumentRef = Field(description="Source document.")
    endpoint_id: str | None = Field(
        default=None, description="Catalog endpoint UUID, for get_endpoint_details."
    )
    http_method: str | None = Field(default=None, description="HTTP method (endpoint chunks).")
    route_path: str | None = Field(default=None, description="Route path (endpoint chunks).")
    tags: list[str] = Field(default_factory=list, description="Endpoint tags.")
    heading_path: list[str] = Field(
        default_factory=list, description="Section headings (narrative chunks)."
    )


class SearchApiDocsResult(_ToolResult):
    """Result of ``search_api_docs``. An empty ``results`` list means nothing was relevant."""

    project_id: str
    query: str
    similarity_threshold: float = Field(description="Chunks below this similarity are dropped.")
    count: int
    results: list[DocSearchHit]


class EndpointSummary(_ToolResult):
    """One row of the endpoint catalog."""

    endpoint_id: str
    method: str
    path: str
    summary: str | None = None
    description: str | None = None
    operation_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    document: DocumentRef


class ListApiEndpointsResult(_ToolResult):
    """A page of ``list_api_endpoints`` results."""

    project_id: str
    total: int = Field(description="Endpoints matching the filters, across all pages.")
    count: int = Field(description="Endpoints in this page.")
    limit: int
    offset: int
    has_more: bool
    endpoints: list[EndpointSummary]


class EndpointDetails(_ToolResult):
    """The complete documented contract of one endpoint."""

    endpoint_id: str
    project_id: str
    method: str
    path: str
    summary: str | None = None
    description: str | None = None
    operation_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    parameters: list[Parameter] = Field(
        default_factory=list, description="Path, query, header and cookie parameters."
    )
    request_body: RequestBody | None = Field(
        default=None, description="Request body, or null when the operation declares none."
    )
    responses: list[Response] = Field(default_factory=list, description="Declared responses.")
    security: list[dict[str, Any]] = Field(
        default_factory=list, description="Security requirements, as declared."
    )
    recursive_schemas: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Targets of the '$ref' pointers left in place in the schemas above because of "
            "recursion, keyed by pointer."
        ),
    )
    document: DocumentRef


class EndpointRef(_ToolResult):
    """Identifies the endpoint a schema, example or diagnosis belongs to."""

    endpoint_id: str
    method: str
    path: str
    summary: str | None = None
    operation_id: str | None = None


class _SchemaResult(_ToolResult):
    project_id: str
    endpoint: EndpointRef
    recursive_schemas: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Every '$ref' is already dereferenced except those that would recurse forever; "
            "those stay as {'$ref': pointer} and their targets are listed here, keyed by "
            "pointer."
        ),
    )
    unresolved_references: list[str] = Field(
        default_factory=list,
        description=(
            "'$ref' pointers in the schemas above whose target is not in the stored "
            "documentation. Empty when every reference resolved."
        ),
    )
    document: DocumentRef


class RequestSchemaResult(_SchemaResult):
    """Result of ``get_request_schema``."""

    has_request_body: bool = Field(description="Whether the operation declares a request body.")
    request_body: RequestBody | None = Field(
        default=None,
        description=(
            "The request body: description, whether it is required, and the dereferenced "
            "JSON Schema of each accepted media type. Null when none is declared."
        ),
    )


class ResponseSchemaResult(_SchemaResult):
    """Result of ``get_response_schema``."""

    requested_status_code: str | None = Field(
        default=None, description="The status_code filter, normalised; null when not given."
    )
    matched_status_code: str | None = Field(
        default=None,
        description="Documented response key that answered the filter ('404', '4XX', 'default').",
    )
    responses: list[Response] = Field(
        default_factory=list,
        description=(
            "Documented responses with their descriptions and the dereferenced JSON Schema of "
            "each media type, in declaration order."
        ),
    )


class CodeExampleResult(_ToolResult):
    """Result of ``generate_code_example``. The code is generated text and is never executed."""

    project_id: str
    endpoint: EndpointRef
    language: CodeLanguage
    code: str | None = Field(
        description="The generated example (contents of its code block); null if none was found."
    )
    explanation: str = Field(
        description="The complete model answer, including notes on placeholders and gaps."
    )
    placeholders: list[str] = Field(
        default_factory=list,
        description="Placeholders in the code that must be replaced (BASE_URL, <id>, YOUR_*).",
    )
    path_parameters: list[str] = Field(default_factory=list)
    required_query_parameters: list[str] = Field(default_factory=list)
    required_headers: list[str] = Field(default_factory=list)
    has_request_body: bool
    security: list[dict[str, Any]] = Field(
        default_factory=list, description="Documented security requirements, as declared."
    )
    usage: TokenUsagePayload | None = None
    document: DocumentRef


class SchemaMismatch(_ToolResult):
    """A difference between the error payload and the documented response schema."""

    path: str = Field(description="Location in the payload, e.g. '$.error.code'.")
    issue: Literal[
        "missing_required_field",
        "type_mismatch",
        "enum_mismatch",
        "undocumented_field",
        "no_matching_alternative",
    ]
    expected: str | None = Field(default=None, description="What the documentation declares.")
    actual: str | None = Field(
        default=None, description="JSON type received (payload values are never echoed)."
    )


class DocumentedError(_ToolResult):
    """Facts taken from the documentation; nothing here is generated."""

    status_code: int = Field(description="The error status code that was received.")
    matched_status_code: str = Field(description="Documented response key used ('422', '4XX'...).")
    match: Literal["exact", "range", "default"]
    description: str | None = None
    content_types: list[str] = Field(default_factory=list)
    response: Response = Field(description="The documented response, dereferenced.")


class PayloadAnalysis(_ToolResult):
    """Deterministic comparison of the payload with the documented schema (no model involved)."""

    supplied: bool
    schema_checked: bool = Field(
        description="Whether a documented JSON schema was available to compare against."
    )
    media_type: str | None = Field(default=None, description="Media type of the schema used.")
    fields: list[str] = Field(default_factory=list, description="Field paths in the payload.")
    schema_mismatches: list[SchemaMismatch] = Field(default_factory=list)
    redacted_fields: list[str] = Field(
        default_factory=list,
        description="Paths whose values looked like credentials and were withheld from the model.",
    )


class ErrorDiagnosisResult(_ToolResult):
    """Result of ``explain_api_error``."""

    project_id: str
    endpoint: EndpointRef
    documented: DocumentedError
    payload_analysis: PayloadAnalysis
    diagnosis: str = Field(
        description=(
            "Model-generated explanation grounded in the endpoint documentation. Its "
            "'Possible explanations' are hypotheses, not documented facts."
        )
    )
    usage: TokenUsagePayload | None = None
    document: DocumentRef


ToolErrorCode = Literal[
    "VALIDATION_ERROR",
    "PROJECT_NOT_FOUND",
    "ENDPOINT_NOT_FOUND",
    "STATUS_CODE_NOT_DOCUMENTED",
    "RETRIEVAL_ERROR",
    "EMBEDDING_ERROR",
    "LLM_ERROR",
    "CONTEXT_TOO_LARGE",
    "DATABASE_ERROR",
    "INTERNAL_ERROR",
]


class ToolErrorDetail(_ToolResult):
    """One invalid argument."""

    field: str = Field(description="Argument name ('' when the whole input is at fault).")
    message: str


class ToolErrorBody(_ToolResult):
    """Body of a failed tool call (sent with ``isError: true``)."""

    code: ToolErrorCode
    status_code: int = Field(description="HTTP-equivalent status code.")
    message: str = Field(description="What went wrong, safe to show to a user.")
    remediation: str = Field(description="What the caller can do about it.")
    details: list[ToolErrorDetail] = Field(default_factory=list)


class ToolErrorEnvelope(_ToolResult):
    """``{"error": {...}}``: the JSON returned by a failed call."""

    error: ToolErrorBody

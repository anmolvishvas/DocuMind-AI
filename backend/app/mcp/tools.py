"""Documentation MCP tools: search, list and inspect a project's API docs (TASK-502), and
read schemas, generate request examples and diagnose errors for one endpoint (TASK-503).

Two layers:

* **Tool functions** (:func:`search_api_docs`, :func:`list_api_endpoints`,
  :func:`get_endpoint_details`, :func:`get_request_schema`, :func:`get_response_schema`,
  :func:`generate_code_example`, :func:`explain_api_error`) take a session and validated input
  and return result DTOs. They are thin: search goes through the TASK-304
  :class:`~app.rag.retriever.VectorRetriever` (its tenant filter, similarity threshold and top-k
  bound apply unchanged) and catalog reads go through the repositories, always filtered by
  project. Schemas are returned as stored: dereferenced at ingestion by the TASK-202
  ``RefResolver``, with recursive pointers left as ``$ref`` and their targets attached. Only
  the code-example and error tools call the LLM, through
  :class:`~app.rag.endpoint_assistant.EndpointAssistant`, which runs the TASK-404 prompt modes.
* **MCP adapters**, attached by :func:`register_tools`. Each tool advertises its Pydantic input
  model's JSON Schema as ``inputSchema`` and validates the raw arguments against that same
  model, so the contract clients see is the one enforced. Every outcome is a ``CallToolResult``
  whose text is JSON (docs/RULES.md section 6.3), mirrored in ``structuredContent``. Failures
  set ``isError`` and carry a :class:`~app.schemas.mcp.ToolErrorBody`: invalid arguments never
  raise out of the tool, and database or provider errors are reduced to fixed, safe messages
  (no stack traces, SQL, URLs or credentials).

Each call opens its own short-lived, read-only session; nothing is committed.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_session_factory
from app.core.exceptions import (
    DocuMindException,
    EmbeddingError,
    EndpointNotFoundError,
    LLMError,
    LLMRateLimitError,
    LLMUnavailableError,
    PersistenceError,
    ProjectNotFoundError,
    PromptTooLargeError,
    ResponseNotDocumentedError,
    RetrievalError,
)
from app.core.llm import TokenUsage, get_llm_service, get_openai_client
from app.models.document import Document
from app.models.endpoint import Endpoint
from app.rag.embeddings import EmbeddingService, OpenAIEmbeddingService
from app.rag.endpoint_assistant import (
    EndpointAssistant,
    EndpointContext,
    extract_code,
    find_placeholders,
)
from app.rag.error_payload import (
    Mismatch,
    compare_with_schema,
    field_paths,
    iter_json_schemas,
    redact_secrets,
)
from app.rag.retriever import RetrievedChunk, VectorRetriever
from app.rag.service import BUSY_ERROR, GENERIC_ERROR, UNAVAILABLE_ERROR
from app.rag.tokens import get_prompt_counter
from app.repositories.endpoint import EndpointRepository
from app.repositories.project import ProjectRepository
from app.schemas.chat import TokenUsagePayload
from app.schemas.endpoint import Endpoint as ParsedEndpoint
from app.schemas.endpoint import Parameter, RequestBody, Response
from app.schemas.mcp import (
    CodeExampleResult,
    DocSearchHit,
    DocumentedError,
    DocumentRef,
    EndpointDetails,
    EndpointRef,
    EndpointSummary,
    ErrorDiagnosisResult,
    ExplainApiErrorInput,
    GenerateCodeExampleInput,
    GetEndpointDetailsInput,
    GetRequestSchemaInput,
    GetResponseSchemaInput,
    ListApiEndpointsInput,
    ListApiEndpointsResult,
    PayloadAnalysis,
    RequestSchemaResult,
    ResponseSchemaResult,
    SchemaMismatch,
    SearchApiDocsInput,
    SearchApiDocsResult,
    ToolErrorBody,
    ToolErrorDetail,
    ToolErrorEnvelope,
)

logger = logging.getLogger(__name__)

SEARCH_API_DOCS = "search_api_docs"
LIST_API_ENDPOINTS = "list_api_endpoints"
GET_ENDPOINT_DETAILS = "get_endpoint_details"
GET_REQUEST_SCHEMA = "get_request_schema"
GET_RESPONSE_SCHEMA = "get_response_schema"
GENERATE_CODE_EXAMPLE = "generate_code_example"
EXPLAIN_API_ERROR = "explain_api_error"

MatchKind = Literal["exact", "range", "default"]

_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


# ------------------------------------------------------------------------------ dependencies


def get_embedding_service() -> EmbeddingService:
    """Embedding service on the process-wide OpenAI client (replaced in tests)."""
    settings = get_settings()
    return OpenAIEmbeddingService(
        get_openai_client(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
    )


def get_endpoint_assistant() -> EndpointAssistant:
    """TASK-404 generation on the shared chat service and prompt budget (replaced in tests)."""
    settings = get_settings()
    return EndpointAssistant(
        get_llm_service(),
        get_prompt_counter(settings.chat_model),
        settings.max_prompt_tokens,
    )


# ---------------------------------------------------------------------------- tool functions


async def _require_project(session: AsyncSession, project_id: str) -> None:
    if not await ProjectRepository(session).exists(project_id):
        raise ProjectNotFoundError


async def search_api_docs(
    session: AsyncSession,
    embedder: EmbeddingService,
    params: SearchApiDocsInput,
    *,
    settings: Settings | None = None,
) -> SearchApiDocsResult:
    """Semantic search over one project's indexed documentation chunks.

    Raises:
        ProjectNotFoundError: no such project.
        EmbeddingError: the query could not be embedded.
        PersistenceError: the database rejected a query.
    """
    settings = settings or get_settings()
    await _require_project(session, params.project_id)
    retriever = VectorRetriever(session, embedder, settings=settings)
    hits = await retriever.retrieve(params.project_id, params.query, top_k=params.limit)
    results = [_to_search_hit(hit) for hit in hits]
    return SearchApiDocsResult(
        project_id=params.project_id,
        query=params.query,
        similarity_threshold=settings.similarity_threshold,
        count=len(results),
        results=results,
    )


async def list_api_endpoints(
    session: AsyncSession, params: ListApiEndpointsInput
) -> ListApiEndpointsResult:
    """One page of a project's endpoint catalog, optionally filtered.

    Raises:
        ProjectNotFoundError: no such project.
        PersistenceError: the database rejected a query.
    """
    await _require_project(session, params.project_id)
    rows, total = await EndpointRepository(session).list_for_project(
        params.project_id,
        method=params.method,
        path_contains=params.path,
        tag=params.tag,
        limit=params.limit,
        offset=params.offset,
    )
    endpoints = [_to_summary(endpoint, filename) for endpoint, filename in rows]
    return ListApiEndpointsResult(
        project_id=params.project_id,
        total=total,
        count=len(endpoints),
        limit=params.limit,
        offset=params.offset,
        has_more=params.offset + len(endpoints) < total,
        endpoints=endpoints,
    )


async def get_endpoint_details(
    session: AsyncSession, params: GetEndpointDetailsInput
) -> EndpointDetails:
    """The full documented contract of one endpoint of the project.

    Raises:
        ProjectNotFoundError: no such project.
        EndpointNotFoundError: no such endpoint in this project (including one that exists in
            another project: the two cases are deliberately indistinguishable).
        PersistenceError: the database rejected a query.
    """
    endpoint, document = await _load_endpoint(session, params.project_id, params.endpoint_id)
    return _to_details(endpoint, document)


async def _load_endpoint(
    session: AsyncSession, project_id: str, endpoint_id: str
) -> tuple[Endpoint, Document]:
    await _require_project(session, project_id)
    found = await EndpointRepository(session).get_for_project(project_id, endpoint_id)
    if found is None:
        raise EndpointNotFoundError(
            "Endpoint not found in this project.", code="ENDPOINT_NOT_FOUND"
        )
    return found


async def get_request_schema(
    session: AsyncSession, params: GetRequestSchemaInput
) -> RequestSchemaResult:
    """The dereferenced request body of one endpoint (``request_body`` null when it has none).

    Raises:
        ProjectNotFoundError: no such project.
        EndpointNotFoundError: no such endpoint in this project.
        PersistenceError: the database rejected a query.
    """
    endpoint, document = await _load_endpoint(session, params.project_id, params.endpoint_id)
    request_body = _parsed(endpoint).request_body
    found, missing = _collect_references(endpoint.request_body, document.recursive_schemas)
    return RequestSchemaResult(
        project_id=endpoint.project_id,
        endpoint=_to_ref(endpoint),
        has_request_body=request_body is not None,
        request_body=request_body,
        recursive_schemas=found,
        unresolved_references=missing,
        document=DocumentRef(document_id=document.id, filename=document.filename),
    )


async def get_response_schema(
    session: AsyncSession, params: GetResponseSchemaInput
) -> ResponseSchemaResult:
    """The documented responses of one endpoint, optionally only the one for a status code.

    Raises:
        ProjectNotFoundError: no such project.
        EndpointNotFoundError: no such endpoint in this project.
        ResponseNotDocumentedError: ``status_code`` matches no documented response.
        PersistenceError: the database rejected a query.
    """
    endpoint, document = await _load_endpoint(session, params.project_id, params.endpoint_id)
    responses = _parsed(endpoint).responses
    matched: str | None = None
    if params.status_code is not None:
        matched, _ = _match_response(endpoint, params.status_code)
        responses = [response for response in responses if response.status_code == matched]
    stored = [endpoint.responses[r.status_code] for r in responses]
    found, missing = _collect_references(stored, document.recursive_schemas)
    return ResponseSchemaResult(
        project_id=endpoint.project_id,
        endpoint=_to_ref(endpoint),
        requested_status_code=params.status_code,
        matched_status_code=matched,
        responses=responses,
        recursive_schemas=found,
        unresolved_references=missing,
        document=DocumentRef(document_id=document.id, filename=document.filename),
    )


async def generate_code_example(
    session: AsyncSession, assistant: EndpointAssistant, params: GenerateCodeExampleInput
) -> CodeExampleResult:
    """A request example for one endpoint, generated in the TASK-404 code mode.

    Raises:
        ProjectNotFoundError: no such project.
        EndpointNotFoundError: no such endpoint in this project.
        PromptTooLargeError: the endpoint documentation does not fit the prompt budget.
        LLMError: the chat provider failed or returned nothing.
        PersistenceError: the database rejected a query.
    """
    endpoint, document = await _load_endpoint(session, params.project_id, params.endpoint_id)
    context = _context(endpoint, document)
    generation = await assistant.generate_code_example(session, context, params.language)
    code = extract_code(generation.text, params.language)
    parameters = context.endpoint.parameters
    return CodeExampleResult(
        project_id=endpoint.project_id,
        endpoint=_to_ref(endpoint),
        language=params.language,
        code=code,
        explanation=generation.text,
        placeholders=find_placeholders(code or ""),
        path_parameters=[p.name for p in parameters if p.location == "path"],
        required_query_parameters=[
            p.name for p in parameters if p.location == "query" and p.required
        ],
        required_headers=[p.name for p in parameters if p.location == "header" and p.required],
        has_request_body=context.endpoint.request_body is not None,
        security=list(endpoint.security),
        usage=_usage(generation.usage),
        document=DocumentRef(document_id=document.id, filename=document.filename),
    )


async def explain_api_error(
    session: AsyncSession, assistant: EndpointAssistant, params: ExplainApiErrorInput
) -> ErrorDiagnosisResult:
    """Diagnose an error against the endpoint's documented response for that status code.

    The payload is compared with the documented schema deterministically; only a copy with
    credential-like values redacted is shown to the model (TASK-404 error mode).

    Raises:
        ProjectNotFoundError: no such project.
        EndpointNotFoundError: no such endpoint in this project.
        ResponseNotDocumentedError: the status code is not documented for this endpoint; no
            diagnosis is generated.
        PromptTooLargeError: the documentation and payload do not fit the prompt budget.
        LLMError: the chat provider failed or returned nothing.
        PersistenceError: the database rejected a query.
    """
    endpoint, document = await _load_endpoint(session, params.project_id, params.endpoint_id)
    matched, match = _match_response(endpoint, str(params.error_code))
    context = _context(endpoint, document)
    response = next(r for r in context.endpoint.responses if r.status_code == matched)

    analysis, redacted, mismatches = _analyse_payload(
        params.error_payload, response, document.recursive_schemas
    )
    generation = await assistant.diagnose_error(
        session, context, params.error_code, matched, redacted, mismatches
    )
    return ErrorDiagnosisResult(
        project_id=endpoint.project_id,
        endpoint=_to_ref(endpoint),
        documented=DocumentedError(
            status_code=params.error_code,
            matched_status_code=matched,
            match=match,
            description=response.description,
            content_types=[content.media_type for content in response.content],
            response=response,
        ),
        payload_analysis=analysis,
        diagnosis=generation.text,
        usage=_usage(generation.usage),
        document=DocumentRef(document_id=document.id, filename=document.filename),
    )


def _match_response(endpoint: Endpoint, status: str) -> tuple[str, MatchKind]:
    """The documented response key for ``status``: exact, then its range, then 'default'.

    Keys are compared case-insensitively ('4xx' and '4XX' are the same range).

    Raises:
        ResponseNotDocumentedError: nothing matches.
    """
    keys = {key.upper(): key for key in endpoint.responses}
    if status.upper() in keys:
        return keys[status.upper()], "exact"
    if status.isdigit() and f"{status[0]}XX" in keys:
        return keys[f"{status[0]}XX"], "range"
    if "DEFAULT" in keys:
        return keys["DEFAULT"], "default"
    documented = tuple(endpoint.responses)
    raise ResponseNotDocumentedError(
        f"Status code {status} is not documented for this endpoint.", documented
    )


def _analyse_payload(
    payload: dict[str, Any] | None, response: Response, definitions: Mapping[str, Any]
) -> tuple[PayloadAnalysis, object | None, list[Mismatch]]:
    """``(analysis, redacted payload for the model, mismatches)``.

    The comparison runs on the original payload (only JSON types and paths are reported);
    the model only ever sees the redacted copy.
    """
    if payload is None:
        return PayloadAnalysis(supplied=False, schema_checked=False), None, []
    redacted, redacted_paths = redact_secrets(payload)
    media_type, schema = next(iter_json_schemas(response.content), (None, None))
    mismatches = [] if schema is None else compare_with_schema(payload, schema, definitions)
    analysis = PayloadAnalysis(
        supplied=True,
        schema_checked=schema is not None,
        media_type=media_type,
        fields=field_paths(redacted),
        schema_mismatches=[
            SchemaMismatch(path=m.path, issue=m.issue, expected=m.expected, actual=m.actual)
            for m in mismatches
        ],
        redacted_fields=redacted_paths,
    )
    return analysis, redacted, mismatches


# ----------------------------------------------------------------------------- serialisation


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _str_list(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _to_search_hit(hit: RetrievedChunk) -> DocSearchHit:
    # The chunk's metadata envelope (docs/RULES.md 5.2) already carries filename, route and
    # headings, so no join is needed.
    metadata = hit.metadata
    return DocSearchHit(
        chunk_id=hit.chunk_id,
        score=round(hit.similarity, 4),
        content=hit.content,
        chunk_type=hit.chunk_type,
        document=DocumentRef(
            document_id=hit.document_id,
            filename=_str_or_none(metadata.get("source_filename")),
        ),
        endpoint_id=hit.endpoint_id,
        http_method=_str_or_none(metadata.get("http_method")),
        route_path=_str_or_none(metadata.get("route_path")),
        tags=_str_list(metadata.get("tags")),
        heading_path=_str_list(metadata.get("heading_path")),
    )


def _to_summary(endpoint: Endpoint, filename: str) -> EndpointSummary:
    return EndpointSummary(
        endpoint_id=endpoint.id,
        method=endpoint.http_method,
        path=endpoint.route_path,
        summary=endpoint.summary,
        description=endpoint.description,
        operation_id=endpoint.operation_id,
        tags=list(endpoint.tags),
        document=DocumentRef(document_id=endpoint.document_id, filename=filename),
    )


def _parsed(endpoint: Endpoint) -> ParsedEndpoint:
    """The stored endpoint as the TASK-202 parser model.

    The JSONB columns hold the parser models dumped in JSON mode (TASK-204), so they are read
    back through the same models. Responses are stored keyed by status code; the code goes back
    into each entry, inverting ``EndpointRepository``'s ``_to_row``.
    """
    return ParsedEndpoint.model_validate(
        {
            "method": endpoint.http_method,
            "path": endpoint.route_path,
            "summary": endpoint.summary,
            "description": endpoint.description,
            "operation_id": endpoint.operation_id,
            "tags": list(endpoint.tags),
            "parameters": [Parameter.model_validate(item) for item in endpoint.parameters],
            "request_body": (
                RequestBody.model_validate(endpoint.request_body) if endpoint.request_body else None
            ),
            "responses": [
                Response.model_validate({**entry, "status_code": code})
                for code, entry in endpoint.responses.items()
            ],
        }
    )


def _to_ref(endpoint: Endpoint) -> EndpointRef:
    return EndpointRef(
        endpoint_id=endpoint.id,
        method=endpoint.http_method,
        path=endpoint.route_path,
        summary=endpoint.summary,
        operation_id=endpoint.operation_id,
    )


def _context(endpoint: Endpoint, document: Document) -> EndpointContext:
    return EndpointContext(
        endpoint_id=endpoint.id,
        project_id=endpoint.project_id,
        document_id=document.id,
        filename=document.filename,
        endpoint=_parsed(endpoint),
        security=list(endpoint.security),
        recursive_schemas=document.recursive_schemas,
    )


def _usage(usage: TokenUsage | None) -> TokenUsagePayload | None:
    if usage is None:
        return None
    return TokenUsagePayload(
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        total_tokens=usage.total_tokens,
    )


def _to_details(endpoint: Endpoint, document: Document) -> EndpointDetails:
    parsed = _parsed(endpoint)
    contract = [endpoint.parameters, endpoint.request_body, endpoint.responses]
    return EndpointDetails(
        endpoint_id=endpoint.id,
        project_id=endpoint.project_id,
        method=endpoint.http_method,
        path=endpoint.route_path,
        summary=endpoint.summary,
        description=endpoint.description,
        operation_id=endpoint.operation_id,
        tags=list(endpoint.tags),
        parameters=parsed.parameters,
        request_body=parsed.request_body,
        responses=parsed.responses,
        security=list(endpoint.security),
        recursive_schemas=_referenced_schemas(contract, document.recursive_schemas),
        document=DocumentRef(document_id=document.id, filename=document.filename),
    )


def _referenced_schemas(data: object, available: Mapping[str, Any]) -> dict[str, Any]:
    """The entries of ``available`` reachable from the ``$ref`` pointers inside ``data``.

    Recursive schemas can point at each other, so references inside an included schema are
    followed too. Only these are returned, not the document's whole recursive-schema map.
    """
    return _collect_references(data, available)[0]


def _collect_references(
    data: object, available: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """``(reachable entries of available, pointers with no target)``, both sorted.

    The stored schemas were dereferenced at ingestion (``RefResolver``): the only ``$ref`` left
    are cycle back-references, whose targets are the document's ``recursive_schemas``. Each
    pointer is visited once, so circular references terminate; nothing is modified.
    """
    found: dict[str, Any] = {}
    missing: set[str] = set()
    pending: list[object] = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref not in found:
                if ref in available:
                    found[ref] = available[ref]
                    pending.append(available[ref])
                else:
                    missing.add(ref)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return dict(sorted(found.items())), sorted(missing)


# ------------------------------------------------------------------------------ MCP adapters


def _success(result: BaseModel) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=result.model_dump_json())],
        structuredContent=result.model_dump(mode="json"),
    )


def _failure(error: ToolErrorBody) -> CallToolResult:
    envelope = ToolErrorEnvelope(error=error)
    return CallToolResult(
        content=[TextContent(type="text", text=envelope.model_dump_json())],
        structuredContent=envelope.model_dump(mode="json"),
        isError=True,
    )


def _validation_failure(exc: ValidationError) -> ToolErrorBody:
    # Built from locations and messages only: the rejected input values are never echoed.
    details = [
        ToolErrorDetail(field=".".join(str(part) for part in err["loc"]), message=err["msg"])
        for err in exc.errors(include_url=False, include_input=False)
    ]
    return ToolErrorBody(
        code="VALIDATION_ERROR",
        status_code=422,
        message="Invalid tool arguments.",
        remediation="Correct the arguments listed in 'details' and call the tool again.",
        details=details,
    )


def _domain_failure(exc: DocuMindException) -> ToolErrorBody:
    """Translate a domain error into a client-safe body.

    Not-found and validation messages are written for users and are passed on; database and
    provider failures get fixed messages, because their causes are internal.
    """
    if isinstance(exc, ProjectNotFoundError):
        return ToolErrorBody(
            code="PROJECT_NOT_FOUND",
            status_code=404,
            message="Project not found.",
            remediation="Check the project_id; it must be the UUID of an existing project.",
        )
    if isinstance(exc, EndpointNotFoundError):
        return ToolErrorBody(
            code="ENDPOINT_NOT_FOUND",
            status_code=404,
            message=exc.message,
            remediation="Call list_api_endpoints to find the endpoint ids of this project.",
        )
    if isinstance(exc, ResponseNotDocumentedError):
        documented = ", ".join(code[:16] for code in exc.documented[:50]) or "none"
        return ToolErrorBody(
            code="STATUS_CODE_NOT_DOCUMENTED",
            status_code=404,
            message=(
                f"{exc.message} No diagnosis or schema is given for undocumented status codes."
            ),
            remediation=(
                f"Documented status codes for this endpoint: {documented}. Call "
                "get_response_schema without status_code to see every documented response."
            ),
        )
    if isinstance(exc, PromptTooLargeError):
        return ToolErrorBody(
            code="CONTEXT_TOO_LARGE",
            status_code=422,
            message="The endpoint documentation and input are too large for the model's prompt.",
            remediation=(
                "Send a smaller error_payload, or use get_request_schema / get_response_schema "
                "to read the documented contract directly."
            ),
        )
    if isinstance(exc, LLMError):
        return ToolErrorBody(
            code="LLM_ERROR",
            status_code=exc.status_code,
            message=_llm_message(exc),
            remediation=(
                "Retry later. get_request_schema and get_response_schema do not need the "
                "language model and still work."
            ),
        )
    if isinstance(exc, RetrievalError):
        return ToolErrorBody(
            code="RETRIEVAL_ERROR",
            status_code=400,
            message=exc.message,
            remediation="Correct the search arguments and call the tool again.",
        )
    if isinstance(exc, EmbeddingError):
        return ToolErrorBody(
            code="EMBEDDING_ERROR",
            status_code=exc.status_code,
            message="The search query could not be embedded by the embedding provider.",
            remediation="Retry later. list_api_endpoints and get_endpoint_details still work.",
        )
    if isinstance(exc, PersistenceError):
        return ToolErrorBody(
            code="DATABASE_ERROR",
            status_code=503,
            message="The documentation database could not be queried.",
            remediation="Retry later; if the problem persists, check the server logs.",
        )
    return _internal_failure()


def _llm_message(exc: LLMError) -> str:
    # Fixed texts, shared with the chat stream; nothing from the provider is passed on.
    if isinstance(exc, LLMRateLimitError):
        return BUSY_ERROR
    if isinstance(exc, LLMUnavailableError):
        return UNAVAILABLE_ERROR
    return GENERIC_ERROR


def _internal_failure() -> ToolErrorBody:
    return ToolErrorBody(
        code="INTERNAL_ERROR",
        status_code=500,
        message="The tool failed because of an internal error.",
        remediation="Retry later; if the problem persists, check the server logs.",
    )


async def _run_tool[InputT: BaseModel](
    tool: str,
    input_model: type[InputT],
    arguments: Mapping[str, object],
    call: Callable[[AsyncSession, InputT], Awaitable[BaseModel]],
) -> CallToolResult:
    """Validate ``arguments``, run ``call`` in a fresh session, and wrap the outcome."""
    try:
        # An omitted optional argument arrives as None; let the model apply its default.
        params = input_model.model_validate(
            {name: value for name, value in arguments.items() if value is not None}
        )
    except ValidationError as exc:
        logger.info("MCP tool arguments rejected", extra={"tool": tool})
        return _failure(_validation_failure(exc))

    try:
        async with get_session_factory()() as session:
            result = await call(session, params)
    except DocuMindException as exc:
        logger.warning("MCP tool failed", extra={"tool": tool, "error_code": exc.code})
        return _failure(_domain_failure(exc))
    except Exception:
        # The server must keep running (docs/RULES.md 6.4); details go to the log, not the client.
        logger.exception("MCP tool failed unexpectedly", extra={"tool": tool})
        return _failure(_internal_failure())
    logger.info("MCP tool completed", extra={"tool": tool})
    return _success(result)


# The adapters accept ``object`` so the SDK's own signature-based validation never rejects a
# call first (its errors are plain text); the real validation is the input model's, in
# ``_run_tool``. The advertised schema is replaced by that model's in ``register_tools``.


async def _search_api_docs_tool(
    project_id: object = None, query: object = None, limit: object = None
) -> CallToolResult:
    async def call(session: AsyncSession, params: SearchApiDocsInput) -> SearchApiDocsResult:
        return await search_api_docs(session, get_embedding_service(), params)

    arguments = {"project_id": project_id, "query": query, "limit": limit}
    return await _run_tool(SEARCH_API_DOCS, SearchApiDocsInput, arguments, call)


async def _list_api_endpoints_tool(
    project_id: object = None,
    method: object = None,
    path: object = None,
    tag: object = None,
    limit: object = None,
    offset: object = None,
) -> CallToolResult:
    arguments = {
        "project_id": project_id,
        "method": method,
        "path": path,
        "tag": tag,
        "limit": limit,
        "offset": offset,
    }
    return await _run_tool(LIST_API_ENDPOINTS, ListApiEndpointsInput, arguments, list_api_endpoints)


async def _get_endpoint_details_tool(
    project_id: object = None, endpoint_id: object = None
) -> CallToolResult:
    arguments = {"project_id": project_id, "endpoint_id": endpoint_id}
    return await _run_tool(
        GET_ENDPOINT_DETAILS, GetEndpointDetailsInput, arguments, get_endpoint_details
    )


async def _get_request_schema_tool(
    project_id: object = None, endpoint_id: object = None
) -> CallToolResult:
    arguments = {"project_id": project_id, "endpoint_id": endpoint_id}
    return await _run_tool(GET_REQUEST_SCHEMA, GetRequestSchemaInput, arguments, get_request_schema)


async def _get_response_schema_tool(
    project_id: object = None, endpoint_id: object = None, status_code: object = None
) -> CallToolResult:
    arguments = {"project_id": project_id, "endpoint_id": endpoint_id, "status_code": status_code}
    return await _run_tool(
        GET_RESPONSE_SCHEMA, GetResponseSchemaInput, arguments, get_response_schema
    )


async def _generate_code_example_tool(
    project_id: object = None, endpoint_id: object = None, language: object = None
) -> CallToolResult:
    async def call(session: AsyncSession, params: GenerateCodeExampleInput) -> CodeExampleResult:
        return await generate_code_example(session, get_endpoint_assistant(), params)

    arguments = {"project_id": project_id, "endpoint_id": endpoint_id, "language": language}
    return await _run_tool(GENERATE_CODE_EXAMPLE, GenerateCodeExampleInput, arguments, call)


async def _explain_api_error_tool(
    project_id: object = None,
    endpoint_id: object = None,
    error_code: object = None,
    error_payload: object = None,
) -> CallToolResult:
    async def call(session: AsyncSession, params: ExplainApiErrorInput) -> ErrorDiagnosisResult:
        return await explain_api_error(session, get_endpoint_assistant(), params)

    arguments = {
        "project_id": project_id,
        "endpoint_id": endpoint_id,
        "error_code": error_code,
        "error_payload": error_payload,
    }
    return await _run_tool(EXPLAIN_API_ERROR, ExplainApiErrorInput, arguments, call)


SEARCH_API_DOCS_DESCRIPTION = (
    "Semantic search over a project's indexed API documentation (OpenAPI specs, Markdown and "
    "PDF guides). Returns the most relevant documentation chunks, most similar first, each "
    "with its similarity score, source filename and, for endpoint chunks, the HTTP method, "
    "route path and endpoint_id (usable with get_endpoint_details). Only chunks above the "
    "relevance threshold are returned; an empty list means the documentation has nothing "
    "relevant. Returns documentation text only, not a generated answer."
)
LIST_API_ENDPOINTS_DESCRIPTION = (
    "List the documented API endpoints of a project (method, path, summary, operation id, "
    "tags, source document), ordered by path then method. Optionally filter by HTTP method, "
    "by text contained in the path, or by tag, and page through results with limit/offset "
    "('has_more' says whether another page exists)."
)
GET_ENDPOINT_DETAILS_DESCRIPTION = (
    "Get the complete documented contract of one endpoint of a project: summary, description, "
    "path/query/header/cookie parameters, request body schemas, response schemas per status "
    "code, security requirements, operation id and source document. Use an endpoint_id from "
    "list_api_endpoints or search_api_docs."
)
GET_REQUEST_SCHEMA_DESCRIPTION = (
    "Get the request body of one endpoint: whether it is required, its description, and the "
    "fully dereferenced JSON Schema of each accepted media type (nested objects, arrays, "
    "required fields, enums, formats and constraints preserved). Recursive schemas stay as "
    "'$ref' with their targets in 'recursive_schemas'. 'request_body' is null when the "
    "endpoint takes no body."
)
GET_RESPONSE_SCHEMA_DESCRIPTION = (
    "Get the documented responses of one endpoint: per status code, its description and the "
    "fully dereferenced JSON Schema of each media type. Pass status_code ('200', '4XX', "
    "'default') to get only that response; a code without its own entry falls back to its "
    "documented range, then to 'default'. Undocumented codes return a "
    "STATUS_CODE_NOT_DOCUMENTED error listing the documented ones."
)
GENERATE_CODE_EXAMPLE_DESCRIPTION = (
    "Generate a request example for one endpoint in curl, python (httpx) or javascript "
    "(fetch), built only from its documentation: method, BASE_URL placeholder, path and query "
    "parameters, required headers, authentication placeholders and an example body from the "
    "documented schema. Returns the code, the full explanation and the placeholders to "
    "replace. Uses the language model; the code is not executed or verified."
)
EXPLAIN_API_ERROR_DESCRIPTION = (
    "Diagnose an HTTP error (400-599) from one endpoint against its documented responses. "
    "Returns the documented facts for that status, a deterministic comparison of the optional "
    "error_payload with the documented response schema (missing, mistyped or undocumented "
    "fields), and a model-generated diagnosis that separates documented facts from possible "
    "explanations. Credential-like values in the payload are redacted before analysis. "
    "Undocumented status codes return STATUS_CODE_NOT_DOCUMENTED instead of a guess."
)


def _register(
    server: FastMCP,
    function: Callable[..., Awaitable[CallToolResult]],
    *,
    name: str,
    title: str,
    description: str,
    input_model: type[BaseModel],
) -> None:
    server.add_tool(
        function, name=name, title=title, description=description, annotations=_READ_ONLY
    )
    # FastMCP derives the schema from the adapter's signature, which is deliberately
    # permissive; publish the input model's schema instead. FastMCP has no public setter for
    # it, so the registered Tool is reached through the tool manager.
    tool = server._tool_manager.get_tool(name)
    if tool is None:  # pragma: no cover - add_tool just registered it
        raise RuntimeError(f"MCP tool {name!r} was not registered")
    tool.parameters = input_model.model_json_schema()


def register_tools(server: FastMCP) -> None:
    """Attach the TASK-502 and TASK-503 tools to ``server``.

    Each tool's ``inputSchema`` is its Pydantic input model's JSON Schema, so clients see the
    constraints (UUID format, limits, allowed methods) that the tool enforces.
    """
    _register(
        server,
        _search_api_docs_tool,
        name=SEARCH_API_DOCS,
        title="Search API documentation",
        description=SEARCH_API_DOCS_DESCRIPTION,
        input_model=SearchApiDocsInput,
    )
    _register(
        server,
        _list_api_endpoints_tool,
        name=LIST_API_ENDPOINTS,
        title="List API endpoints",
        description=LIST_API_ENDPOINTS_DESCRIPTION,
        input_model=ListApiEndpointsInput,
    )
    _register(
        server,
        _get_endpoint_details_tool,
        name=GET_ENDPOINT_DETAILS,
        title="Get endpoint details",
        description=GET_ENDPOINT_DETAILS_DESCRIPTION,
        input_model=GetEndpointDetailsInput,
    )
    _register(
        server,
        _get_request_schema_tool,
        name=GET_REQUEST_SCHEMA,
        title="Get request schema",
        description=GET_REQUEST_SCHEMA_DESCRIPTION,
        input_model=GetRequestSchemaInput,
    )
    _register(
        server,
        _get_response_schema_tool,
        name=GET_RESPONSE_SCHEMA,
        title="Get response schema",
        description=GET_RESPONSE_SCHEMA_DESCRIPTION,
        input_model=GetResponseSchemaInput,
    )
    _register(
        server,
        _generate_code_example_tool,
        name=GENERATE_CODE_EXAMPLE,
        title="Generate code example",
        description=GENERATE_CODE_EXAMPLE_DESCRIPTION,
        input_model=GenerateCodeExampleInput,
    )
    _register(
        server,
        _explain_api_error_tool,
        name=EXPLAIN_API_ERROR,
        title="Explain API error",
        description=EXPLAIN_API_ERROR_DESCRIPTION,
        input_model=ExplainApiErrorInput,
    )

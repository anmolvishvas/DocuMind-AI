"""Integration tests for the TASK-502 MCP tools: search_api_docs, list_api_endpoints and
get_endpoint_details.

Every tool call goes through a real MCP client connected to the server in memory, so the
advertised schemas, argument validation and JSON results are exercised exactly as an MCP host
sees them. The embedding provider is always a fake: no OpenAI calls are made.

* Tests at the top need no server: the database layer is replaced (fake session, patched
  repository methods) or the SQL a query would send is captured and inspected.
* Tests marked ``requires_postgres`` run the whole stack against a disposable PostgreSQL with
  pgvector built by the real migrations, and are skipped without ``TEST_DATABASE_URL`` (see
  ``test_pgvector_indexing``).
"""

import contextlib
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import TextContent
from pydantic import BaseModel
from sqlalchemy.dialects import postgresql

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.exceptions import EmbeddingError, PersistenceError
from app.mcp import tools
from app.mcp.server import get_server
from app.models import Document, DocumentChunk, DocumentFileType, Endpoint
from app.rag.retriever import MAX_TOP_K
from app.repositories.endpoint import EndpointRepository
from app.repositories.project import ProjectRepository
from app.schemas.endpoint import ContentSchema, Parameter, ParsedSpecification, RequestBody
from app.schemas.endpoint import Endpoint as ParsedEndpoint
from app.schemas.endpoint import Response as ParsedResponse
from app.schemas.mcp import (
    MAX_ENDPOINT_PAGE_SIZE,
    GetEndpointDetailsInput,
    ListApiEndpointsInput,
    SearchApiDocsInput,
)

from .test_pgvector_indexing import (  # noqa: F401  (fixtures are used by name)
    OFFLINE_URL,
    _add,
    _chunk,
    _configure,
    _row,
    _seed_document,
    db,
    pg_db,
    requires_postgres,
)
from .test_retriever import QUERY, FakeEmbedder, _at_similarity

pytestmark = pytest.mark.asyncio

BACKEND_DIR = Path(__file__).resolve().parents[2]
TOOL_NAMES = {"search_api_docs", "list_api_endpoints", "get_endpoint_details"}
P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"
E1 = "33333333-3333-4333-8333-333333333333"
D1 = "44444444-4444-4444-8444-444444444444"
PET_REF = "#/components/schemas/Pet"


# ------------------------------------------------------------------------------ helpers


async def _call(name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Call a tool through an MCP client; return ``(isError, decoded JSON)``."""
    async with create_connected_server_and_client_session(get_server()._mcp_server) as client:
        result = await client.call_tool(name, arguments)
    (content,) = result.content
    assert isinstance(content, TextContent)
    payload: dict[str, Any] = json.loads(content.text)
    assert result.structuredContent == payload  # text and structured content agree
    return result.isError, payload


async def _error(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    is_error, payload = await _call(name, arguments)
    assert is_error
    error: dict[str, Any] = payload["error"]
    assert {"code", "status_code", "message", "remediation", "details"} <= error.keys()
    return error


async def _ok(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    is_error, payload = await _call(name, arguments)
    assert not is_error, payload
    return payload


def _fields(error: dict[str, Any]) -> set[str]:
    return {detail["field"] for detail in error["details"]}


class _Session:
    """Stand-in session: returns ``rows`` from ``execute`` and records the statement."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        rows = self.rows

        class Result:
            def all(self) -> list[Any]:
                return rows

            def one_or_none(self) -> Any:
                return rows[0] if rows else None

            def __iter__(self) -> Any:
                return iter(rows)

        return Result()

    async def scalar(self, statement: Any) -> Any:
        self.statements.append(statement)
        return len(self.rows)


def _sql(statement: Any) -> tuple[str, dict[str, Any]]:
    compiled = statement.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return " ".join(str(compiled).split()), dict(compiled.params)


def _async_return(value: Any) -> Callable[..., Any]:
    async def fake(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return fake


def _async_raise(exc: Exception) -> Callable[..., Any]:
    async def fake(*_args: Any, **_kwargs: Any) -> Any:
        raise exc

    return fake


class _FailingEmbedder(FakeEmbedder):
    async def embed_texts(self, texts: Any) -> list[list[float]]:
        raise EmbeddingError("embedding provider returned HTTP 401", "EMBEDDING_PROVIDER_ERROR")


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Session]:
    """Settings that point at an unreachable database, and a fake session for every call."""
    _configure(monkeypatch, tmp_path, OFFLINE_URL)
    session = _Session()

    @contextlib.asynccontextmanager
    async def open_session() -> AsyncIterator[_Session]:
        yield session

    monkeypatch.setattr(tools, "get_session_factory", lambda: open_session)
    monkeypatch.setattr(tools, "get_embedding_service", FakeEmbedder)
    monkeypatch.setattr(ProjectRepository, "exists", _async_return(True))
    yield session
    get_settings.cache_clear()


def _endpoint_row(**overrides: Any) -> Endpoint:
    values: dict[str, Any] = {
        "id": E1,
        "project_id": P1,
        "document_id": D1,
        "http_method": "POST",
        "route_path": "/pets",
        "summary": "Create a pet",
        "description": "Adds a pet to the store.",
        "operation_id": "createPet",
        "tags": ["pets"],
        "parameters": [
            {
                "name": "X-Request-Id",
                "location": "header",
                "required": False,
                "description": "Trace id",
                "schema_definition": {"type": "string"},
            }
        ],
        "request_body": {
            "description": None,
            "required": True,
            "content": [{"media_type": "application/json", "schema_definition": {"$ref": PET_REF}}],
        },
        "responses": {
            "201": {"description": "Created", "content": []},
            "422": {"description": "Invalid pet", "content": []},
        },
        "security": [{"bearerAuth": []}],
    }
    values.update(overrides)
    return Endpoint(**values)


def _document_row() -> Document:
    return Document(
        id=D1,
        project_id=P1,
        filename="petstore.yaml",
        file_type=DocumentFileType.OPENAPI_YAML,
        storage_path="storage/documents/secret-internal-name.yaml",
        recursive_schemas={
            PET_REF: {"type": "object", "properties": {"owner": {"$ref": "#/x/Owner"}}},
            "#/x/Owner": {"type": "object", "properties": {"pets": {"$ref": PET_REF}}},
            "#/x/Unrelated": {"type": "object"},
        },
    )


# ------------------------------------------------------------- discovery (no server needed)


async def test_tools_are_discoverable_with_their_pydantic_input_schemas() -> None:
    async with create_connected_server_and_client_session(get_server()._mcp_server) as client:
        await client.initialize()
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert listed.keys() >= TOOL_NAMES
    models: dict[str, type[BaseModel]] = {
        "search_api_docs": SearchApiDocsInput,
        "list_api_endpoints": ListApiEndpointsInput,
        "get_endpoint_details": GetEndpointDetailsInput,
    }
    for name, model in models.items():
        tool = listed[name]
        assert tool.inputSchema == model.model_json_schema()
        assert tool.description
        assert tool.title
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True

    search = listed["search_api_docs"].inputSchema
    assert search["required"] == ["project_id", "query"]
    assert search["properties"]["project_id"]["format"] == "uuid"
    assert search["properties"]["query"]["minLength"] == 1
    limit = search["properties"]["limit"]["anyOf"][0]
    assert (limit["minimum"], limit["maximum"]) == (1, MAX_TOP_K)

    listing = listed["list_api_endpoints"].inputSchema
    assert listing["required"] == ["project_id"]
    assert "GET" in listing["properties"]["method"]["anyOf"][0]["enum"]
    assert listing["properties"]["limit"]["maximum"] == MAX_ENDPOINT_PAGE_SIZE

    assert listed["get_endpoint_details"].inputSchema["required"] == ["project_id", "endpoint_id"]


async def test_stdio_entry_point_serves_the_tools() -> None:
    # ``python -m app.mcp.server`` runs server.py as ``__main__``: the tools must be registered
    # on the instance that process actually serves.
    env = {**os.environ, "DATABASE_URL": OFFLINE_URL, "OPENAI_API_KEY": "test-key-not-used"}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "app.mcp.server"], env=env, cwd=BACKEND_DIR
    )
    with anyio.fail_after(30):
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            # Validation runs before any database access, so this works without PostgreSQL.
            result = await session.call_tool("search_api_docs", {"project_id": P1, "query": " "})
    assert {tool.name for tool in listed.tools} >= TOOL_NAMES
    assert result.isError
    (content,) = result.content
    assert isinstance(content, TextContent)
    assert json.loads(content.text)["error"]["code"] == "VALIDATION_ERROR"


# ----------------------------------------------------------- input validation (no server)


async def test_input_models_normalise_values() -> None:
    upper = P1.upper()
    assert SearchApiDocsInput.model_validate({"project_id": upper, "query": "q"}).project_id == P1
    listing = ListApiEndpointsInput.model_validate(
        {"project_id": P1, "method": " get ", "path": "  ", "tag": ""}
    )
    assert (listing.method, listing.path, listing.tag) == ("GET", None, None)
    assert (listing.limit, listing.offset) == (50, 0)
    assert SearchApiDocsInput.model_validate({"project_id": P1, "query": "q"}).limit is None


@pytest.mark.parametrize(
    ("tool", "arguments", "field"),
    [
        ("search_api_docs", {"project_id": P1, "query": ""}, "query"),
        ("search_api_docs", {"project_id": P1, "query": " \n\t "}, "query"),
        ("search_api_docs", {"project_id": P1}, "query"),
        ("search_api_docs", {"project_id": "not-a-uuid", "query": "pets"}, "project_id"),
        ("search_api_docs", {"query": "pets"}, "project_id"),
        ("search_api_docs", {"project_id": P1, "query": "q", "limit": 0}, "limit"),
        ("search_api_docs", {"project_id": P1, "query": "q", "limit": MAX_TOP_K + 1}, "limit"),
        ("search_api_docs", {"project_id": P1, "query": "q", "limit": "5"}, "limit"),
        ("search_api_docs", {"project_id": P1, "query": "q", "limit": True}, "limit"),
        ("search_api_docs", {"project_id": 42, "query": "q"}, "project_id"),
        ("list_api_endpoints", {"project_id": "1234"}, "project_id"),
        ("list_api_endpoints", {"project_id": P1, "method": "FETCH"}, "method"),
        ("list_api_endpoints", {"project_id": P1, "limit": MAX_ENDPOINT_PAGE_SIZE + 1}, "limit"),
        ("list_api_endpoints", {"project_id": P1, "offset": -1}, "offset"),
        ("list_api_endpoints", {"project_id": P1, "path": "/x" * 300}, "path"),
        ("get_endpoint_details", {"project_id": P1, "endpoint_id": "abc"}, "endpoint_id"),
        ("get_endpoint_details", {"project_id": P1}, "endpoint_id"),
        ("get_endpoint_details", {"project_id": "", "endpoint_id": E1}, "project_id"),
    ],
)
async def test_invalid_arguments_return_a_structured_validation_error(
    offline: _Session, tool: str, arguments: dict[str, Any], field: str
) -> None:
    error = await _error(tool, arguments)
    assert error["code"] == "VALIDATION_ERROR"
    assert error["status_code"] == 422
    assert field in _fields(error)
    assert offline.statements == []  # rejected before any database work


async def test_validation_errors_do_not_echo_the_rejected_value(offline: _Session) -> None:
    error = await _error("search_api_docs", {"project_id": "pw-hunter2-zzz", "query": "q"})
    assert "hunter2" not in json.dumps(error)
    assert "valid UUID" in error["details"][0]["message"]


async def test_server_keeps_serving_after_invalid_calls(offline: _Session) -> None:
    async with create_connected_server_and_client_session(get_server()._mcp_server) as client:
        bad = await client.call_tool("list_api_endpoints", {"project_id": "nope"})
        good = await client.call_tool("list_api_endpoints", {"project_id": P1})
    assert bad.isError
    assert not good.isError


# --------------------------------------------------------- error handling (no server needed)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search_api_docs", {"project_id": P1, "query": "pets"}),
        ("list_api_endpoints", {"project_id": P1}),
        ("get_endpoint_details", {"project_id": P1, "endpoint_id": E1}),
    ],
)
async def test_missing_project_is_reported_by_every_tool(
    offline: _Session, monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]
) -> None:
    monkeypatch.setattr(ProjectRepository, "exists", _async_return(False))
    error = await _error(tool, arguments)
    assert (error["code"], error["status_code"]) == ("PROJECT_NOT_FOUND", 404)


async def test_endpoint_not_found(offline: _Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(EndpointRepository, "get_for_project", _async_return(None))
    error = await _error("get_endpoint_details", {"project_id": P1, "endpoint_id": E1})
    assert (error["code"], error["status_code"]) == ("ENDPOINT_NOT_FOUND", 404)
    assert "list_api_endpoints" in error["remediation"]


async def test_database_failure_is_reported_without_internals(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ProjectRepository, "exists", _async_raise(PersistenceError("Failed to look up."))
    )
    error = await _error("list_api_endpoints", {"project_id": P1})
    assert error["code"] == "DATABASE_ERROR"
    assert error["status_code"] == 503


async def test_unexpected_failure_leaks_no_details(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    leak = RuntimeError("connect to postgresql://admin:s3cr3t@db.internal:5432 failed")
    monkeypatch.setattr(ProjectRepository, "exists", _async_raise(leak))
    error = await _error("get_endpoint_details", {"project_id": P1, "endpoint_id": E1})
    assert (error["code"], error["status_code"]) == ("INTERNAL_ERROR", 500)
    text = json.dumps(error)
    assert "s3cr3t" not in text
    assert "postgresql" not in text
    assert "Traceback" not in text


async def test_embedding_failure_is_reported(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools, "get_embedding_service", _FailingEmbedder)
    error = await _error("search_api_docs", {"project_id": P1, "query": "pets"})
    assert (error["code"], error["status_code"]) == ("EMBEDDING_ERROR", 502)
    assert "401" not in error["message"]


# ------------------------------------------------------- search_api_docs (no server needed)


async def test_search_uses_the_retriever_with_tenant_filter_and_serialises_hits(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    embedder = FakeEmbedder()
    monkeypatch.setattr(tools, "get_embedding_service", lambda: embedder)
    chunk = DocumentChunk(
        id="c1",
        project_id=P1,
        document_id=D1,
        endpoint_id=E1,
        chunk_index=0,
        chunk_type="endpoint",
        content="POST /pets creates a pet",
        token_count=6,
        chunk_metadata={
            "source_filename": "petstore.yaml",
            "http_method": "POST",
            "route_path": "/pets",
            "tags": ["pets"],
            "heading_path": [],
        },
    )
    offline.rows = [(chunk, 0.912345)]

    payload = await _ok("search_api_docs", {"project_id": P1, "query": "create a pet", "limit": 3})

    assert embedder.calls == [["create a pet"]]  # query embedded once; no LLM involved
    sql, params = _sql(offline.statements[-1])
    assert "document_chunks.project_id = %(project_id_1)s" in sql
    assert params["project_id_1"] == P1
    assert 3 in params.values()  # limit -> top_k
    assert 0.70 in params.values()  # configured similarity threshold
    assert payload["similarity_threshold"] == 0.70
    assert payload["count"] == 1
    assert payload["results"] == [
        {
            "chunk_id": "c1",
            "score": 0.9123,
            "content": "POST /pets creates a pet",
            "chunk_type": "endpoint",
            "document": {"document_id": D1, "filename": "petstore.yaml"},
            "endpoint_id": E1,
            "http_method": "POST",
            "route_path": "/pets",
            "tags": ["pets"],
            "heading_path": [],
        }
    ]


async def test_search_defaults_to_the_configured_top_k(offline: _Session) -> None:
    payload = await _ok("search_api_docs", {"project_id": P1, "query": "pets"})
    assert payload == {
        "project_id": P1,
        "query": "pets",
        "similarity_threshold": 0.70,
        "count": 0,
        "results": [],
    }
    assert 5 in _sql(offline.statements[-1])[1].values()  # Settings.retrieval_top_k


# -------------------------------------------------- list / details queries (no server needed)


async def test_list_query_filters_by_project_in_sql_and_loads_only_summary_columns() -> None:
    session = _Session()
    await EndpointRepository(session).list_for_project(  # type: ignore[arg-type]
        P1, method="GET", path_contains="50%_off\\", tag="pets", limit=10, offset=20
    )
    page_sql, page_params = _sql(session.statements[0])
    count_sql, count_params = _sql(session.statements[1])

    for sql, params in ((page_sql, page_params), (count_sql, count_params)):
        assert "endpoints.project_id = %(project_id_1)s" in sql
        assert params["project_id_1"] == P1
        assert "endpoints.http_method = " in sql
        assert "ILIKE" in sql.upper()
        assert "endpoints.tags @> " in sql
    assert "50/%/_off\\" in page_params.values()  # wildcards matched literally
    assert "ESCAPE '/'" in page_sql
    assert page_sql.index("WHERE") < page_sql.index("project_id =") < page_sql.index("LIMIT")
    assert "ORDER BY endpoints.route_path, endpoints.http_method, endpoints.id" in page_sql
    for heavy in ("parameters", "request_body", "responses", "security"):
        assert f"endpoints.{heavy}" not in page_sql
    assert "documents.filename" in page_sql


async def test_details_query_requires_both_endpoint_and_project() -> None:
    session = _Session()
    assert await EndpointRepository(session).get_for_project(P1, E1) is None  # type: ignore[arg-type]
    sql, params = _sql(session.statements[0])
    where = sql[sql.index("WHERE") :]
    assert "endpoints.id = %(" in where
    assert "endpoints.project_id = %(" in where
    assert {E1, P1} <= set(params.values())


async def test_list_tool_serialises_summaries_and_paging(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_list(_self: Any, project_id: str, **kwargs: Any) -> Any:
        calls.append({"project_id": project_id, **kwargs})
        return [(_endpoint_row(), "petstore.yaml")], 3

    monkeypatch.setattr(EndpointRepository, "list_for_project", fake_list)
    payload = await _ok(
        "list_api_endpoints",
        {"project_id": P1, "method": "post", "path": "pets", "limit": 1, "offset": 1},
    )
    assert calls == [
        {"project_id": P1, "method": "POST", "path_contains": "pets", "tag": None}
        | {"limit": 1, "offset": 1}
    ]
    assert payload == {
        "project_id": P1,
        "total": 3,
        "count": 1,
        "limit": 1,
        "offset": 1,
        "has_more": True,
        "endpoints": [
            {
                "endpoint_id": E1,
                "method": "POST",
                "path": "/pets",
                "summary": "Create a pet",
                "description": "Adds a pet to the store.",
                "operation_id": "createPet",
                "tags": ["pets"],
                "document": {"document_id": D1, "filename": "petstore.yaml"},
            }
        ],
    }


async def test_details_tool_serialises_the_full_contract(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        EndpointRepository, "get_for_project", _async_return((_endpoint_row(), _document_row()))
    )
    payload = await _ok("get_endpoint_details", {"project_id": P1, "endpoint_id": E1})

    assert payload["endpoint_id"] == E1
    assert (payload["method"], payload["path"], payload["operation_id"]) == (
        "POST",
        "/pets",
        "createPet",
    )
    assert payload["parameters"] == [
        {
            "name": "X-Request-Id",
            "location": "header",
            "required": False,
            "description": "Trace id",
            "schema_definition": {"type": "string"},
        }
    ]
    assert payload["request_body"]["required"] is True
    assert payload["request_body"]["content"][0]["media_type"] == "application/json"
    assert payload["responses"] == [
        {"status_code": "201", "description": "Created", "content": []},
        {"status_code": "422", "description": "Invalid pet", "content": []},
    ]
    assert payload["security"] == [{"bearerAuth": []}]
    # Only the recursive schemas reachable from this endpoint, followed transitively.
    assert set(payload["recursive_schemas"]) == {PET_REF, "#/x/Owner"}
    assert payload["document"] == {"document_id": D1, "filename": "petstore.yaml"}
    assert "storage" not in json.dumps(payload)  # internal paths are never returned


async def test_details_without_request_body_returns_null(
    offline: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _endpoint_row(http_method="GET", request_body={}, security=[])
    monkeypatch.setattr(
        EndpointRepository, "get_for_project", _async_return((row, _document_row()))
    )
    payload = await _ok("get_endpoint_details", {"project_id": P1, "endpoint_id": E1})
    assert payload["request_body"] is None
    assert payload["recursive_schemas"] == {}


# ------------------------------------------------------------------------- PostgreSQL tests


def _spec() -> ParsedSpecification:
    json_body = ContentSchema(media_type="application/json", schema_definition={"$ref": PET_REF})
    return ParsedSpecification(
        spec_version="3.0",
        endpoints=[
            ParsedEndpoint(
                method="GET",
                path="/pets",
                summary="List pets",
                operation_id="listPets",
                tags=["pets"],
                parameters=[
                    Parameter(
                        name="limit",
                        location="query",
                        required=False,
                        schema_definition={"type": "integer"},
                    )
                ],
                responses=[ParsedResponse(status_code="200", description="OK")],
            ),
            ParsedEndpoint(
                method="POST",
                path="/pets",
                summary="Create a pet",
                operation_id="createPet",
                tags=["pets"],
                request_body=RequestBody(required=True, content=[json_body]),
                responses=[
                    ParsedResponse(status_code="201", description="Created", content=[json_body])
                ],
            ),
            ParsedEndpoint(
                method="GET",
                path="/stores/{storeId}",
                summary="Get a store",
                tags=["stores"],
                parameters=[Parameter(name="storeId", location="path", required=True)],
                responses=[ParsedResponse(status_code="404", description="No such store")],
            ),
        ],
        recursive_schemas={PET_REF: {"type": "object", "properties": {"kids": {"$ref": PET_REF}}}},
    )


async def _seed_endpoints(document_id: str) -> dict[str, str]:
    """Persist ``_spec()`` under the document; return endpoint ids keyed by 'METHOD path'."""
    async with get_session_factory()() as session:
        rows = await EndpointRepository(session).add_parsed_specification(document_id, _spec())
        await session.commit()
        return {f"{row.http_method} {row.route_path}": row.id for row in rows}


async def _seed_project() -> tuple[str, str, dict[str, str]]:
    project_id, document_id = await _seed_document()
    return project_id, document_id, await _seed_endpoints(document_id)


async def _seed_chunk(
    project_id: str, document_id: str, index: int, similarity: float, endpoint_id: str | None
) -> str:
    row = _row(_chunk(project_id, document_id, f"chunk {index}"), index, _at_similarity(similarity))
    row.endpoint_id = endpoint_id
    (chunk_id,) = await _add(row)
    return chunk_id


@pytest.fixture
def fake_embeddings(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    embedder = FakeEmbedder(QUERY)
    monkeypatch.setattr(tools, "get_embedding_service", lambda: embedder)
    return embedder


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_search_returns_relevant_chunks_most_similar_first(
    fake_embeddings: FakeEmbedder,
) -> None:
    project_id, document_id, endpoints = await _seed_project()
    best = await _seed_chunk(project_id, document_id, 0, 0.95, endpoints["POST /pets"])
    good = await _seed_chunk(project_id, document_id, 1, 0.80, None)
    await _seed_chunk(project_id, document_id, 2, 0.50, None)  # below the 0.70 threshold

    payload = await _ok("search_api_docs", {"project_id": project_id, "query": "create a pet"})

    assert [hit["chunk_id"] for hit in payload["results"]] == [best, good]
    first = payload["results"][0]
    assert first["score"] == pytest.approx(0.95, abs=1e-3)
    assert first["endpoint_id"] == endpoints["POST /pets"]
    assert (first["http_method"], first["route_path"]) == ("GET", "/pets")  # from metadata
    assert first["document"] == {"document_id": document_id, "filename": "petstore.yaml"}


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_search_never_returns_another_projects_chunks(
    fake_embeddings: FakeEmbedder,
) -> None:
    mine, my_doc = await _seed_document()
    theirs, their_doc = await _seed_document()
    own = await _seed_chunk(mine, my_doc, 0, 0.75, None)
    await _seed_chunk(theirs, their_doc, 0, 1.0, None)  # a better match, in another project

    payload = await _ok("search_api_docs", {"project_id": mine, "query": "pets", "limit": 10})

    assert [hit["chunk_id"] for hit in payload["results"]] == [own]


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_search_with_nothing_relevant_returns_an_empty_list(
    fake_embeddings: FakeEmbedder,
) -> None:
    project_id, document_id = await _seed_document()
    await _seed_chunk(project_id, document_id, 0, 0.30, None)
    payload = await _ok("search_api_docs", {"project_id": project_id, "query": "weather"})
    assert (payload["count"], payload["results"]) == (0, [])


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_search_unknown_project(fake_embeddings: FakeEmbedder) -> None:
    error = await _error("search_api_docs", {"project_id": str(uuid.uuid4()), "query": "pets"})
    assert error["code"] == "PROJECT_NOT_FOUND"
    assert fake_embeddings.calls == []  # nothing embedded for an unknown project


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_all_endpoints() -> None:
    project_id, document_id, endpoints = await _seed_project()
    payload = await _ok("list_api_endpoints", {"project_id": project_id})
    assert payload["total"] == payload["count"] == 3
    assert payload["has_more"] is False
    assert [(e["method"], e["path"]) for e in payload["endpoints"]] == [
        ("GET", "/pets"),
        ("POST", "/pets"),
        ("GET", "/stores/{storeId}"),
    ]
    first = payload["endpoints"][0]
    assert first["endpoint_id"] == endpoints["GET /pets"]
    assert (first["summary"], first["operation_id"], first["tags"]) == (
        "List pets",
        "listPets",
        ["pets"],
    )
    assert first["document"] == {"document_id": document_id, "filename": "petstore.yaml"}


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_filters() -> None:
    project_id, _, _ = await _seed_project()

    async def paths(**filters: Any) -> list[str]:
        payload = await _ok("list_api_endpoints", {"project_id": project_id, **filters})
        return [f"{e['method']} {e['path']}" for e in payload["endpoints"]]

    assert await paths(method="get") == ["GET /pets", "GET /stores/{storeId}"]
    assert await paths(path="STORES") == ["GET /stores/{storeId}"]
    assert await paths(method="POST", path="/pets") == ["POST /pets"]
    assert await paths(tag="stores") == ["GET /stores/{storeId}"]
    assert await paths(path="%") == []  # wildcard characters match literally


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_pagination() -> None:
    project_id, _, _ = await _seed_project()
    page = await _ok("list_api_endpoints", {"project_id": project_id, "limit": 2, "offset": 2})
    assert (page["total"], page["count"], page["has_more"]) == (3, 1, False)
    assert page["endpoints"][0]["path"] == "/stores/{storeId}"


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_empty_project() -> None:
    project_id, _ = await _seed_document()
    payload = await _ok("list_api_endpoints", {"project_id": project_id})
    assert (payload["total"], payload["endpoints"], payload["has_more"]) == (0, [], False)


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_is_isolated_per_project() -> None:
    mine, _, my_endpoints = await _seed_project()
    await _seed_project()  # another project with identical endpoints
    payload = await _ok("list_api_endpoints", {"project_id": mine})
    assert {e["endpoint_id"] for e in payload["endpoints"]} == set(my_endpoints.values())


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_list_unknown_project() -> None:
    error = await _error("list_api_endpoints", {"project_id": str(uuid.uuid4())})
    assert error["code"] == "PROJECT_NOT_FOUND"


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_get_endpoint_details() -> None:
    project_id, document_id, endpoints = await _seed_project()
    endpoint_id = endpoints["POST /pets"]
    payload = await _ok(
        "get_endpoint_details", {"project_id": project_id, "endpoint_id": endpoint_id.upper()}
    )
    assert payload["endpoint_id"] == endpoint_id
    assert payload["project_id"] == project_id
    assert (payload["method"], payload["path"]) == ("POST", "/pets")
    assert payload["request_body"] == {
        "description": None,
        "required": True,
        "content": [{"media_type": "application/json", "schema_definition": {"$ref": PET_REF}}],
    }
    assert payload["responses"] == [
        {
            "status_code": "201",
            "description": "Created",
            "content": [{"media_type": "application/json", "schema_definition": {"$ref": PET_REF}}],
        }
    ]
    assert payload["security"] == []
    assert list(payload["recursive_schemas"]) == [PET_REF]
    assert payload["document"] == {"document_id": document_id, "filename": "petstore.yaml"}

    store = await _ok(
        "get_endpoint_details",
        {"project_id": project_id, "endpoint_id": endpoints["GET /stores/{storeId}"]},
    )
    assert store["request_body"] is None
    assert store["parameters"][0]["location"] == "path"


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_get_endpoint_details_not_found() -> None:
    project_id, _, _ = await _seed_project()
    error = await _error(
        "get_endpoint_details", {"project_id": project_id, "endpoint_id": str(uuid.uuid4())}
    )
    assert error["code"] == "ENDPOINT_NOT_FOUND"


@requires_postgres
@pytest.mark.usefixtures("db")
async def test_pg_endpoint_of_another_project_is_not_returned() -> None:
    mine, _, _ = await _seed_project()
    _, _, their_endpoints = await _seed_project()
    error = await _error(
        "get_endpoint_details",
        {"project_id": mine, "endpoint_id": their_endpoints["POST /pets"]},
    )
    assert error["code"] == "ENDPOINT_NOT_FOUND"
    assert "POST" not in json.dumps(error)  # nothing about the foreign endpoint is revealed

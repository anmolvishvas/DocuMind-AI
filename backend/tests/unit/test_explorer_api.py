"""API tests for the endpoint catalog routes (the MCP catalog functions are replaced)."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.api.v1 import explorer as explorer_api
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import EndpointNotFoundError
from app.main import create_app
from app.schemas.mcp import (
    DocumentRef,
    EndpointDetails,
    EndpointSummary,
    GetEndpointDetailsInput,
    ListApiEndpointsInput,
    ListApiEndpointsResult,
)

PROJECT = "00000000-0000-4000-8000-000000000001"
ENDPOINT = "00000000-0000-4000-8000-000000000002"
DOC = DocumentRef(document_id="d1", filename="spec.json")


@pytest.fixture
async def http(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    seen: dict[str, Any] = {}

    async def fake_list(_session: Any, params: ListApiEndpointsInput) -> ListApiEndpointsResult:
        seen["list"] = params
        row = EndpointSummary(
            endpoint_id=ENDPOINT, method="GET", path="/pets", tags=["pets"], document=DOC
        )
        return ListApiEndpointsResult(
            project_id=params.project_id,
            total=1,
            count=1,
            limit=params.limit,
            offset=params.offset,
            has_more=False,
            endpoints=[row],
        )

    async def fake_details(_session: Any, params: GetEndpointDetailsInput) -> EndpointDetails:
        if params.endpoint_id != ENDPOINT:
            raise EndpointNotFoundError("nope", code="ENDPOINT_NOT_FOUND")
        return EndpointDetails(
            endpoint_id=ENDPOINT, project_id=params.project_id, method="GET", path="/pets",
            document=DOC,
        )

    monkeypatch.setattr(explorer_api, "list_api_endpoints", fake_list)
    monkeypatch.setattr(explorer_api, "get_endpoint_details", fake_details)
    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
        openai_api_key=SecretStr("test-key"),
        _env_file=None,
    )
    app = create_app(settings)

    async def fake_db() -> AsyncIterator[None]:
        yield None

    app.dependency_overrides[get_db] = fake_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        client.seen = seen  # type: ignore[attr-defined]
        yield client


async def test_list_endpoints_passes_filters(http: httpx.AsyncClient) -> None:
    response = await http.get(
        f"/api/v1/projects/{PROJECT}/endpoints", params={"method": "GET", "tag": "pets", "limit": 5}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["endpoints"][0]["path"] == "/pets"
    params = http.seen["list"]  # type: ignore[attr-defined]
    assert (params.method, params.tag, params.limit) == ("GET", "pets", 5)


async def test_list_endpoints_rejects_bad_query(http: httpx.AsyncClient) -> None:
    base = f"/api/v1/projects/{PROJECT}/endpoints"
    assert (await http.get(base, params={"method": "FETCH"})).status_code == 422
    assert (await http.get(base, params={"limit": 0})).status_code == 422
    assert (await http.get(base, params={"limit": 10_000})).status_code == 422


async def test_malformed_project_id_is_404(http: httpx.AsyncClient) -> None:
    assert (await http.get("/api/v1/projects/not-a-uuid/endpoints")).status_code == 404


async def test_endpoint_details(http: httpx.AsyncClient) -> None:
    response = await http.get(f"/api/v1/projects/{PROJECT}/endpoints/{ENDPOINT}")
    assert response.status_code == 200
    assert response.json()["method"] == "GET"


async def test_unknown_or_malformed_endpoint_is_404(http: httpx.AsyncClient) -> None:
    other = "00000000-0000-4000-8000-000000000009"
    assert (await http.get(f"/api/v1/projects/{PROJECT}/endpoints/{other}")).status_code == 404
    assert (await http.get(f"/api/v1/projects/{PROJECT}/endpoints/xyz")).status_code == 404

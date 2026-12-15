"""API tests for the citation source chunk route (the repository is replaced)."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.api.v1 import chunks as chunks_api
from app.core.config import Settings
from app.core.database import get_db
from app.main import create_app

PROJECT = "00000000-0000-4000-8000-000000000001"
CHUNK = "00000000-0000-4000-8000-000000000003"
OTHER = "00000000-0000-4000-8000-000000000004"


@pytest.fixture
async def http(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    seen: list[tuple[str, str]] = []

    class FakeRepo:
        def __init__(self, _session: Any) -> None: ...

        async def get_in_project(self, project_id: str, chunk_id: str) -> Any:
            seen.append((project_id, chunk_id))
            if (project_id, chunk_id) != (PROJECT, CHUNK):
                return None
            return SimpleNamespace(
                id=CHUNK,
                document_id="doc-1",
                content="GET /pets lists pets.",
                chunk_metadata={
                    "source_filename": " pets.yaml ",
                    "http_method": "GET",
                    "route_path": "/pets",
                },
            )

    monkeypatch.setattr(chunks_api, "ChunkRepository", FakeRepo)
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


async def test_returns_exact_chunk_with_citation_metadata(http: httpx.AsyncClient) -> None:
    response = await http.get(f"/api/v1/projects/{PROJECT}/chunks/{CHUNK}")
    assert response.status_code == 200
    assert response.json() == {
        "chunk_id": CHUNK,
        "document_id": "doc-1",
        "document_filename": "pets.yaml",
        "http_method": "GET",
        "route_path": "/pets",
        "content": "GET /pets lists pets.",
    }


async def test_chunk_of_another_project_is_404(http: httpx.AsyncClient) -> None:
    response = await http.get(f"/api/v1/projects/{OTHER}/chunks/{CHUNK}")
    assert response.status_code == 404
    assert response.json()["code"] == "CHUNK_NOT_FOUND"


async def test_unknown_chunk_is_404(http: httpx.AsyncClient) -> None:
    response = await http.get(f"/api/v1/projects/{PROJECT}/chunks/{OTHER}")
    assert response.status_code == 404


async def test_non_uuid_ids_are_404_without_querying(http: httpx.AsyncClient) -> None:
    response = await http.get(f"/api/v1/projects/{PROJECT}/chunks/not-a-uuid")
    assert response.status_code == 404
    assert http.seen == []  # type: ignore[attr-defined]

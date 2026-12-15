"""API tests for projects, project-linked uploads and document status.

The application is the real FastAPI app (real routing, validation, TASK-201 validator, error
handlers, background tasks). The database is replaced by ``FakeDb`` and embeddings by
``FakeEmbedder``; nothing here touches PostgreSQL or OpenAI.
"""

import contextlib
import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app.api.v1 import documents as documents_api
from app.api.v1 import projects as projects_api
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import PersistenceError
from app.ingestion import upload as upload_module
from app.ingestion.pipeline import IngestionPipeline
from app.ingestion.validator import MAX_UPLOAD_BYTES, UploadValidator
from app.main import create_app
from app.models.document import DocumentStatus

from .ingestion_fakes import (
    FakeChunkRepo,
    FakeDb,
    FakeDocumentRepo,
    FakeEmbedder,
    FakeEndpointRepo,
    FakeProjectRepo,
    FakeSession,
    WhitespaceCounter,
    embedding_error,
)
from .test_unstructured_parsers import make_pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openapi"
UNKNOWN_PROJECT = "00000000-0000-4000-8000-000000000000"
MARKDOWN = b"# Guide\n\nHello there.\n"


class Env:
    def __init__(self, http: httpx.AsyncClient, db: FakeDb, embedder: FakeEmbedder, store: Path):
        self.http = http
        self.db = db
        self.embedder = embedder
        self.store = store

    def staged(self) -> list[Path]:
        return sorted(self.store.iterdir()) if self.store.exists() else []

    async def upload(
        self,
        name: str,
        data: bytes,
        content_type: str,
        project_id: str | None = None,
    ) -> httpx.Response:
        form = {} if project_id is None else {"project_id": project_id}
        return await self.http.post(
            "/api/v1/documents/upload",
            files={"file": (name, data, content_type)},
            data=form,
        )


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    db = FakeDb()
    embedder = FakeEmbedder()
    store = tmp_path / "staged"
    session = FakeSession(db)

    for module in (projects_api, upload_module):
        monkeypatch.setattr(module, "ProjectRepository", lambda _s: FakeProjectRepo(db))
    for module in (projects_api, documents_api, upload_module):
        monkeypatch.setattr(module, "DocumentRepository", lambda _s: FakeDocumentRepo(db))

    async def job(document_id: str) -> None:
        pipeline = IngestionPipeline(
            session,  # type: ignore[arg-type]
            embedder,
            documents=FakeDocumentRepo(db),  # type: ignore[arg-type]
            endpoints=FakeEndpointRepo(db),  # type: ignore[arg-type]
            chunks=FakeChunkRepo(db),  # type: ignore[arg-type]
            counter=WhitespaceCounter(),
        )
        with contextlib.suppress(Exception):  # the failure is recorded on the document under test
            await pipeline.ingest(document_id)

    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
        openai_api_key=SecretStr("test-key"),
        _env_file=None,
    )
    app = create_app(settings)

    async def fake_db() -> AsyncIterator[FakeSession]:
        yield session

    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[documents_api.get_upload_validator] = lambda: UploadValidator(store)
    app.dependency_overrides[documents_api.get_ingestion_job] = lambda: job
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Env(http, db, embedder, store)


# ------------------------------------------------------------------------------ projects


async def test_create_project(env: Env) -> None:
    response = await env.http.post("/api/v1/projects", json={"name": "  Payments  "})

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Payments"  # trimmed
    assert re.fullmatch(r"[0-9a-f-]{36}", body["id"])
    assert body["description"] is None
    assert body["created_at"] and body["updated_at"]


@pytest.mark.parametrize(
    "payload", [{"name": ""}, {"name": "   "}, {}, {"name": None}, {"name": 5}]
)
async def test_create_project_rejects_empty_or_invalid_names(
    env: Env, payload: dict[str, object]
) -> None:
    response = await env.http.post("/api/v1/projects", json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert env.db.projects == {}


async def test_create_project_rejects_names_longer_than_the_column(env: Env) -> None:
    response = await env.http.post("/api/v1/projects", json={"name": "x" * 256})
    assert response.status_code == 422


async def test_list_projects_is_empty_without_projects(env: Env) -> None:
    response = await env.http.get("/api/v1/projects")
    assert response.status_code == 200
    assert response.json() == []


async def test_list_projects_returns_a_json_array(env: Env) -> None:
    env.db.add_project("A")
    env.db.add_project("B")

    response = await env.http.get("/api/v1/projects")

    assert [p["name"] for p in response.json()] == ["B", "A"]
    assert set(response.json()[0]) == {"id", "name", "description", "created_at", "updated_at"}


async def test_get_project_and_unknown_project_404(env: Env) -> None:
    project = env.db.add_project("A")

    found = await env.http.get(f"/api/v1/projects/{project.id}")
    missing = await env.http.get(f"/api/v1/projects/{UNKNOWN_PROJECT}")

    assert found.status_code == 200 and found.json()["id"] == project.id
    assert missing.status_code == 404
    assert missing.json()["code"] == "PROJECT_NOT_FOUND"


async def test_project_persistence_errors_are_500_without_internals(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        async def add(self, *_: object) -> None:
            raise PersistenceError("Failed to create the project.")

    monkeypatch.setattr(projects_api, "ProjectRepository", lambda _s: Broken())

    response = await env.http.post("/api/v1/projects", json={"name": "A"})

    assert response.status_code == 500
    assert response.json()["code"] == "PERSISTENCE_ERROR"


# ------------------------------------------------------------------------------ uploads


@pytest.mark.parametrize(
    ("name", "data", "content_type", "expected_type"),
    [
        (
            "spec.json",
            (FIXTURES / "petstore_2_0.json").read_bytes(),
            "application/json",
            "openapi_json",
        ),
        (
            "spec.yaml",
            (FIXTURES / "petstore_3_0.yaml").read_bytes(),
            "application/yaml",
            "openapi_yaml",
        ),
        ("spec.yml", (FIXTURES / "petstore_3_0.yaml").read_bytes(), "text/yaml", "openapi_yaml"),
        ("guide.md", MARKDOWN, "text/markdown", "markdown"),
        ("notes.txt", b"plain notes", "text/plain", "text"),
        ("manual.pdf", make_pdf(["Manual text"]), "application/pdf", "pdf"),
    ],
)
async def test_valid_uploads_are_persisted_linked_to_the_project_and_ingested(
    env: Env, name: str, data: bytes, content_type: str, expected_type: str
) -> None:
    project = env.db.add_project()

    response = await env.upload(name, data, content_type, project.id)

    assert response.status_code == 201
    body = response.json()
    assert body["project_id"] == project.id
    assert body["filename"] == name
    assert body["file_type"] == expected_type
    assert body["status"] == "PENDING"  # honest: ingestion starts after the response
    assert "storage_path" not in body and str(env.store) not in response.text
    document = env.db.documents[body["id"]]
    assert document.project_id == project.id
    assert (env.store / Path(document.storage_path).name).read_bytes() == data

    status = (await env.http.get(f"/api/v1/documents/{body['id']}")).json()
    assert status["status"] == "READY"
    assert status["completed_at"] == status["updated_at"]
    assert status["error_message"] is None
    assert env.db.committed_chunks[body["id"]]
    assert all(
        e["chunk"].metadata.project_id == project.id for e in env.db.committed_chunks[body["id"]]
    )


async def test_upload_without_project_id_is_rejected(env: Env) -> None:
    response = await env.upload("a.md", MARKDOWN, "text/markdown")

    assert response.status_code == 422
    assert env.staged() == []


@pytest.mark.parametrize("project_id", ["", "not-a-uuid", "1", "../../etc/passwd"])
async def test_upload_rejects_malformed_project_ids(env: Env, project_id: str) -> None:
    response = await env.upload("a.md", MARKDOWN, "text/markdown", project_id)

    assert response.status_code == 422
    assert env.staged() == [] and env.db.documents == {}


async def test_upload_to_unknown_project_is_404_and_stages_nothing(env: Env) -> None:
    response = await env.upload("a.md", MARKDOWN, "text/markdown", UNKNOWN_PROJECT)

    assert response.status_code == 404
    assert response.json()["code"] == "PROJECT_NOT_FOUND"
    assert env.staged() == [] and env.db.documents == {}


async def test_unsupported_extension_is_rejected(env: Env) -> None:
    project = env.db.add_project()

    response = await env.upload("run.exe", b"abc", "text/plain", project.id)

    assert response.status_code == 400
    assert response.json()["code"] == "UNSUPPORTED_EXTENSION"
    assert env.db.documents == {} and env.staged() == []


async def test_invalid_content_is_rejected_without_leaking_paths(env: Env) -> None:
    project = env.db.add_project()

    response = await env.upload("a.pdf", b"not a pdf", "application/pdf", project.id)

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_CONTENT"
    assert str(env.store) not in response.text
    assert env.db.documents == {} and env.staged() == []


async def test_oversized_upload_is_413(env: Env) -> None:
    project = env.db.add_project()

    response = await env.upload("big.txt", b"a" * (MAX_UPLOAD_BYTES + 1), "text/plain", project.id)

    assert response.status_code == 413
    assert response.json()["code"] == "FILE_TOO_LARGE"
    assert env.db.documents == {} and env.staged() == []


async def test_same_filename_twice_in_a_project_conflicts_but_not_across_projects(
    env: Env,
) -> None:
    one, two = env.db.add_project("one"), env.db.add_project("two")
    assert (await env.upload("a.md", MARKDOWN, "text/markdown", one.id)).status_code == 201

    again = await env.upload("a.md", MARKDOWN, "text/markdown", one.id)
    elsewhere = await env.upload("a.md", MARKDOWN, "text/markdown", two.id)

    assert again.status_code == 409
    assert again.json()["code"] == "DOCUMENT_ALREADY_EXISTS"
    assert elsewhere.status_code == 201
    assert len(env.staged()) == 2  # the rejected duplicate was never staged


async def test_same_content_under_another_filename_conflicts_within_a_project(env: Env) -> None:
    one, two = env.db.add_project("one"), env.db.add_project("two")
    assert (await env.upload("a.md", MARKDOWN, "text/markdown", one.id)).status_code == 201

    renamed = await env.upload("copy.md", MARKDOWN, "text/markdown", one.id)
    other_project = await env.upload("copy.md", MARKDOWN, "text/markdown", two.id)
    changed = await env.upload("b.md", MARKDOWN + b"more\n", "text/markdown", one.id)

    assert renamed.status_code == 409
    assert renamed.json()["code"] == "DOCUMENT_CONTENT_EXISTS"
    assert "a.md" in renamed.json()["error"]
    assert other_project.status_code == 201  # duplicates are per project
    assert changed.status_code == 201  # different bytes are a different document
    assert len(env.staged()) == 3  # the rejected duplicate's staged file was removed


async def test_identical_content_is_accepted_again_once_the_first_upload_failed(env: Env) -> None:
    project = env.db.add_project()
    env.embedder.error = embedding_error()
    first = (await env.upload("a.md", MARKDOWN, "text/markdown", project.id)).json()
    assert (await env.http.get(f"/api/v1/documents/{first['id']}")).json()["status"] == "FAILED"

    env.embedder.error = None
    retry = await env.upload("renamed.md", MARKDOWN, "text/markdown", project.id)

    assert retry.status_code == 201


async def test_a_failed_document_is_replaced_by_a_new_upload_of_the_same_name(env: Env) -> None:
    project = env.db.add_project()
    env.embedder.error = embedding_error()
    first = (await env.upload("a.md", MARKDOWN, "text/markdown", project.id)).json()
    assert (await env.http.get(f"/api/v1/documents/{first['id']}")).json()["status"] == "FAILED"
    old_file = Path(env.db.documents[first["id"]].storage_path)
    assert old_file in env.staged()  # kept after a failure, so the document can be re-ingested

    env.embedder.error = None
    second = await env.upload("a.md", MARKDOWN, "text/markdown", project.id)

    assert second.status_code == 201
    assert first["id"] not in env.db.documents  # no stale failed record
    assert old_file not in env.staged()  # and no orphaned file
    assert len(env.staged()) == 1
    assert (await env.http.get(f"/api/v1/documents/{second.json()['id']}")).json()[
        "status"
    ] == "READY"


async def test_database_failure_while_recording_the_upload_removes_the_staged_file(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = env.db.add_project()

    class Broken(FakeDocumentRepo):
        async def add(self, *_: object) -> None:  # type: ignore[override]
            raise PersistenceError("Failed to save the document.")

    monkeypatch.setattr(upload_module, "DocumentRepository", lambda _s: Broken(env.db))

    response = await env.upload("a.md", MARKDOWN, "text/markdown", project.id)

    assert response.status_code == 500
    assert env.staged() == []


# ------------------------------------------------------------------------------ status API


async def test_failed_ingestion_is_reported_honestly_with_a_safe_error(env: Env) -> None:
    project = env.db.add_project()

    response = await env.upload("bad.yaml", b"hello: world\n", "application/yaml", project.id)

    document_id = response.json()["id"]
    status = (await env.http.get(f"/api/v1/documents/{document_id}")).json()
    assert status["status"] == "FAILED"
    assert status["error_message"]
    assert status["completed_at"] is not None
    assert str(env.store) not in str(status)
    assert document_id not in env.db.committed_chunks


async def test_document_status_unknown_id_404(env: Env) -> None:
    response = await env.http.get(f"/api/v1/documents/{UNKNOWN_PROJECT}")

    assert response.status_code == 404
    assert response.json()["code"] == "DOCUMENT_NOT_FOUND"


async def test_pending_document_has_no_completion_time(env: Env) -> None:
    project = env.db.add_project()
    from app.models.document import DocumentFileType

    document = env.db.add_document(project.id, "x", DocumentFileType.MARKDOWN)
    assert document.status is DocumentStatus.PENDING

    body = (await env.http.get(f"/api/v1/documents/{document.id}")).json()

    assert body["status"] == "PENDING" and body["completed_at"] is None


async def test_project_document_listing(env: Env) -> None:
    one, two = env.db.add_project("one"), env.db.add_project("two")
    await env.upload("a.md", MARKDOWN, "text/markdown", one.id)
    await env.upload("b.txt", b"notes", "text/plain", two.id)

    listed = (await env.http.get(f"/api/v1/projects/{one.id}/documents")).json()
    missing = await env.http.get(f"/api/v1/projects/{UNKNOWN_PROJECT}/documents")

    assert [d["filename"] for d in listed] == ["a.md"]
    assert missing.status_code == 404

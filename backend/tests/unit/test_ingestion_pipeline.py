"""Tests for the ingestion pipeline (parse -> chunk -> embed -> store -> status).

Uses the real parsers and chunkers (TASK-202/203/301) on real files; only the database
(``FakeDb``) and the embedding provider (``FakeEmbedder``) are fakes. Nothing here touches
PostgreSQL or OpenAI.
"""

from pathlib import Path
from typing import Any

import pytest

from app.core.exceptions import (
    DocumentNotFoundError,
    DocumentParsingError,
    EmbeddingError,
    IngestionError,
    PersistenceError,
)
from app.ingestion import pipeline as pipeline_module
from app.ingestion.markdown_parser import parse_markdown
from app.ingestion.openapi_parser import parse_openapi
from app.ingestion.pipeline import UNEXPECTED_ERROR_MESSAGE, IngestionPipeline
from app.models.document import Document, DocumentFileType, DocumentStatus

from .ingestion_fakes import (
    FakeChunkRepo,
    FakeDb,
    FakeDocumentRepo,
    FakeEmbedder,
    FakeEndpointRepo,
    FakeSession,
    WhitespaceCounter,
    embedding_error,
)
from .test_unstructured_parsers import make_pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openapi"
MARKDOWN = b"# Guide\n\nIntro text.\n\n## Auth\n\nSend a bearer token.\n\n```bash\ncurl -H x\n```\n"


class Setup:
    def __init__(self, db: FakeDb, embedder: FakeEmbedder, tmp_path: Path) -> None:
        self.db = db
        self.embedder = embedder
        self.tmp_path = tmp_path
        self.project = db.add_project()

    def document(
        self, file_type: DocumentFileType, content: bytes | None, name: str = "spec.yaml"
    ) -> Document:
        path = self.tmp_path / f"{name}.bin"
        if content is not None:
            path.write_bytes(content)
        return self.db.add_document(self.project.id, str(path), file_type, name)

    def pipeline(self) -> IngestionPipeline:
        db = self.db
        return IngestionPipeline(
            FakeSession(db),  # type: ignore[arg-type]
            self.embedder,
            documents=FakeDocumentRepo(db),  # type: ignore[arg-type]
            endpoints=FakeEndpointRepo(db),  # type: ignore[arg-type]
            chunks=FakeChunkRepo(db),  # type: ignore[arg-type]
            counter=WhitespaceCounter(),
        )


def status_of(doc: Document) -> DocumentStatus:
    return doc.status


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(FakeDb(), FakeEmbedder(), tmp_path)


# ------------------------------------------------------------------------------ success paths


@pytest.mark.parametrize(
    ("file_type", "fixture"),
    [
        (DocumentFileType.OPENAPI_YAML, "petstore_3_0.yaml"),
        (DocumentFileType.OPENAPI_JSON, "petstore_2_0.json"),
    ],
)
async def test_openapi_documents_use_the_openapi_parser_and_endpoint_chunks(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, file_type: DocumentFileType, fixture: str
) -> None:
    calls: list[int] = []
    real_parse = parse_openapi

    def spy(content: Any) -> Any:
        calls.append(len(content))
        return real_parse(content)

    monkeypatch.setattr(pipeline_module, "parse_openapi", spy)
    doc = setup.document(file_type, (FIXTURES / fixture).read_bytes(), fixture)

    await setup.pipeline().ingest(doc.id)

    assert len(calls) == 1
    stored = setup.db.chunks[doc.id]
    endpoints = setup.db.endpoints[doc.id]
    assert stored and len(stored) == len(endpoints)  # one endpoint chunk per endpoint
    for entry, endpoint_id in zip(stored, endpoints, strict=True):
        metadata = entry["chunk"].metadata
        assert metadata.chunk_type == "endpoint"
        assert metadata.project_id == setup.project.id
        assert metadata.document_id == doc.id
        assert metadata.source_filename == fixture
        assert metadata.http_method and metadata.route_path
        assert entry["endpoint_id"] == endpoint_id  # chunk is linked to its catalog row
    assert doc.status is DocumentStatus.READY
    assert doc.error_message is None


async def test_markdown_uses_the_markdown_parser_and_narrative_chunks(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bytes] = []

    def spy(content: bytes) -> Any:
        seen.append(content)
        return parse_markdown(content)

    monkeypatch.setattr(pipeline_module, "parse_markdown", spy)
    monkeypatch.setattr(
        pipeline_module, "parse_openapi", lambda c: pytest.fail("OpenAPI parser used for Markdown")
    )
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    await setup.pipeline().ingest(doc.id)

    assert seen == [MARKDOWN]
    stored = setup.db.chunks[doc.id]
    assert {e["chunk"].metadata.chunk_type for e in stored} == {"narrative"}
    assert any(e["chunk"].metadata.heading_path == ["Guide", "Auth"] for e in stored)
    assert all(e["endpoint_id"] is None for e in stored)
    assert setup.db.endpoints.get(doc.id, []) == []
    assert doc.status is DocumentStatus.READY


async def test_pdf_text_is_extracted_chunked_and_stored(setup: Setup) -> None:
    pdf = make_pdf(["Orders API overview", "Refund policy details"])
    doc = setup.document(DocumentFileType.PDF, pdf, "manual.pdf")

    await setup.pipeline().ingest(doc.id)

    text = " ".join(e["chunk"].content for e in setup.db.chunks[doc.id])
    assert "Orders API overview" in text and "Refund policy details" in text
    assert doc.status is DocumentStatus.READY


async def test_plain_text_is_chunked_as_narrative(setup: Setup) -> None:
    doc = setup.document(DocumentFileType.TEXT, b"# not a heading\nJust notes.", "notes.txt")

    await setup.pipeline().ingest(doc.id)

    (entry,) = setup.db.chunks[doc.id]
    assert entry["chunk"].metadata.heading_path == []
    assert "# not a heading" in entry["chunk"].content


async def test_embeddings_are_requested_once_for_the_chunks_and_stored_in_order(
    setup: Setup,
) -> None:
    doc = setup.document(
        DocumentFileType.OPENAPI_YAML, (FIXTURES / "petstore_3_0.yaml").read_bytes()
    )

    await setup.pipeline().ingest(doc.id)

    (call,) = setup.embedder.calls
    stored = setup.db.chunks[doc.id]
    assert [e["chunk"] for e in stored] == call
    assert len({e["embedding"][0] for e in stored}) == len(stored)  # one vector per chunk, ordered


async def test_status_is_committed_at_every_stage_and_ready_only_at_the_end(
    setup: Setup,
) -> None:
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    await setup.pipeline().ingest(doc.id)

    assert setup.db.commit_statuses == [
        DocumentStatus.PARSING,
        DocumentStatus.INDEXING,
        DocumentStatus.READY,
    ]
    assert setup.db.committed_chunks[doc.id]  # chunks are committed together with READY


async def test_retry_replaces_chunks_instead_of_duplicating_them(setup: Setup) -> None:
    doc = setup.document(
        DocumentFileType.OPENAPI_YAML, (FIXTURES / "petstore_3_0.yaml").read_bytes()
    )
    await setup.pipeline().ingest(doc.id)
    first = len(setup.db.chunks[doc.id])

    await setup.pipeline().ingest(doc.id)

    assert len(setup.db.chunks[doc.id]) == first
    assert len(setup.db.endpoints[doc.id]) == first
    assert doc.status is DocumentStatus.READY


async def test_failed_document_can_be_retried_and_clears_its_error(setup: Setup) -> None:
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")
    setup.embedder.error = embedding_error()
    with pytest.raises(EmbeddingError):
        await setup.pipeline().ingest(doc.id)
    assert status_of(doc) is DocumentStatus.FAILED

    setup.embedder.error = None
    await setup.pipeline().ingest(doc.id)

    assert status_of(doc) is DocumentStatus.READY
    assert doc.error_message is None


# ------------------------------------------------------------------------------ failures


async def test_invalid_openapi_marks_the_document_failed_with_a_safe_message(
    setup: Setup,
) -> None:
    doc = setup.document(DocumentFileType.OPENAPI_YAML, b"hello: world\n")

    with pytest.raises(DocumentParsingError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert doc.error_message
    assert str(setup.tmp_path) not in doc.error_message
    assert doc.id not in setup.db.chunks
    assert setup.embedder.calls == []  # nothing was embedded (or paid for)


async def test_openapi_without_operations_is_rejected(setup: Setup) -> None:
    spec = b'openapi: 3.0.3\ninfo: {title: t, version: "1"}\npaths: {}\n'
    doc = setup.document(DocumentFileType.OPENAPI_YAML, spec)

    with pytest.raises(DocumentParsingError) as caught:
        await setup.pipeline().ingest(doc.id)

    assert caught.value.code == "NO_ENDPOINTS"
    assert doc.status is DocumentStatus.FAILED


async def test_corrupt_pdf_fails(setup: Setup) -> None:
    doc = setup.document(DocumentFileType.PDF, b"%PDF-1.4\ngarbage", "bad.pdf")

    with pytest.raises(DocumentParsingError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED


@pytest.mark.parametrize(
    ("file_type", "content"),
    [
        (DocumentFileType.TEXT, b"   \n\n  "),
        (DocumentFileType.MARKDOWN, b"# Only a heading\n"),
        (DocumentFileType.PDF, make_pdf([None])),
    ],
)
async def test_empty_extracted_content_fails(
    setup: Setup, file_type: DocumentFileType, content: bytes
) -> None:
    doc = setup.document(file_type, content, "empty")

    with pytest.raises(IngestionError) as caught:
        await setup.pipeline().ingest(doc.id)

    assert caught.value.code == "EMPTY_DOCUMENT"
    assert doc.status is DocumentStatus.FAILED
    assert setup.embedder.calls == []


async def test_missing_staged_file_fails_without_leaking_the_path(setup: Setup) -> None:
    doc = setup.document(DocumentFileType.MARKDOWN, None, "gone.md")

    with pytest.raises(IngestionError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert doc.error_message == "The uploaded file is no longer available."


async def test_unknown_document_raises_not_found(setup: Setup) -> None:
    with pytest.raises(DocumentNotFoundError):
        await setup.pipeline().ingest("00000000-0000-0000-0000-000000000000")


async def test_embedding_failure_marks_failed_and_stores_nothing(setup: Setup) -> None:
    setup.embedder.error = embedding_error()
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    with pytest.raises(EmbeddingError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert doc.error_message == "embedding provider returned HTTP 500"
    assert setup.db.committed_chunks.get(doc.id) is None
    assert setup.db.committed_state[doc.id][0] is DocumentStatus.FAILED  # failure is persisted


async def test_storage_failure_never_leaves_a_ready_document(setup: Setup) -> None:
    setup.db.fail_chunk_write = PersistenceError("Failed to store document chunks.")
    doc = setup.document(
        DocumentFileType.OPENAPI_YAML, (FIXTURES / "petstore_3_0.yaml").read_bytes()
    )

    with pytest.raises(PersistenceError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert DocumentStatus.READY not in setup.db.commit_statuses
    assert setup.db.committed_endpoints.get(doc.id, []) == []  # endpoints rolled back with it
    assert setup.db.rollbacks >= 1


async def test_commit_failure_of_the_final_transaction_does_not_leave_ready(
    setup: Setup,
) -> None:
    setup.db.fail_commit_when_status = DocumentStatus.READY
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    with pytest.raises(PersistenceError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert setup.db.committed_state[doc.id][0] is DocumentStatus.FAILED
    assert doc.id not in setup.db.committed_chunks


async def test_unexpected_errors_are_recorded_generically_and_still_raised(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_: bytes) -> Any:
        raise RuntimeError("secret /srv/internal/path sk-123")

    monkeypatch.setattr(pipeline_module, "parse_markdown", boom)
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    with pytest.raises(RuntimeError):
        await setup.pipeline().ingest(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert doc.error_message == UNEXPECTED_ERROR_MESSAGE
    assert "sk-123" not in (doc.error_message or "")


async def test_long_error_messages_are_truncated(setup: Setup) -> None:
    setup.embedder.error = EmbeddingError("x" * 5000)
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    with pytest.raises(EmbeddingError):
        await setup.pipeline().ingest(doc.id)

    assert doc.error_message is not None and len(doc.error_message) == 500


async def test_background_job_logs_and_swallows_only_at_the_task_boundary(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Factory:
        def __call__(self) -> "Factory":
            return self

        async def __aenter__(self) -> FakeSession:
            return FakeSession(setup.db)

        async def __aexit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr(pipeline_module, "get_session_factory", lambda: Factory())
    monkeypatch.setattr(pipeline_module, "DocumentRepository", lambda s: FakeDocumentRepo(s.db))
    monkeypatch.setattr(pipeline_module, "EndpointRepository", lambda s: FakeEndpointRepo(s.db))
    monkeypatch.setattr(pipeline_module, "ChunkRepository", lambda s: FakeChunkRepo(s.db))
    embedder = FakeEmbedder(embedding_error())
    doc = setup.document(DocumentFileType.MARKDOWN, MARKDOWN, "guide.md")

    await pipeline_module.create_ingestion_job(lambda: embedder)(doc.id)

    assert doc.status is DocumentStatus.FAILED
    assert "background ingestion ended in failure" in caplog.text


# ------------------------------------------------------------------ ChunkRepository input checks


@pytest.mark.parametrize("case", ["count", "dimensions", "document"])
async def test_chunk_repository_rejects_inconsistent_input_before_touching_the_database(
    setup: Setup, case: str
) -> None:
    from app.repositories.chunk import ChunkRepository
    from app.schemas.chunk import Chunk, ChunkMetadata

    chunk = Chunk(
        content="x",
        metadata=ChunkMetadata(
            project_id="p",
            document_id="d",
            source_filename="f",
            chunk_type="narrative",
            token_count=1,
        ),
    )
    repository = ChunkRepository(None)  # type: ignore[arg-type]  # never reached
    vectors = {"count": [], "dimensions": [[0.0]], "document": [[0.0] * 1536]}[case]
    document_id = "other" if case == "document" else "d"

    with pytest.raises(PersistenceError) as caught:
        await repository.replace_for_document(document_id, [chunk], vectors)

    assert caught.value.code == "CHUNK_STORE_MISMATCH"

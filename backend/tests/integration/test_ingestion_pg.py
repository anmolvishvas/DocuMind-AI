"""Ingestion against a real PostgreSQL + pgvector (skipped without ``TEST_DATABASE_URL``).

The schema is built by the real Alembic migrations (see ``test_pgvector_indexing.db``). The
embedding provider is a deterministic fake: these tests prove the *database* behaviour
(transactions, cascades, retrieval by project), not OpenAI.
"""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.database import get_session_factory
from app.core.exceptions import EmbeddingError
from app.ingestion.pipeline import IngestionPipeline
from app.models import Document, DocumentChunk, DocumentFileType, DocumentStatus, Endpoint
from app.rag.retriever import VectorRetriever
from app.repositories.document import DocumentRepository
from app.repositories.project import ProjectRepository

from ..unit.ingestion_fakes import FakeEmbedder, WhitespaceCounter
from .test_pgvector_indexing import (  # noqa: F401  (fixtures are used by name)
    db,
    pg_db,
    requires_postgres,
)

pytestmark = [pytest.mark.asyncio, requires_postgres]

SPEC = (
    Path(__file__).resolve().parents[1] / "fixtures" / "openapi" / "petstore_3_0.yaml"
).read_bytes()


async def _document(tmp_path: Path, name: str = "petstore.yaml") -> tuple[str, str]:
    path = tmp_path / name
    path.write_bytes(SPEC)
    async with get_session_factory()() as session:
        project = await ProjectRepository(session).add("P")
        document = await DocumentRepository(session).add(
            project.id, name, DocumentFileType.OPENAPI_YAML, str(path)
        )
        await session.commit()
        return project.id, document.id


async def _ingest(document_id: str, embedder: FakeEmbedder) -> None:
    async with get_session_factory()() as session:
        await IngestionPipeline(session, embedder, counter=WhitespaceCounter()).ingest(document_id)


async def _counts(document_id: str) -> tuple[int, int, DocumentStatus]:
    async with get_session_factory()() as session:
        chunks = await session.scalar(
            select(func.count())
            .select_from(DocumentChunk)
            .where(DocumentChunk.document_id == document_id)
        )
        endpoints = await session.scalar(
            select(func.count()).select_from(Endpoint).where(Endpoint.document_id == document_id)
        )
        document = await session.get(Document, document_id)
        assert document is not None
        return chunks or 0, endpoints or 0, document.status


@pytest.mark.usefixtures("db")
async def test_ingestion_persists_endpoints_and_chunks_and_is_retrievable_by_project(
    tmp_path: Path,
) -> None:
    project_id, document_id = await _document(tmp_path)
    embedder = FakeEmbedder()

    await _ingest(document_id, embedder)

    chunks, endpoints, status = await _counts(document_id)
    assert status is DocumentStatus.READY
    assert chunks == endpoints > 0
    async with get_session_factory()() as session:
        retriever = VectorRetriever(session, embedder)
        # the stored vector of chunk 0 is its own best match, for the right project only
        stored = await session.scalar(
            select(DocumentChunk.embedding).where(
                DocumentChunk.document_id == document_id, DocumentChunk.chunk_index == 0
            )
        )
        assert stored is not None
        hits = await retriever.retrieve_by_embedding(project_id, list(stored))
        assert hits and hits[0].document_id == document_id
        assert hits[0].metadata["source_filename"] == "petstore.yaml"
        other = "00000000-0000-4000-8000-000000000000"
        assert await retriever.retrieve_by_embedding(other, list(stored)) == []


@pytest.mark.usefixtures("db")
async def test_retry_does_not_duplicate_chunks_or_endpoints(tmp_path: Path) -> None:
    _, document_id = await _document(tmp_path)
    await _ingest(document_id, FakeEmbedder())
    first = await _counts(document_id)

    await _ingest(document_id, FakeEmbedder())

    assert await _counts(document_id) == first


@pytest.mark.usefixtures("db")
async def test_embedding_failure_leaves_failed_status_and_no_chunks(tmp_path: Path) -> None:
    _, document_id = await _document(tmp_path)

    with pytest.raises(EmbeddingError):
        await _ingest(document_id, FakeEmbedder(EmbeddingError("boom")))

    chunks, endpoints, status = await _counts(document_id)
    assert (chunks, endpoints, status) == (0, 0, DocumentStatus.FAILED)

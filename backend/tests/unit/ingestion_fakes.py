"""In-memory stand-ins for the session, repositories and embedder used by ingestion tests.

``FakeDb`` models transactions closely enough to test commit/rollback behaviour: repository writes
are *pending* until ``commit()`` and are discarded by ``rollback()``. It is NOT PostgreSQL; the
real-database behaviour is covered by ``tests/integration/test_ingestion_pg.py`` (skipped
without ``TEST_DATABASE_URL``).
"""

import uuid
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.core.exceptions import EmbeddingError, PersistenceError
from app.models.chunk import EMBEDDING_DIMENSIONS
from app.models.document import Document, DocumentFileType, DocumentStatus
from app.models.project import Project
from app.schemas.chunk import Chunk
from app.schemas.endpoint import ParsedSpecification


class WhitespaceCounter:
    """One token per whitespace-separated word (no tokenizer download needed)."""

    def count(self, text: str) -> int:
        return len(text.split())


def vector(seed: float = 0.5) -> list[float]:
    return [seed] * EMBEDDING_DIMENSIONS


class FakeEmbedder:
    """Never touches the network. ``error`` makes every call fail."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[list[Chunk]] = []

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [vector() for _ in texts]

    async def embed_chunks(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        self.calls.append(list(chunks))
        if self.error is not None:
            raise self.error
        return [vector(0.1 + i / 1000) for i, _ in enumerate(chunks)]


class FakeDb:
    """Shared state of the fake session and the fake repositories."""

    def __init__(self) -> None:
        self.projects: dict[str, Project] = {}
        self.documents: dict[str, Document] = {}
        self.committed_state: dict[str, tuple[DocumentStatus, str | None]] = {}
        self.commit_statuses: list[DocumentStatus | None] = []  # status of the last doc at commits
        self.endpoints: dict[str, list[str]] = {}
        self.committed_endpoints: dict[str, list[str]] = {}
        self.chunks: dict[str, list[dict[str, Any]]] = {}
        self.committed_chunks: dict[str, list[dict[str, Any]]] = {}
        self.fail_chunk_write: Exception | None = None
        self.fail_commit_when_status: DocumentStatus | None = None
        self.rollbacks = 0
        self.commits = 0

    # session API ---------------------------------------------------------------------------
    async def commit(self) -> None:
        if self.fail_commit_when_status is not None and any(
            d.status is self.fail_commit_when_status for d in self.documents.values()
        ):
            raise PersistenceError("commit failed")
        self.commits += 1
        for doc in self.documents.values():
            self.committed_state[doc.id] = (doc.status, doc.error_message)
        last = next(reversed(self.documents.values()), None)
        self.commit_statuses.append(last.status if last else None)
        self.committed_endpoints = deepcopy(self.endpoints)
        self.committed_chunks = deepcopy(self.chunks)

    async def rollback(self) -> None:
        self.rollbacks += 1
        for doc_id in list(self.documents):
            if doc_id not in self.committed_state:
                del self.documents[doc_id]
                continue
            self.documents[doc_id].status, self.documents[doc_id].error_message = (
                self.committed_state[doc_id]
            )
        self.endpoints = deepcopy(self.committed_endpoints)
        self.chunks = deepcopy(self.committed_chunks)

    # helpers -------------------------------------------------------------------------------
    def add_project(self, name: str = "Demo") -> Project:
        now = datetime.now(UTC)
        project = Project(
            id=str(uuid.uuid4()), name=name, description=None, created_at=now, updated_at=now
        )
        self.projects[project.id] = project
        return project

    def add_document(
        self,
        project_id: str,
        storage_path: str,
        file_type: DocumentFileType,
        filename: str = "spec.yaml",
        status: DocumentStatus = DocumentStatus.PENDING,
    ) -> Document:
        now = datetime.now(UTC)
        doc = Document(
            id=str(uuid.uuid4()),
            project_id=project_id,
            filename=filename,
            file_type=file_type,
            storage_path=storage_path,
            status=status,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self.documents[doc.id] = doc
        self.committed_state[doc.id] = (doc.status, doc.error_message)
        return doc


class FakeProjectRepo:
    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def add(self, name: str, description: str | None = None) -> Project:
        project = self.db.add_project(name)
        project.description = description
        return project

    async def get(self, project_id: str) -> Project | None:
        return self.db.projects.get(project_id)

    async def list_all(self) -> list[Project]:
        return list(reversed(self.db.projects.values()))


class FakeDocumentRepo:
    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def add(
        self,
        project_id: str,
        filename: str,
        file_type: DocumentFileType,
        storage_path: str,
        content_hash: str | None = None,
    ) -> Document:
        doc = self.db.add_document(project_id, storage_path, file_type, filename)
        doc.content_hash = content_hash
        self.db.committed_state.pop(doc.id)  # not committed yet
        return doc

    async def get(self, document_id: str) -> Document | None:
        return self.db.documents.get(document_id)

    async def list_for_project(self, project_id: str) -> list[Document]:
        return [d for d in self.db.documents.values() if d.project_id == project_id]

    async def find_by_filename(self, project_id: str, filename: str) -> Document | None:
        matches = [
            d
            for d in self.db.documents.values()
            if d.project_id == project_id and d.filename == filename
        ]
        return matches[-1] if matches else None

    async def find_by_content_hash(self, project_id: str, content_hash: str) -> Document | None:
        for d in self.db.documents.values():
            if (
                d.project_id == project_id
                and d.content_hash == content_hash
                and d.status is not DocumentStatus.FAILED
            ):
                return d
        return None

    async def set_status(
        self, document: Document, status: DocumentStatus, error_message: str | None = None
    ) -> None:
        document.status = status
        document.error_message = error_message
        document.updated_at = datetime.now(UTC)

    async def delete(self, document: Document) -> None:
        self.db.documents.pop(document.id, None)


class FakeEndpointRepo:
    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def delete_for_document(self, document_id: str) -> None:
        self.db.endpoints[document_id] = []

    async def add_parsed_specification(
        self, document_id: str, specification: ParsedSpecification
    ) -> list[Any]:
        ids = [str(uuid.uuid4()) for _ in specification.endpoints]
        self.db.endpoints[document_id] = ids
        return [SimpleNamespace(id=endpoint_id) for endpoint_id in ids]


class FakeChunkRepo:
    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def replace_for_document(
        self,
        document_id: str,
        chunks: Sequence[Chunk],
        embeddings: Sequence[list[float]],
        endpoint_ids: dict[int, str] | None = None,
    ) -> int:
        if self.db.fail_chunk_write is not None:
            raise self.db.fail_chunk_write
        self.db.chunks[document_id] = [
            {
                "index": index,
                "chunk": chunk,
                "embedding": embedding,
                "endpoint_id": (endpoint_ids or {}).get(index),
            }
            for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
        ]
        return len(chunks)


class FakeSession:
    """The ``AsyncSession`` surface the services use."""

    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def commit(self) -> None:
        await self.db.commit()

    async def rollback(self) -> None:
        await self.db.rollback()


def embedding_error() -> EmbeddingError:
    return EmbeddingError("embedding provider returned HTTP 500", "EMBEDDING_PROVIDER_ERROR")

"""Source chunk lookup for the citation drawer (read-only).

A citation names a chunk by ``chunk_id`` only; this returns the exact stored text so the UI can
show what the answer was grounded on. Like the other routes it has no authentication layer yet;
it is scoped to the project in the URL.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ChunkNotFoundError
from app.repositories.chunk import ChunkRepository
from app.schemas.chat import ChunkSource

router = APIRouter(prefix="/projects", tags=["chunks"])


def _text(metadata: dict[str, Any], key: str) -> str | None:
    value = metadata.get(key)
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


@router.get("/{project_id}/chunks/{chunk_id}")
async def get_project_chunk(
    project_id: str,
    chunk_id: str,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> ChunkSource:
    """The stored text and citation metadata of one chunk of the project."""
    if not (_is_uuid(project_id) and _is_uuid(chunk_id)):  # cannot exist; skip the query
        raise ChunkNotFoundError()
    chunk = await ChunkRepository(session).get_in_project(project_id, chunk_id)
    if chunk is None:
        raise ChunkNotFoundError()
    meta = chunk.chunk_metadata or {}
    return ChunkSource(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document_filename=_text(meta, "source_filename") or "",
        http_method=_text(meta, "http_method"),
        route_path=_text(meta, "route_path"),
        content=chunk.content,
    )

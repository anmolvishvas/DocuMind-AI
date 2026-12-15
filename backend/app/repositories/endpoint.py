"""Repository that persists parsed OpenAPI endpoints (TASK-204) and reads the catalog (TASK-502).

The repository works on the session it is given and never commits or rolls back: the caller
owns the transaction (``app.core.database.get_db`` commits on success and rolls back on any
exception). After :class:`PersistenceError` the session's transaction is unusable until that
rollback happens, so let the error propagate.
"""

import logging

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.exceptions import DocumentNotFoundError, PersistenceError
from app.models.document import Document
from app.models.endpoint import Endpoint
from app.schemas.endpoint import Endpoint as ParsedEndpoint
from app.schemas.endpoint import ParsedSpecification

logger = logging.getLogger(__name__)


def _to_row(project_id: str, document_id: str, parsed: ParsedEndpoint) -> Endpoint:
    """Convert one parser result into an :class:`Endpoint` row.

    ``model_dump(mode="json")`` yields only JSON-native values (dates inside schema examples
    become ISO strings, non-string keys become strings), which is what JSONB can store.
    """
    data = parsed.model_dump(mode="json")
    # The parser output is a list; the table keys responses by status code for direct lookup,
    # so the code moves out of each entry and becomes its key.
    responses = {entry.pop("status_code"): entry for entry in data["responses"]}
    # ``security`` is intentionally not set: the parser (TASK-202) does not extract it yet, so the
    # column keeps its default of ``[]``.
    return Endpoint(
        project_id=project_id,
        document_id=document_id,
        http_method=data["method"],
        route_path=data["path"],
        summary=data["summary"],
        description=data["description"],
        operation_id=data["operation_id"],
        tags=data["tags"],
        parameters=data["parameters"],
        request_body=data["request_body"] or {},
        responses=responses,
    )


class EndpointRepository:
    """Reads and writes the ``endpoints`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_parsed_specification(
        self, document_id: str, specification: ParsedSpecification
    ) -> list[Endpoint]:
        """Persist every endpoint of ``specification`` under ``document_id``.

        The endpoints inherit the document's ``project_id`` (so the two can never disagree), and the
        specification's recursive schemas are stored on the document. All rows are written in the
        caller's transaction; nothing is committed here.

        Raises:
            DocumentNotFoundError: no document has this id.
            PersistenceError: the database rejected the write.
        """
        document = await self._session.get(Document, document_id)
        if document is None:
            raise DocumentNotFoundError(
                "Document not found; endpoints must belong to an existing document.",
                code="DOCUMENT_NOT_FOUND",
            )

        rows = [_to_row(document.project_id, document.id, ep) for ep in specification.endpoints]
        document.recursive_schemas = specification.model_dump(
            mode="json", include={"recursive_schemas"}
        )["recursive_schemas"]
        self._session.add_all(rows)
        try:
            await self._session.flush()
        except SQLAlchemyError as exc:
            logger.exception(
                "failed to persist endpoints",
                extra={"document_id": document_id, "endpoint_count": len(rows)},
            )
            raise PersistenceError("Failed to persist endpoints.") from exc
        logger.info(
            "persisted endpoints",
            extra={"document_id": document_id, "endpoint_count": len(rows)},
        )
        return rows

    async def delete_for_document(self, document_id: str) -> None:
        """Remove every endpoint of a document (so re-ingestion never duplicates them).

        Chunks that point at a deleted endpoint go with it (ON DELETE CASCADE). The caller's
        transaction is not committed.

        Raises:
            PersistenceError: the database rejected the write.
        """
        try:
            await self._session.execute(delete(Endpoint).where(Endpoint.document_id == document_id))
        except SQLAlchemyError as exc:
            logger.exception("failed to delete endpoints", extra={"document_id": document_id})
            raise PersistenceError("Failed to replace endpoints.") from exc

    async def list_for_project(
        self,
        project_id: str,
        *,
        method: str | None = None,
        path_contains: str | None = None,
        tag: str | None = None,
        limit: int,
        offset: int = 0,
    ) -> tuple[list[tuple[Endpoint, str]], int]:
        """Return one page of a project's endpoints with their document's filename, and the total.

        Every filter, including the tenant filter on ``project_id``, is applied in SQL. Only the
        summary columns are loaded: the JSONB contract columns (parameters, request body,
        responses, security) stay unloaded and must not be accessed on the returned rows.
        ``path_contains`` is a case-insensitive substring match, with ``%`` and ``_`` taken
        literally. Rows are ordered by route path, then HTTP method, then id (stable paging).

        Raises:
            PersistenceError: the database rejected the query.
        """
        conditions = [Endpoint.project_id == project_id]
        if method is not None:
            conditions.append(Endpoint.http_method == method)
        if path_contains is not None:
            conditions.append(Endpoint.route_path.icontains(path_contains, autoescape=True))
        if tag is not None:
            conditions.append(Endpoint.tags.contains([tag]))

        page = (
            select(Endpoint, Document.filename)
            .join(Document, Document.id == Endpoint.document_id)
            .where(*conditions)
            .options(
                load_only(
                    Endpoint.id,
                    Endpoint.project_id,
                    Endpoint.document_id,
                    Endpoint.http_method,
                    Endpoint.route_path,
                    Endpoint.summary,
                    Endpoint.description,
                    Endpoint.operation_id,
                    Endpoint.tags,
                    raiseload=True,
                )
            )
            .order_by(Endpoint.route_path, Endpoint.http_method, Endpoint.id)
            .limit(limit)
            .offset(offset)
        )
        total = select(func.count()).select_from(Endpoint).where(*conditions)
        try:
            result = await self._session.execute(page)
            rows = [(endpoint, filename) for endpoint, filename in result]
            count = await self._session.scalar(total)
        except SQLAlchemyError as exc:
            logger.exception("endpoint listing failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to list endpoints.") from exc
        return rows, count or 0

    async def get_for_project(
        self, project_id: str, endpoint_id: str
    ) -> tuple[Endpoint, Document] | None:
        """Return the endpoint and its document, or ``None`` if it is not in this project.

        The tenant filter is part of the query, so an endpoint of another project is
        indistinguishable from a missing one.

        Raises:
            PersistenceError: the database rejected the query.
        """
        statement = (
            select(Endpoint, Document)
            .join(Document, Document.id == Endpoint.document_id)
            .where(Endpoint.id == endpoint_id, Endpoint.project_id == project_id)
        )
        try:
            row = (await self._session.execute(statement)).one_or_none()
        except SQLAlchemyError as exc:
            logger.exception(
                "endpoint lookup failed",
                extra={"project_id": project_id, "endpoint_id": endpoint_id},
            )
            raise PersistenceError("Failed to load the endpoint.") from exc
        if row is None:
            return None
        endpoint, document = row
        return endpoint, document

    async def list_by_document(self, document_id: str) -> list[Endpoint]:
        """Return the endpoints of one document ordered by route path, then HTTP method."""
        result = await self._session.scalars(
            select(Endpoint)
            .where(Endpoint.document_id == document_id)
            .order_by(Endpoint.route_path, Endpoint.http_method)
        )
        return list(result)

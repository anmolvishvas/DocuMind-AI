"""Access to the ``projects`` table.

Like the other repositories it works on the session it is given and never commits: the caller
owns the transaction.
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PersistenceError
from app.models.project import Project

logger = logging.getLogger(__name__)


class ProjectRepository:
    """Reads and writes the ``projects`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def exists(self, project_id: str) -> bool:
        """Whether a project with this id exists.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            found = await self._session.scalar(select(Project.id).where(Project.id == project_id))
        except SQLAlchemyError as exc:
            logger.exception("project lookup failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to look up the project.") from exc
        return found is not None

    async def add(self, name: str, description: str | None = None) -> Project:
        """Insert a project and flush, so its id and timestamps are populated.

        Raises:
            PersistenceError: the database rejected the write.
        """
        project = Project(name=name, description=description)
        self._session.add(project)
        try:
            await self._session.flush()
        except SQLAlchemyError as exc:
            logger.exception("failed to create project")
            raise PersistenceError("Failed to create the project.") from exc
        return project

    async def get(self, project_id: str) -> Project | None:
        """Return the project, or ``None`` if it does not exist.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            return await self._session.get(Project, project_id)
        except SQLAlchemyError as exc:
            logger.exception("project lookup failed", extra={"project_id": project_id})
            raise PersistenceError("Failed to load the project.") from exc

    async def list_all(self) -> list[Project]:
        """Return every project, newest first, in a single query.

        There is no authentication yet, so "the current application context" is all projects.

        Raises:
            PersistenceError: the database rejected the query.
        """
        try:
            result = await self._session.scalars(
                select(Project).order_by(Project.created_at.desc(), Project.id)
            )
            return list(result)
        except SQLAlchemyError as exc:
            logger.exception("project listing failed")
            raise PersistenceError("Failed to list projects.") from exc

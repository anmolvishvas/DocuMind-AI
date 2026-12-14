"""Read access to the ``projects`` table.

Like the other repositories it works on the session it is given and never commits.
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PersistenceError
from app.models.project import Project

logger = logging.getLogger(__name__)


class ProjectRepository:
    """Reads the ``projects`` table."""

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

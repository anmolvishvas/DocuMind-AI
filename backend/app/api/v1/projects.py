"""Project routes.

NOTE: the application has no authentication layer yet (``app/core/security.py`` is empty), so
every caller sees every project. Add ownership filtering here when authentication lands.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ProjectNotFoundError
from app.repositories.document import DocumentRepository
from app.repositories.project import ProjectRepository
from app.schemas.document import DocumentResponse
from app.schemas.project import ProjectCreate, ProjectResponse

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post("", status_code=201)
async def create_project(
    body: ProjectCreate,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> ProjectResponse:
    """Create a project. A blank name is rejected with 422."""
    project = await ProjectRepository(session).add(body.name, body.description)
    return ProjectResponse.model_validate(project)


@router.get("")
async def list_projects(
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[ProjectResponse]:
    """List all projects, newest first (an empty list when there are none)."""
    projects = await ProjectRepository(session).list_all()
    return [ProjectResponse.model_validate(project) for project in projects]


@router.get("/{project_id}")
async def get_project(
    project_id: str,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> ProjectResponse:
    """Return one project, or 404."""
    project = await ProjectRepository(session).get(project_id)
    if project is None:
        raise ProjectNotFoundError()
    return ProjectResponse.model_validate(project)


@router.get("/{project_id}/documents")
async def list_project_documents(
    project_id: str,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[DocumentResponse]:
    """List a project's documents with their ingestion status, newest first."""
    if await ProjectRepository(session).get(project_id) is None:
        raise ProjectNotFoundError()
    documents = await DocumentRepository(session).list_for_project(project_id)
    return [DocumentResponse.model_validate(document) for document in documents]

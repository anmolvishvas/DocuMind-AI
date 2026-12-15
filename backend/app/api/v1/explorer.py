"""Endpoint catalog routes for the API explorer (read-only).

Thin HTTP wrappers over the MCP catalog tools (``list_api_endpoints`` and
``get_endpoint_details``), so the web UI and MCP clients see one contract. Like the project
routes, these have no authentication layer yet.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import EndpointNotFoundError, ProjectNotFoundError
from app.mcp.tools import get_endpoint_details, list_api_endpoints
from app.schemas.endpoint import HttpMethod
from app.schemas.mcp import (
    MAX_ENDPOINT_PAGE_SIZE,
    EndpointDetails,
    GetEndpointDetailsInput,
    ListApiEndpointsInput,
    ListApiEndpointsResult,
)

router = APIRouter(prefix="/projects", tags=["explorer"])


@router.get("/{project_id}/endpoints")
async def list_project_endpoints(
    project_id: str,
    method: HttpMethod | None = None,
    path: Annotated[str | None, Query(max_length=512)] = None,
    tag: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_ENDPOINT_PAGE_SIZE)] = MAX_ENDPOINT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0)] = 0,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> ListApiEndpointsResult:
    """One page of the project's endpoint catalog, ordered by path then method."""
    try:
        params = ListApiEndpointsInput(
            project_id=project_id, method=method, path=path, tag=tag, limit=limit, offset=offset
        )
    except ValidationError:  # a project id that is not a UUID cannot exist
        raise ProjectNotFoundError() from None
    return await list_api_endpoints(session, params)


@router.get("/{project_id}/endpoints/{endpoint_id}")
async def get_project_endpoint(
    project_id: str,
    endpoint_id: str,
    session: AsyncSession = Depends(get_db),  # noqa: B008
) -> EndpointDetails:
    """The full documented contract of one endpoint (parameters, request body, responses)."""
    try:
        params = GetEndpointDetailsInput(project_id=project_id, endpoint_id=endpoint_id)
    except ValidationError:
        raise EndpointNotFoundError(
            "Endpoint not found in this project.", code="ENDPOINT_NOT_FOUND"
        ) from None
    return await get_endpoint_details(session, params)

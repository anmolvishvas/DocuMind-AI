"""Grounded chat over a project's documentation, streamed as Server-Sent Events (TASK-402).

NOTE: the application has no authentication layer yet (``app/core/security.py`` is empty), so
this route cannot check that the caller may access the project. It only checks that the
project exists. Add the auth dependency here when it lands.
"""

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.llm import LLMService, get_llm_service, get_openai_client
from app.rag.embeddings import OpenAIEmbeddingService
from app.rag.retriever import VectorRetriever
from app.rag.service import RagService
from app.rag.tokens import get_prompt_counter
from app.schemas.chat import ChatRequest

router = APIRouter(prefix="/chat", tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",  # stop nginx from buffering tokens
}


def get_rag_service(
    session: AsyncSession = Depends(get_db),  # noqa: B008
    llm: LLMService = Depends(get_llm_service),  # noqa: B008
) -> RagService:
    """Wire the service per request on the shared OpenAI client (overridable in tests)."""
    settings = get_settings()
    embedder = OpenAIEmbeddingService(
        get_openai_client(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
    )
    return RagService(
        session,
        VectorRetriever(session, embedder, settings=settings),
        llm,
        get_prompt_counter(settings.chat_model),  # loaded once per process
        settings.max_prompt_tokens,
    )


@router.post("")
async def chat(
    request: ChatRequest,
    service: RagService = Depends(get_rag_service),  # noqa: B008
) -> StreamingResponse:
    """Answer ``request.query`` from the project's documents as an SSE stream.

    Events: ``{"token": ...}`` repeatedly, then
    ``{"done": true, "usage": {...} | null, "citations": [...]}`` or ``{"error": ...}``.
    Problems found before streaming starts (blank query, unknown project, embedding or search
    failure) are ordinary JSON error responses.
    """
    prepared = await service.prepare(request.project_id, request.query)
    return StreamingResponse(
        service.stream(prepared), media_type="text/event-stream", headers=SSE_HEADERS
    )

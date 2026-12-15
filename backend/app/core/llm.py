"""Streaming chat completions through OpenAI or Gemini (TASK-402).

Gemini is reached through Google's OpenAI-compatible endpoint, so the same OpenAI SDK client
serves both providers; ``LLM_PROVIDER`` only changes its key, base URL and model names.

One :class:`AsyncOpenAI` client is created per process (connection pooling matters for
time-to-first-token) and shared by chat and embeddings. It is built with ``max_retries=0``
because the embedding service owns its own 429 backoff and a silent SDK retry would hide
latency from the caller. :func:`close_openai_client` must run at application shutdown.

Provider errors are translated to :class:`LLMError` subclasses at once, without echoing the
provider's message (it may contain request fragments). API keys are never logged.
"""

import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import openai
from openai import AsyncOpenAI, Omit
from openai.types.chat import ChatCompletionStreamOptionsParam

from app.core.config import Settings, get_settings
from app.core.exceptions import LLMError, LLMRateLimitError, LLMUnavailableError

logger = logging.getLogger(__name__)

SUPPORTED_MODELS = frozenset({"gpt-4o", "gpt-4o-mini"})
# A 429 with this code means the account is out of credit; waiting will not help.
_QUOTA_CODES = frozenset({"insufficient_quota"})


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Token counts as reported by the provider (never estimated)."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class LLMService(Protocol):
    """Abstraction the RAG pipeline depends on (docs/RULES.md section 4.1)."""

    def stream_chat(self, system: str, user: str) -> AsyncGenerator[str | TokenUsage, None]:
        """Yield answer tokens as they arrive, then one :class:`TokenUsage` if reported."""
        ...


class OpenAILLMService:
    """:class:`LLMService` backed by OpenAI streaming chat completions."""

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str,
        temperature: float = 0.0,
        restrict_models: bool = True,
        request_usage: bool = True,
    ) -> None:
        """Raise :class:`LLMError` if ``model`` is not one of :data:`SUPPORTED_MODELS`.

        ``restrict_models=False`` (Gemini) accepts any model name. ``request_usage=False`` does
        not send ``stream_options``; usage is then simply not reported.
        """
        if restrict_models and model not in SUPPORTED_MODELS:
            msg = f"unsupported chat model; expected one of {sorted(SUPPORTED_MODELS)}"
            raise LLMError(msg, "INVALID_LLM_CONFIG")
        self._client = client
        self._model = model
        self._temperature = temperature
        self._request_usage = request_usage

    async def stream_chat(self, system: str, user: str) -> AsyncGenerator[str | TokenUsage, None]:
        """Stream the completion.

        Usage is requested with ``stream_options.include_usage``; the provider then sends it in
        a final chunk that has no choices. Closing the generator early (client disconnect)
        closes the HTTP stream.

        Raises:
            LLMRateLimitError: rate limited or quota exhausted.
            LLMUnavailableError: connection failure or timeout.
            LLMError: any other provider error.
        """
        options: ChatCompletionStreamOptionsParam | Omit = (
            {"include_usage": True} if self._request_usage else openai.omit
        )
        try:
            stream = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=self._temperature,
                stream=True,
                stream_options=options,
            )
            try:
                async for chunk in stream:
                    if chunk.choices:
                        token = chunk.choices[0].delta.content
                        if token:
                            yield token
                    usage = _read_usage(chunk.usage)
                    if usage is not None:
                        yield usage
            finally:
                await stream.close()
        except openai.APIError as exc:
            raise _translate(exc) from exc


def _read_usage(raw: object) -> TokenUsage | None:
    """Validate the provider usage object; ``None`` when absent or malformed."""
    if raw is None:
        return None
    prompt = getattr(raw, "prompt_tokens", None)
    completion = getattr(raw, "completion_tokens", None)
    total = getattr(raw, "total_tokens", None)
    if (
        isinstance(prompt, int)
        and isinstance(completion, int)
        and isinstance(total, int)
        and not isinstance(prompt, bool)
    ):
        return TokenUsage(prompt, completion, total)
    return None


def _translate(exc: openai.APIError) -> LLMError:
    if isinstance(exc, openai.RateLimitError):
        code = "LLM_QUOTA_EXCEEDED" if exc.code in _QUOTA_CODES else "LLM_RATE_LIMITED"
        logger.error("chat provider rate limited", extra={"error_code": exc.code})
        return LLMRateLimitError("chat provider rate limited the request", code)
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        # A configuration problem, not the caller's: log it, tell the caller little.
        logger.error("chat provider rejected credentials", extra={"status_code": exc.status_code})
        return LLMError("chat provider rejected the credentials", "LLM_AUTH_ERROR")
    if isinstance(exc, openai.APIConnectionError):  # includes APITimeoutError
        logger.error("chat provider unreachable", extra={"error_type": type(exc).__name__})
        return LLMUnavailableError("chat provider unreachable")
    if isinstance(exc, openai.APIStatusError):
        logger.error("chat request failed", extra={"status_code": exc.status_code})
        return LLMError(f"chat provider returned HTTP {exc.status_code}", "LLM_PROVIDER_ERROR")
    logger.error("chat request failed", extra={"error_type": type(exc).__name__})
    return LLMError(f"chat request failed ({type(exc).__name__})", "LLM_PROVIDER_ERROR")


@lru_cache(maxsize=1)
def get_openai_client() -> AsyncOpenAI:
    """The process-wide SDK client, shared by chat and embeddings (closed at shutdown).

    Despite the name it serves the selected provider: with ``LLM_PROVIDER=gemini`` it carries the
    Gemini key and points at Gemini's OpenAI-compatible endpoint.
    """
    settings = get_settings()
    api_key = settings.llm_api_key
    if api_key is None:  # unreachable: Settings validates it; keeps the type honest
        raise LLMError("no API key configured for the selected provider", "INVALID_LLM_CONFIG")
    return AsyncOpenAI(
        api_key=api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        timeout=settings.openai_timeout,
        max_retries=0,
    )


def create_llm_service(settings: Settings | None = None) -> OpenAILLMService:
    """Build the service on the shared client, with the model from settings."""
    settings = settings or get_settings()
    is_gemini = settings.llm_provider == "gemini"
    return OpenAILLMService(
        get_openai_client(),
        model=settings.chat_model,
        restrict_models=not is_gemini,
        # Usage is optional ("if reported"); Gemini's compatibility layer is not asked for it.
        request_usage=not is_gemini,
    )


@lru_cache(maxsize=1)
def get_llm_service() -> OpenAILLMService:
    """FastAPI dependency: one service for the process."""
    return create_llm_service()


async def close_openai_client() -> None:
    """Close the shared client and reset caches. Safe to call repeatedly or before first use."""
    if get_openai_client.cache_info().currsize:
        client = get_openai_client()
        get_openai_client.cache_clear()
        get_llm_service.cache_clear()
        await client.close()

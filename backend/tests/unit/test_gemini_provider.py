"""LLM_PROVIDER=gemini: settings, client wiring, chat and token sizing (no network)."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import openai
import pytest
from pydantic import SecretStr

from app.core import llm
from app.core.config import (
    GEMINI_DEFAULT_CHAT_MODEL,
    GEMINI_DEFAULT_EMBEDDING_MODEL,
    GEMINI_OPENAI_BASE_URL,
    ConfigurationError,
    Settings,
    load_settings,
)
from app.core.exceptions import LLMError
from app.rag.embeddings import create_embedding_service
from app.rag.tokens import encoding_name

DB = "postgresql+asyncpg://u:p@localhost/db"


def settings(**values: Any) -> Settings:
    return Settings(database_url=SecretStr(DB), _env_file=None, **values)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    for name in (
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "LLM_PROVIDER",
        "CHAT_MODEL",
        "EMBEDDING_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    llm.get_openai_client.cache_clear()
    yield


# ------------------------------------------------------------------------------ settings


def test_openai_stays_the_default_and_needs_its_key() -> None:
    s = settings(openai_api_key=SecretStr("sk-x"))
    assert s.llm_provider == "openai"
    assert (s.embedding_model, s.chat_model) == ("text-embedding-3-small", "gpt-4o-mini")
    assert s.llm_base_url is None
    assert s.llm_api_key is not None and s.llm_api_key.get_secret_value() == "sk-x"
    with pytest.raises(ValueError, match=r"(?s)openai_api_key.*required when LLM_PROVIDER=openai"):
        settings()


def test_gemini_uses_its_key_url_and_default_models() -> None:
    s = settings(llm_provider="gemini", gemini_api_key=SecretStr("g-key"))
    assert s.llm_api_key is not None and s.llm_api_key.get_secret_value() == "g-key"
    assert s.llm_base_url == GEMINI_OPENAI_BASE_URL
    assert s.embedding_model == GEMINI_DEFAULT_EMBEDDING_MODEL
    assert s.chat_model == GEMINI_DEFAULT_CHAT_MODEL
    assert s.embedding_dimensions == 1536  # the vector column size is unchanged


def test_gemini_does_not_need_an_openai_key_and_vice_versa() -> None:
    settings(llm_provider="gemini", gemini_api_key=SecretStr("g"))
    with pytest.raises(ValueError, match=r"(?s)gemini_api_key.*required when LLM_PROVIDER=gemini"):
        settings(llm_provider="gemini", openai_api_key=SecretStr("sk-x"))


def test_explicit_model_names_win_over_provider_defaults() -> None:
    s = settings(
        llm_provider="gemini",
        gemini_api_key=SecretStr("g"),
        chat_model="gemini-custom",
        embedding_model="my-embed",
    )
    assert (s.chat_model, s.embedding_model) == ("gemini-custom", "my-embed")


def test_openai_default_model_names_from_a_copied_env_template_do_not_leak_into_gemini() -> None:
    s = settings(
        llm_provider="gemini",
        gemini_api_key=SecretStr("g"),
        embedding_model="text-embedding-3-small",
        chat_model="gpt-4o-mini",
    )
    assert (s.embedding_model, s.chat_model) == (
        GEMINI_DEFAULT_EMBEDDING_MODEL,
        GEMINI_DEFAULT_CHAT_MODEL,
    )


def test_gemini_lowers_the_default_similarity_threshold_but_explicit_values_win() -> None:
    key = SecretStr("g")
    assert settings(llm_provider="gemini", gemini_api_key=key).similarity_threshold == 0.50
    # 0.70 is the template/OpenAI default, so it counts as "not set" for Gemini
    assert (
        settings(llm_provider="gemini", gemini_api_key=key, similarity_threshold=0.70)
    ).similarity_threshold == 0.50
    assert (
        settings(llm_provider="gemini", gemini_api_key=key, similarity_threshold=0.6)
    ).similarity_threshold == 0.6
    assert settings(openai_api_key=SecretStr("sk")).similarity_threshold == 0.70


def test_provider_and_models_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DB)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    monkeypatch.setenv("SIMILARITY_THRESHOLD", "0.70")  # as copied from the template
    monkeypatch.chdir("/")  # no .env picked up
    s = load_settings()
    assert s.similarity_threshold == 0.50
    assert s.chat_model == GEMINI_DEFAULT_CHAT_MODEL
    monkeypatch.setenv("CHAT_MODEL", "gemini-2.5-pro")
    assert load_settings().chat_model == "gemini-2.5-pro"


def test_missing_key_error_names_the_variable_without_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DB)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.chdir("/")
    with pytest.raises(ConfigurationError, match="GEMINI_API_KEY"):
        load_settings()


# ------------------------------------------------------------------------------ clients


def test_shared_client_points_at_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    s = settings(llm_provider="gemini", gemini_api_key=SecretStr("g-key"))
    monkeypatch.setattr(llm, "get_settings", lambda: s)

    client = llm.get_openai_client()

    assert str(client.base_url).startswith(GEMINI_OPENAI_BASE_URL.rstrip("/"))
    assert client.api_key == "g-key"
    assert client.max_retries == 0


def test_embedding_service_factory_uses_the_gemini_endpoint() -> None:
    s = settings(llm_provider="gemini", gemini_api_key=SecretStr("g-key"))
    service = create_embedding_service(s)
    assert service._client.base_url.host == "generativelanguage.googleapis.com"
    assert service._model == "gemini-embedding-001"
    assert service._dimensions == 1536


# ------------------------------------------------------------------------------ chat


class _Stream:
    def __init__(self) -> None:
        self.closed = False

    def __aiter__(self) -> AsyncIterator[Any]:
        return self._chunks()

    async def _chunks(self) -> AsyncIterator[Any]:
        delta = SimpleNamespace(content="Hello")
        yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)

    async def close(self) -> None:
        self.closed = True


class _Client:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> _Stream:
        self.kwargs = kwargs
        return _Stream()


async def _collect(service: llm.OpenAILLMService) -> list[Any]:
    return [item async for item in service.stream_chat("sys", "hi")]


async def test_gemini_chat_accepts_any_model_and_omits_stream_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Client()
    s = settings(llm_provider="gemini", gemini_api_key=SecretStr("g"))
    monkeypatch.setattr(llm, "get_openai_client", lambda: client)

    service = llm.create_llm_service(s)
    assert await _collect(service) == ["Hello"]

    assert client.kwargs["model"] == GEMINI_DEFAULT_CHAT_MODEL
    assert client.kwargs["stream"] is True
    assert client.kwargs["stream_options"] is openai.omit  # not sent to Gemini


async def test_openai_chat_still_requests_usage_and_restricts_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Client()
    s = settings(openai_api_key=SecretStr("sk-x"))
    monkeypatch.setattr(llm, "get_openai_client", lambda: client)

    await _collect(llm.create_llm_service(s))

    assert client.kwargs["stream_options"] == {"include_usage": True}
    with pytest.raises(LLMError):
        llm.OpenAILLMService(client, model="gemini-flash-latest")  # type: ignore[arg-type]


# ------------------------------------------------------------------------------ tokens


def test_gemini_prompts_are_sized_with_a_documented_approximation() -> None:
    assert encoding_name("gemini-flash-latest") == "o200k_base"
    assert encoding_name("gemini-2.5-pro") == "o200k_base"
    assert encoding_name("gpt-4o-mini") == "o200k_base"
    with pytest.raises(Exception, match="no tokenizer"):
        encoding_name("something-else")

"""Integration tests for the chat pipeline and SSE endpoint (TASK-402).

Everything runs offline: OpenAI is replaced by fakes (no network, no cost) and the database
session is a recording fake, so these tests run without ``TEST_DATABASE_URL``. The retriever's
real SQL is exercised by ``test_retriever`` (needs PostgreSQL); here the real
:class:`VectorRetriever` is used only to prove that the project filter reaches its statement.
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Sequence
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from sqlalchemy.dialects import postgresql

from app.api.v1.chat import get_rag_service
from app.core.config import Settings
from app.core.exceptions import LLMError, LLMRateLimitError, RetrievalError
from app.core.llm import OpenAILLMService, TokenUsage
from app.core.logging import JsonFormatter
from app.main import create_app
from app.rag.prompts import REFUSAL_MESSAGE, SYSTEM_PROMPT, build_grounded_prompt
from app.rag.retriever import RetrievedChunk, VectorRetriever
from app.rag.service import BUSY_ERROR, GENERIC_ERROR, RagService, sse_frame
from app.rag.tokens import TiktokenPromptCounter

pytestmark = pytest.mark.asyncio

PROJECT = "11111111-1111-1111-1111-111111111111"
OTHER_PROJECT = "22222222-2222-2222-2222-222222222222"
USAGE = TokenUsage(100, 50, 150)
SECRET = "sk-super-secret-key"  # noqa: S105


def make_chunk(content: str = "GET /orders lists orders.", project_id: str = PROJECT) -> Any:
    return RetrievedChunk(
        chunk_id="c1",
        project_id=project_id,
        document_id="d1",
        endpoint_id=None,
        chunk_index=0,
        chunk_type="endpoint",
        content=content,
        metadata={"source_filename": "api.yaml", "http_method": "GET", "route_path": "/orders"},
        similarity=0.9,
    )


# ------------------------------------------------------------------------------ fakes


class WhitespaceEncoding:
    """Test-only encoding: one token per whitespace-separated piece (no vocabulary download)."""

    def encode(self, text: str, *, disallowed_special: tuple[()] = ()) -> list[int]:
        return list(range(len(text.split())))


def fake_counter() -> TiktokenPromptCounter:
    return TiktokenPromptCounter("gpt-4o-mini", encoding=WhitespaceEncoding())


BIG_BUDGET = 100_000


class FakeSession:
    """Knows a set of project ids; records ``close`` and any executed statement."""

    def __init__(self, projects: Sequence[str] = (PROJECT,)) -> None:
        self.projects = set(projects)
        self.closed = False
        self.statements: list[Any] = []

    async def get(self, model: Any, key: str) -> Any:
        return object() if key in self.projects else None

    async def close(self) -> None:
        self.closed = True

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        return SimpleNamespace(all=lambda: [])


class FakeRetriever:
    def __init__(self, chunks: list[RetrievedChunk] | None = None) -> None:
        self.chunks = [make_chunk()] if chunks is None else chunks
        self.calls: list[tuple[str, str]] = []

    async def retrieve(
        self, project_id: str, query: str, *, top_k: int | None = None
    ) -> list[RetrievedChunk]:
        self.calls.append((project_id, query))
        return self.chunks


class FakeLLM:
    def __init__(
        self,
        items: Sequence[str | TokenUsage] = ("The", " answer", ".", USAGE),
        error: Exception | None = None,
    ) -> None:
        self.items = list(items)
        self.error = error
        self.calls: list[tuple[str, str]] = []
        self.closed = False
        self.gate: asyncio.Event | None = None

    async def stream_chat(self, system: str, user: str) -> AsyncGenerator[str | TokenUsage, None]:
        self.calls.append((system, user))
        try:
            for item in self.items:
                yield item
                if self.gate is not None:
                    await self.gate.wait()
            if self.error:
                raise self.error
        finally:
            self.closed = True


def make_service(
    llm: FakeLLM | None = None,
    retriever: FakeRetriever | None = None,
    session: FakeSession | None = None,
    budget: int = BIG_BUDGET,
) -> tuple[RagService, FakeLLM, FakeRetriever, FakeSession]:
    llm, retriever, session = (
        llm or FakeLLM(),
        retriever or FakeRetriever(),
        session or FakeSession(),
    )
    service = RagService(session, retriever, llm, fake_counter(), budget)  # type: ignore[arg-type]
    return service, llm, retriever, session


async def collect(service: RagService, query: str = "How do I list orders?") -> list[str]:
    prepared = await service.prepare(PROJECT, query)
    return [frame async for frame in service.stream(prepared)]


def parse(frames: list[str]) -> list[dict[str, Any]]:
    return [json.loads(frame.removeprefix("data: ").strip()) for frame in frames]


# ------------------------------------------------------------------- pipeline + SSE


async def test_successful_question_streams_tokens_in_order_then_done() -> None:
    service, llm, retriever, _ = make_service()
    frames = await collect(service)
    events = parse(frames)
    assert [e.get("token") for e in events[:-1]] == ["The", " answer", "."]
    assert events[-1] == {
        "done": True,
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        "citations": [],
    }
    assert len(llm.calls) == 1
    assert retriever.calls == [(PROJECT, "How do I list orders?")]


async def test_sse_frames_are_single_data_lines_ending_in_blank_line() -> None:
    frames = await collect(make_service(llm=FakeLLM(['say "hi"\nnew line', USAGE]))[0])
    for frame in frames:
        assert frame.startswith("data: ")
        assert frame.endswith("\n\n")
        assert "\n" not in frame[:-2]  # embedded newlines are JSON-escaped, not raw
        json.loads(frame[len("data: ") :])
    assert parse(frames)[0] == {"token": 'say "hi"\nnew line'}
    assert sse_frame({"error": "x"}) == 'data: {"error": "x"}\n\n'


async def test_prompt_is_built_by_task_401_from_retrieved_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy: list[tuple[str, list[RetrievedChunk]]] = []
    real = build_grounded_prompt

    def recording(query: str, chunks: Sequence[RetrievedChunk]) -> Any:
        spy.append((query, list(chunks)))
        return real(query, chunks)

    monkeypatch.setattr("app.rag.tokens.build_grounded_prompt", recording)
    chunk = make_chunk("POST /refunds creates a refund.")
    service, llm, _, _ = make_service(retriever=FakeRetriever([chunk]))
    await collect(service, "How do I refund?")
    assert spy == [("How do I refund?", [chunk])]
    system, user = llm.calls[0]
    assert system == SYSTEM_PROMPT
    assert "POST /refunds creates a refund." in user
    assert "<user_question>\nHow do I refund?\n</user_question>" in user


async def test_real_retriever_embeds_the_question_and_filters_by_project() -> None:
    embedded: list[list[str]] = []

    class Embedder:
        async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
            embedded.append(list(texts))
            return [[1.0] + [0.0] * 1535 for _ in texts]

        async def embed_chunks(self, chunks: Sequence[Any]) -> list[list[float]]:
            raise NotImplementedError

    session = FakeSession(projects=(PROJECT, OTHER_PROJECT))
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",  # type: ignore[arg-type]
        openai_api_key=SECRET,  # type: ignore[arg-type]
    )
    retriever = VectorRetriever(session, Embedder(), settings=settings)  # type: ignore[arg-type]
    service = RagService(session, retriever, FakeLLM(), fake_counter(), BIG_BUDGET)  # type: ignore[arg-type]
    await service.prepare(OTHER_PROJECT, "where is auth?")
    assert embedded == [["where is auth?"]]
    params = session.statements[0].compile(dialect=postgresql.dialect()).params  # type: ignore[no-untyped-call]
    assert OTHER_PROJECT in params.values()
    assert PROJECT not in params.values()


async def test_empty_query_is_rejected_before_any_work() -> None:
    service, llm, retriever, _ = make_service()
    for blank in ("", "   \n"):
        with pytest.raises(RetrievalError):
            await service.prepare(PROJECT, blank)
    assert retriever.calls == [] and llm.calls == []


async def test_unknown_project_is_not_found_and_not_searched() -> None:
    service, _, retriever, _ = make_service(session=FakeSession(projects=()))
    with pytest.raises(Exception, match="Project not found") as excinfo:
        await service.prepare(PROJECT, "q")
    assert excinfo.value.status_code == 404  # type: ignore[attr-defined]
    assert retriever.calls == []


async def test_no_context_streams_refusal_without_calling_the_model() -> None:
    service, llm, _, _ = make_service(retriever=FakeRetriever([]))
    events = parse(await collect(service))
    assert events[0] == {"token": REFUSAL_MESSAGE}
    assert events[-1] == {
        "done": True,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "citations": [],
    }
    assert llm.calls == []


async def test_connection_is_released_before_streaming() -> None:
    service, _, _, session = make_service()
    await service.prepare(PROJECT, "q")
    assert session.closed


# ------------------------------------------------------------------------ usage


async def test_missing_usage_is_reported_as_null_not_estimated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    events = parse(await collect(make_service(llm=FakeLLM(["a", "b"]))[0]))
    assert events[-1] == {"done": True, "usage": None, "citations": []}
    record = next(r for r in caplog.records if r.message == "chat stream finished")
    assert record.usage_reported is False  # type: ignore[attr-defined]
    assert not hasattr(record, "prompt_tokens")


async def test_usage_and_timings_are_logged_without_user_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    await collect(make_service()[0], "my very private question")
    record = next(r for r in caplog.records if r.message == "chat stream finished")
    assert (record.prompt_tokens, record.completion_tokens, record.total_tokens) == (  # type: ignore[attr-defined]
        100,
        50,
        150,
    )
    assert record.status == "completed"  # type: ignore[attr-defined]
    assert record.ttft_ms is not None  # type: ignore[attr-defined]
    assert "my very private question" not in " ".join(str(r.__dict__) for r in caplog.records)


async def test_json_log_formatter_keeps_usage_counts_but_still_redacts_secrets() -> None:
    record = logging.LogRecord("x", logging.INFO, "", 0, "m", None, None)
    record.prompt_tokens = 7
    record.access_token = SECRET
    payload = json.loads(JsonFormatter().format(record))
    assert payload["prompt_tokens"] == 7
    assert payload["access_token"] == "[REDACTED]"  # noqa: S105


# ------------------------------------------------------------------------ errors


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (LLMError(f"boom {SECRET}", "LLM_AUTH_ERROR"), GENERIC_ERROR),
        (LLMRateLimitError(f"slow down {SECRET}"), BUSY_ERROR),
        (RuntimeError(f"password=hunter2 {SECRET}"), GENERIC_ERROR),
    ],
)
async def test_llm_failures_become_a_safe_error_event(error: Exception, message: str) -> None:
    llm = FakeLLM(["partial"], error=error)
    frames = await collect(make_service(llm=llm)[0])
    events = parse(frames)
    assert events[0] == {"token": "partial"}
    assert events[-1] == {"error": message}
    assert "done" not in events[-1]
    assert SECRET not in "".join(frames) and "hunter2" not in "".join(frames)
    assert llm.closed


async def test_client_disconnect_closes_the_provider_stream(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    service, llm, _, _ = make_service()
    stream = service.stream(await service.prepare(PROJECT, "q"))
    assert (await anext(stream)).startswith("data: ")
    await stream.aclose()  # what Starlette does when the client goes away
    assert llm.closed
    record = next(r for r in caplog.records if r.message == "chat stream finished")
    assert record.status == "cancelled"  # type: ignore[attr-defined]


async def test_task_cancellation_closes_the_provider_stream() -> None:
    llm = FakeLLM()
    llm.gate = asyncio.Event()  # the model "stalls" after the first token
    service, _, _, _ = make_service(llm=llm)
    prepared = await service.prepare(PROJECT, "q")
    got: list[str] = []

    async def consume() -> None:
        async for frame in service.stream(prepared):
            got.append(frame)

    task = asyncio.create_task(consume())
    for _ in range(50):
        if got:
            break
        await asyncio.sleep(0)
    assert got
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert llm.closed


# ------------------------------------------------------------- OpenAI client layer


def _chunk(token: str | None = None, usage: Any = None, choices: bool = True) -> Any:
    delta = SimpleNamespace(content=token)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)] if choices else [], usage=usage)


class FakeOpenAIStream:
    def __init__(self, chunks: list[Any], error: Exception | None = None) -> None:
        self._chunks, self._error, self.closed = chunks, error, False

    def __aiter__(self) -> "FakeOpenAIStream":
        self._iter = iter(self._chunks)
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._iter)
        except StopIteration:
            if self._error:
                raise self._error from None
            raise StopAsyncIteration from None

    async def close(self) -> None:
        self.closed = True


class FakeOpenAIClient:
    def __init__(self, stream: FakeOpenAIStream | None = None, error: Exception | None = None):
        self.kwargs: dict[str, Any] = {}
        self._stream, self._error = stream, error
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if self._error:
            raise self._error
        return self._stream


def _http_error(cls: Any, status: int, body: Any = None) -> Any:
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return cls(f"leaked {SECRET}", response=httpx.Response(status, request=request), body=body)


async def _drain(client: FakeOpenAIClient, model: str = "gpt-4o-mini") -> list[Any]:
    service = OpenAILLMService(client, model=model)  # type: ignore[arg-type]
    return [item async for item in service.stream_chat("sys", "usr")]


async def test_openai_stream_requests_usage_and_captures_it() -> None:
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=3, total_tokens=14)
    stream = FakeOpenAIStream(
        [_chunk("Hel"), _chunk(None), _chunk("lo"), _chunk(usage=usage, choices=False)]
    )
    client = FakeOpenAIClient(stream)
    items = await _drain(client, "gpt-4o")
    assert items == ["Hel", "lo", TokenUsage(11, 3, 14)]
    assert client.kwargs["stream"] is True
    assert client.kwargs["stream_options"] == {"include_usage": True}
    assert client.kwargs["model"] == "gpt-4o"
    assert [m["role"] for m in client.kwargs["messages"]] == ["system", "user"]
    assert stream.closed


async def test_openai_stream_without_usage_yields_only_tokens() -> None:
    items = await _drain(FakeOpenAIClient(FakeOpenAIStream([_chunk("a"), _chunk("b")])))
    assert items == ["a", "b"]


async def test_unsupported_model_is_rejected() -> None:
    with pytest.raises(LLMError) as excinfo:
        OpenAILLMService(FakeOpenAIClient(), model="gpt-3.5-turbo")  # type: ignore[arg-type]
    assert excinfo.value.code == "INVALID_LLM_CONFIG"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (
            _http_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded"}),
            "LLM_RATE_LIMITED",
        ),
        (
            _http_error(openai.RateLimitError, 429, {"code": "insufficient_quota"}),
            "LLM_QUOTA_EXCEEDED",
        ),
        (_http_error(openai.AuthenticationError, 401), "LLM_AUTH_ERROR"),
        (_http_error(openai.InternalServerError, 500), "LLM_PROVIDER_ERROR"),
        (
            openai.APIConnectionError(request=httpx.Request("POST", "https://x")),
            "LLM_UNAVAILABLE",
        ),
        (
            openai.APITimeoutError(request=httpx.Request("POST", "https://x")),
            "LLM_UNAVAILABLE",
        ),
    ],
)
async def test_openai_errors_are_translated_without_leaking_provider_text(
    error: Exception, code: str
) -> None:
    for client in (
        FakeOpenAIClient(error=error),  # fails on connect
        FakeOpenAIClient(FakeOpenAIStream([_chunk("x")], error=error)),  # fails mid-stream
    ):
        with pytest.raises(LLMError) as excinfo:
            await _drain(client)
        assert excinfo.value.code == code
        assert SECRET not in excinfo.value.message


async def test_early_exit_closes_the_openai_stream() -> None:
    stream = FakeOpenAIStream([_chunk("a"), _chunk("b")])
    service = OpenAILLMService(FakeOpenAIClient(stream), model="gpt-4o-mini")  # type: ignore[arg-type]
    generator = service.stream_chat("s", "u")
    assert await anext(generator) == "a"
    await generator.aclose()
    assert stream.closed


# --------------------------------------------------------------------- HTTP route


def _app(service: RagService) -> Any:
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",  # type: ignore[arg-type]
        openai_api_key=SECRET,  # type: ignore[arg-type]
    )
    application = create_app(settings)
    application.dependency_overrides[get_rag_service] = lambda: service
    return application


async def _post(service: RagService, body: dict[str, Any]) -> httpx.Response:
    transport = httpx.ASGITransport(app=_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/api/v1/chat", json=body)


async def test_route_is_registered_once() -> None:
    paths = _app(make_service()[0]).openapi()["paths"]
    assert list(paths["/api/v1/chat"]) == ["post"]
    assert sum(path.endswith("/chat") for path in paths) == 1


async def test_route_streams_sse_with_event_stream_media_type() -> None:
    response = await _post(make_service()[0], {"query": "How?", "project_id": PROJECT})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = parse([f"{p}\n\n" for p in response.text.strip().split("\n\n")])
    assert [e.get("token") for e in events[:-1]] == ["The", " answer", "."]
    assert events[-1]["done"] is True and events[-1]["usage"]["total_tokens"] == 150


@pytest.mark.parametrize(
    "body",
    [
        {"query": "", "project_id": PROJECT},
        {"query": "   ", "project_id": PROJECT},
        {"query": "q", "project_id": ""},
        {"query": "q"},
        {"project_id": PROJECT},
        {"query": "x" * 4001, "project_id": PROJECT},
    ],
)
async def test_route_rejects_invalid_requests_with_422(body: dict[str, Any]) -> None:
    service, llm, retriever, _ = make_service()
    response = await _post(service, body)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert llm.calls == [] and retriever.calls == []


async def test_route_unknown_project_is_a_json_404() -> None:
    service, llm, _, _ = make_service(session=FakeSession(projects=()))
    response = await _post(service, {"query": "q", "project_id": OTHER_PROJECT})
    assert response.status_code == 404
    assert response.json()["code"] == "PROJECT_NOT_FOUND"
    assert llm.calls == []


async def test_route_searches_only_the_requested_project() -> None:
    service, _, retriever, _ = make_service(session=FakeSession((PROJECT, OTHER_PROJECT)))
    await _post(service, {"query": "q", "project_id": OTHER_PROJECT})
    assert retriever.calls == [(OTHER_PROJECT, "q")]


async def test_route_mid_stream_failure_is_an_error_event_not_a_crash() -> None:
    llm = FakeLLM(["partial"], error=LLMError(f"boom {SECRET}"))
    response = await _post(make_service(llm=llm)[0], {"query": "q", "project_id": PROJECT})
    assert response.status_code == 200
    assert SECRET not in response.text
    assert json.loads(response.text.strip().split("\n\n")[-1].removeprefix("data: ")) == {
        "error": GENERIC_ERROR
    }


# ------------------------------------------------------- TASK-402.1: prompt budget


def _prompt_for(chunks: Sequence[RetrievedChunk]) -> tuple[str, str]:
    prompt = build_grounded_prompt("How do I list orders?", chunks)
    return prompt.system, prompt.user


async def test_llm_receives_exactly_the_prompt_that_was_counted_and_fits() -> None:
    chunks = [make_chunk(f"chunk{i} " + "word " * 40) for i in range(5)]
    budget = fake_counter().count_prompt(*_prompt_for(chunks[:3]))
    service, llm, _, _ = make_service(retriever=FakeRetriever(chunks), budget=budget)
    frames = await collect(service)
    system, user = llm.calls[0]
    assert fake_counter().count_prompt(system, user) <= budget
    assert user.count("<chunk ") < 5  # something was dropped to fit
    assert parse(frames)[-1]["done"] is True


async def test_over_budget_context_drops_lowest_ranked_chunks_first(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    chunks = [make_chunk(f"rank{i} " + "word " * 40) for i in range(5)]
    budget = fake_counter().count_prompt(*_prompt_for(chunks[:2]))  # fits exactly two
    service, llm, _, _ = make_service(retriever=FakeRetriever(chunks), budget=budget)
    await collect(service, "How do I list orders?")
    system, user = llm.calls[0]
    assert "rank0" in user and "rank1" in user
    assert not any(f"rank{i}" in user for i in (2, 3, 4))
    assert user.index("rank0") < user.index("rank1")  # ranking order preserved
    assert "<user_question>\nHow do I list orders?\n</user_question>" in user
    assert system == SYSTEM_PROMPT
    record = next(r for r in caplog.records if r.message == "chat stream finished")
    assert record.chunks_dropped_for_budget == 3  # type: ignore[attr-defined]
    assert record.counted_prompt_tokens == budget  # type: ignore[attr-defined]


async def test_question_that_cannot_fit_is_rejected_not_truncated_or_sent() -> None:
    service, llm, _, _ = make_service(budget=10)
    with pytest.raises(Exception, match="too long") as excinfo:
        await service.prepare(PROJECT, "how " * 50)
    assert excinfo.value.status_code == 422  # type: ignore[attr-defined]
    assert llm.calls == []


async def test_route_returns_json_422_when_nothing_fits() -> None:
    service, llm, _, _ = make_service(budget=10)
    response = await _post(service, {"query": "how " * 50, "project_id": PROJECT})
    assert response.status_code == 422
    assert response.json()["code"] == "PROMPT_TOO_LARGE"
    assert llm.calls == []


async def test_no_retrieved_context_is_still_counted_and_refused_without_the_model() -> None:
    service, llm, _, _ = make_service(retriever=FakeRetriever([]))
    prepared = await service.prepare(PROJECT, "q")
    assert prepared.counted_prompt_tokens > 0 and prepared.chunk_count == 0
    assert llm.calls == []


async def test_service_rejects_a_non_positive_budget() -> None:
    with pytest.raises(ValueError, match="positive"):
        RagService(FakeSession(), FakeRetriever(), FakeLLM(), fake_counter(), 0)  # type: ignore[arg-type]

"""Tests for prompt token counting and context fitting (TASK-402.1)."""

from typing import Any

import pytest
import tiktoken

from app.core.config import Settings
from app.core.exceptions import PromptTooLargeError, RetrievalError, TokenizerError
from app.rag import tokens
from app.rag.prompts import SYSTEM_PROMPT, build_grounded_prompt
from app.rag.retriever import RetrievedChunk
from app.rag.tokens import (
    REPLY_PRIMING_TOKENS,
    TOKENS_PER_MESSAGE,
    TiktokenPromptCounter,
    encoding_name,
    fit_prompt,
    get_prompt_counter,
)


class CharPairEncoding:
    """Test-only encoding: one token per 2 characters, so counts are exact and offline."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def encode(self, text: str, *, disallowed_special: tuple[()] = ()) -> list[int]:
        self.seen.append(text)
        return [0] * ((len(text) + 1) // 2)


def counter(encoding: CharPairEncoding | None = None) -> TiktokenPromptCounter:
    return TiktokenPromptCounter("gpt-4o-mini", encoding=encoding or CharPairEncoding())


def chunk(content: str, index: int = 0, **meta: Any) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"c{index}",
        project_id="p",
        document_id="d",
        endpoint_id=None,
        chunk_index=index,
        chunk_type="endpoint",
        content=content,
        metadata=meta,
        similarity=0.9 - index / 100,
    )


def _settings(**kwargs: Any) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@h/d",  # type: ignore[arg-type]
        openai_api_key="sk-x",  # type: ignore[arg-type]
        **kwargs,
    )


# ------------------------------------------------------------------ tokenizer selection


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini"])
def test_gpt_4o_family_uses_o200k_base(model: str) -> None:
    assert encoding_name(model) == "o200k_base"
    assert encoding_name(model) == tiktoken.encoding_name_for_model(model)


@pytest.mark.parametrize("model", ["gpt-3.5-turbo", "gpt-4", "", "made-up"])
def test_unsupported_models_are_rejected_explicitly(model: str) -> None:
    with pytest.raises(TokenizerError) as excinfo:
        encoding_name(model)
    assert excinfo.value.code == "UNSUPPORTED_TOKENIZER_MODEL"
    with pytest.raises(TokenizerError):
        TiktokenPromptCounter(model, encoding=CharPairEncoding())


def test_unloadable_vocabulary_is_a_tokenizer_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(name: str) -> Any:
        raise OSError("no network")

    monkeypatch.setattr(tiktoken, "get_encoding", boom)
    with pytest.raises(TokenizerError):
        TiktokenPromptCounter("gpt-4o")


# ------------------------------------------------------------------------------ counting


def test_counts_both_messages_roles_and_framing() -> None:
    # "ab" = 1 token, "abcd" = 2; role "system" = 3, "user" = 2
    expected = (TOKENS_PER_MESSAGE + 3 + 1) + (TOKENS_PER_MESSAGE + 2 + 2) + REPLY_PRIMING_TOKENS
    assert counter().count_prompt("ab", "abcd") == expected


def test_counts_the_whole_constructed_prompt_including_xml_and_metadata() -> None:
    encoding = CharPairEncoding()
    c = counter(encoding)
    plain = build_grounded_prompt("q?", [chunk("body")])
    rich = build_grounded_prompt("q?", [chunk("body", http_method="GET", route_path="/orders")])
    base = c.count_prompt(plain.system, plain.user)
    assert c.count_prompt(rich.system, rich.user) > base  # metadata attributes cost tokens
    assert any("<api_context>" in t and "<chunk " in t for t in encoding.seen)  # tags counted
    assert any(t == SYSTEM_PROMPT for t in encoding.seen)
    assert any("<user_question>" in t for t in encoding.seen)


def test_special_token_lookalikes_and_lone_surrogates_do_not_crash() -> None:
    assert counter().count_prompt("<|endoftext|>", "bad \ud800 text") > 0


def test_real_tiktoken_counts_are_exact_when_the_vocabulary_is_available() -> None:
    try:
        real = TiktokenPromptCounter("gpt-4o")
    except TokenizerError:
        pytest.skip("o200k_base vocabulary is not cached and cannot be downloaded")
    enc = tiktoken.get_encoding("o200k_base")
    expected = (
        2 * TOKENS_PER_MESSAGE
        + len(enc.encode("system"))
        + len(enc.encode("user"))
        + len(enc.encode("Be brief."))
        + len(enc.encode("What is GET /orders?"))
        + REPLY_PRIMING_TOKENS
    )
    assert real.count_prompt("Be brief.", "What is GET /orders?") == expected


# ------------------------------------------------------------------- init and reuse


def test_counter_is_built_once_per_model(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[str] = []

    def fake_get_encoding(name: str) -> CharPairEncoding:
        loads.append(name)
        return CharPairEncoding()

    monkeypatch.setattr(tiktoken, "get_encoding", fake_get_encoding)
    get_prompt_counter.cache_clear()
    try:
        first, again = get_prompt_counter("gpt-4o"), get_prompt_counter("gpt-4o")
        get_prompt_counter("gpt-4o-mini")
        assert first is again
        assert loads == ["o200k_base", "o200k_base"]  # one load per model, none per request
    finally:
        get_prompt_counter.cache_clear()


def test_warm_up_loads_the_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[str] = []
    monkeypatch.setattr(tokens, "get_prompt_counter", requested.append)
    monkeypatch.setattr(tokens, "get_settings", lambda: _settings(chat_model="gpt-4o"))
    tokens.warm_up_tokenizer()
    assert requested == ["gpt-4o"]


# ----------------------------------------------------------------------------- config


def test_budget_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAX_PROMPT_TOKENS", raising=False)
    assert _settings().max_prompt_tokens == 8000
    monkeypatch.setenv("MAX_PROMPT_TOKENS", "3000")
    assert _settings().max_prompt_tokens == 3000


@pytest.mark.parametrize("value", [0, -5, 128_001])
def test_invalid_budget_is_rejected(value: int) -> None:
    with pytest.raises(ValueError, match="max_prompt_tokens"):
        _settings(max_prompt_tokens=value)


# ---------------------------------------------------------------------------- fitting

CHUNKS = [chunk(f"CHUNK{i} " + "x" * 200, i) for i in range(4)]


def size(n: int, query: str = "q?") -> int:
    prompt = build_grounded_prompt(query, CHUNKS[:n])
    return counter().count_prompt(prompt.system, prompt.user)


def test_prompt_within_budget_is_unchanged() -> None:
    fitted = fit_prompt("q?", CHUNKS, counter(), size(4))
    assert fitted.chunks == tuple(CHUNKS) and fitted.dropped_chunks == 0
    assert fitted.prompt == build_grounded_prompt("q?", CHUNKS)
    assert fitted.token_count == size(4) <= fitted.budget


def test_over_budget_drops_lowest_ranked_chunks_first() -> None:
    fitted = fit_prompt("q?", CHUNKS, counter(), size(2))
    assert fitted.chunks == tuple(CHUNKS[:2])  # best two, in rank order
    assert fitted.dropped_chunks == 2
    assert fitted.token_count <= size(2)
    assert "CHUNK0" in fitted.prompt.user and "CHUNK2" not in fitted.prompt.user


def test_one_token_under_a_boundary_drops_one_more_chunk() -> None:
    assert fit_prompt("q?", CHUNKS, counter(), size(3) - 1).chunks == tuple(CHUNKS[:2])


def test_question_and_system_instructions_are_never_altered() -> None:
    question = "How do I create a refund for order 42? " * 3
    fitted = fit_prompt(question, CHUNKS, counter(), size(1, question))
    assert fitted.prompt.system == SYSTEM_PROMPT
    assert question.strip() in fitted.prompt.user


def test_empty_retrieved_context_is_counted_and_returned() -> None:
    fitted = fit_prompt("q?", [], counter(), size(0))
    assert fitted.chunks == () and fitted.dropped_chunks == 0
    assert fitted.token_count == size(0)


def test_budget_below_system_plus_question_raises() -> None:
    with pytest.raises(PromptTooLargeError) as excinfo:
        fit_prompt("q?", CHUNKS, counter(), size(0) - 1)
    assert excinfo.value.code == "PROMPT_TOO_LARGE"
    with pytest.raises(PromptTooLargeError):
        fit_prompt("q?", [], counter(), size(0) - 1)


def test_chunks_retrieved_but_none_fits_raises_instead_of_a_false_refusal() -> None:
    with pytest.raises(PromptTooLargeError) as excinfo:
        fit_prompt("q?", CHUNKS, counter(), size(0))  # fits with zero chunks only
    assert excinfo.value.code == "CONTEXT_TOO_LARGE"


def test_blank_question_still_raises_the_task_401_error() -> None:
    with pytest.raises(RetrievalError):
        fit_prompt("  ", CHUNKS, counter(), 10_000)


def test_returned_prompt_is_exactly_the_one_that_was_counted() -> None:
    c = counter()
    fitted = fit_prompt("q?", CHUNKS, c, size(3))
    assert c.count_prompt(fitted.prompt.system, fitted.prompt.user) == fitted.token_count

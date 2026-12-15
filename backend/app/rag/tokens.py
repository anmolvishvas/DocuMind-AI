"""Prompt token counting and context budgeting (docs/RULES.md section 4.4).

:class:`TiktokenPromptCounter` counts the *whole* chat prompt (both messages, so system
instructions, XML tags, chunk metadata and the question are all included) with the ``tiktoken``
encoding of the configured chat model, plus the per-message framing overhead from OpenAI's
cookbook (3 tokens per message and 3 to prime the reply). Counts come from the encoder, never
from characters or words. They match what the API bills to within a few tokens; the exact
figure is reported by OpenAI afterwards and logged next to this count.

:func:`fit_prompt` is the single place a prompt is sized: it builds the prompt with TASK-401,
counts it, and drops the *lowest-ranked* retrieved chunk until it fits. The question and the
system message are never altered. The returned :class:`FittedPrompt` holds the very prompt
that was counted; callers must send exactly that.

First use of an encoding downloads its vocabulary (``o200k_base`` for the GPT-4o family) and
``tiktoken`` caches it on disk, so only the first process start on a machine needs network
(set ``TIKTOKEN_CACHE_DIR`` to a persistent directory in containers). The application warms the
counter at startup; counters are cached per model so the encoding is loaded once per process.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import tiktoken

from app.core.config import get_settings
from app.core.exceptions import PromptTooLargeError, TokenizerError
from app.core.llm import SUPPORTED_MODELS
from app.rag.prompts import GroundedPrompt, build_grounded_prompt
from app.rag.retriever import RetrievedChunk

logger = logging.getLogger(__name__)

TOKENS_PER_MESSAGE = 3  # <|start|>{role}\n{content}<|end|>\n framing
REPLY_PRIMING_TOKENS = 3  # every reply is primed with <|start|>assistant<|message|>


class Encoding(Protocol):
    """The part of ``tiktoken.Encoding`` used here (lets tests inject a fake)."""

    def encode(self, text: str, *, disallowed_special: tuple[()] = ()) -> list[int]: ...


class PromptCounter(Protocol):
    """Counts the tokens of a two-message chat prompt."""

    def count_prompt(self, system: str, user: str) -> int: ...


def encoding_name(model: str) -> str:
    """The tiktoken encoding for ``model``; unsupported models are rejected explicitly.

    Raises:
        TokenizerError: ``model`` is not a supported chat model or tiktoken has no mapping.
    """
    if model.startswith("gemini"):
        # Gemini's tokenizer is not available offline. ``o200k_base`` is a close approximation
        # and only sizes the prompt *budget* (8k by default, far below Gemini's context window).
        return "o200k_base"
    if model not in SUPPORTED_MODELS:
        msg = f"no tokenizer for model {model!r}; expected one of {sorted(SUPPORTED_MODELS)}"
        raise TokenizerError(msg, "UNSUPPORTED_TOKENIZER_MODEL")
    try:
        return tiktoken.encoding_name_for_model(model)
    except KeyError as exc:
        raise TokenizerError(f"tiktoken has no encoding for {model!r}") from exc


class TiktokenPromptCounter:
    """:class:`PromptCounter` for one chat model."""

    def __init__(self, model: str, encoding: Encoding | None = None) -> None:
        """Load the model's encoding (may download its vocabulary once) unless injected.

        Raises:
            TokenizerError: unsupported model, or the vocabulary cannot be loaded.
        """
        name = encoding_name(model)
        if encoding is None:
            try:
                encoding = tiktoken.get_encoding(name)
            except Exception as exc:  # network, cache and corrupt-file errors alike
                logger.error("tokenizer load failed", extra={"encoding": name})
                raise TokenizerError(f"tokenizer {name!r} is unavailable") from exc
        self.model = model
        self.encoding_name = name
        self._encoding = encoding

    def _count_text(self, text: str) -> int:
        # Special-token look-alikes in documentation are ordinary text; lone surrogates are
        # replaced because they cannot be encoded.
        clean = text.encode("utf-8", errors="replace").decode("utf-8")
        return len(self._encoding.encode(clean, disallowed_special=()))

    def count_prompt(self, system: str, user: str) -> int:
        messages = (("system", system), ("user", user))
        framed = sum(
            TOKENS_PER_MESSAGE + self._count_text(role) + self._count_text(content)
            for role, content in messages
        )
        return framed + REPLY_PRIMING_TOKENS


@lru_cache(maxsize=4)
def get_prompt_counter(model: str) -> TiktokenPromptCounter:
    """The shared counter for ``model``; the encoding is loaded once per process."""
    return TiktokenPromptCounter(model)


def warm_up_tokenizer() -> None:
    """Load the configured model's encoding now (blocking: run in a thread at startup)."""
    get_prompt_counter(get_settings().chat_model)


@dataclass(frozen=True, slots=True)
class FittedPrompt:
    """A prompt verified to fit: ``token_count <= budget`` was checked on exactly ``prompt``."""

    prompt: GroundedPrompt
    chunks: tuple[RetrievedChunk, ...]
    token_count: int
    budget: int
    dropped_chunks: int


def fit_prompt(
    query: str, chunks: Sequence[RetrievedChunk], counter: PromptCounter, max_prompt_tokens: int
) -> FittedPrompt:
    """Build the grounded prompt for ``query`` so it fits ``max_prompt_tokens``.

    ``chunks`` must be in rank order (best first), as the retriever returns them. While the
    counted prompt is over budget the last (least relevant) chunk is removed and the prompt is
    rebuilt and recounted.

    Raises:
        RetrievalError: blank ``query`` (from TASK-401).
        PromptTooLargeError: the system message and question alone exceed the budget, or chunks
            were retrieved but not even the best one fits (answering without them would be a
            misleading refusal, so this is reported instead).
    """
    kept = list(chunks)
    while True:
        prompt = build_grounded_prompt(query, kept)
        count = counter.count_prompt(prompt.system, prompt.user)
        if count <= max_prompt_tokens:
            if chunks and not kept:
                _log_over_budget(
                    "no retrieved chunk fits the prompt budget", count, max_prompt_tokens
                )
                raise PromptTooLargeError(
                    "The retrieved documentation is too large for the prompt limit.",
                    "CONTEXT_TOO_LARGE",
                )
            return FittedPrompt(
                prompt, tuple(kept), count, max_prompt_tokens, len(chunks) - len(kept)
            )
        if not kept:
            _log_over_budget(
                "question and instructions exceed the budget", count, max_prompt_tokens
            )
            raise PromptTooLargeError("The question is too long for the prompt limit.")
        kept.pop()


def _log_over_budget(message: str, count: int, budget: int) -> None:
    logger.warning(message, extra={"counted_prompt_tokens": count, "max_prompt_tokens": budget})

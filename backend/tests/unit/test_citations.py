"""Citation extraction and mapping to retrieved chunks (TASK-403). Fully offline."""

import json
from typing import Any

import pytest

from app.rag.citations import extract_citations
from app.rag.prompts import GroundedPrompt
from app.rag.retriever import RetrievedChunk
from app.rag.service import PreparedChat, RagService
from app.schemas.chat import Citation


def chunk(
    chunk_id: str,
    filename: str | None = "orders.yaml",
    method: str | None = "GET",
    route: str | None = "/orders",
    document_id: str = "d1",
) -> RetrievedChunk:
    metadata: dict[str, Any] = {}
    if filename is not None:
        metadata["source_filename"] = filename
    if method is not None:
        metadata["http_method"] = method
    if route is not None:
        metadata["route_path"] = route
    return RetrievedChunk(chunk_id, "p", document_id, None, 0, "endpoint", "x", metadata, 0.9)


ORDERS = chunk("c-orders")
REFUNDS = chunk("c-refunds", "billing.yaml", "POST", "/refunds", "d2")
CHUNKS = [ORDERS, REFUNDS]


def test_single_valid_citation() -> None:
    answer = "Orders are listed. [Doc: orders.yaml | Route: GET /orders]"
    assert extract_citations(answer, CHUNKS) == [
        Citation(
            document_id="d1",
            document_filename="orders.yaml",
            http_method="GET",
            route_path="/orders",
            chunk_id="c-orders",
        )
    ]


def test_multiple_citations_map_to_the_right_chunks_in_order_of_appearance() -> None:
    answer = (
        "Refund: [Doc: billing.yaml | Route: POST /refunds]. "
        "List: [Doc: orders.yaml | Route: GET /orders]."
    )
    result = extract_citations(answer, CHUNKS)
    assert [c.chunk_id for c in result] == ["c-refunds", "c-orders"]
    assert result[0].document_filename == "billing.yaml"
    assert result[0].route_path == "/refunds"
    assert result[0].document_id == "d2"


def test_duplicate_markers_yield_one_citation() -> None:
    marker = "[Doc: orders.yaml | Route: GET /orders]"
    assert (
        len(
            extract_citations(
                f"a {marker} b {marker} c [Doc: orders.yaml | Route: /orders]", CHUNKS
            )
        )
        == 1
    )


def test_unknown_and_malformed_references_are_ignored() -> None:
    answer = (
        "[Doc: ghost.yaml | Route: GET /orders] "  # unknown document
        "[Doc: orders.yaml | Route: GET /nope] "  # unknown route
        "[Doc: orders.yaml | Route: POST /orders] "  # wrong method for that route
        "[Doc: orders.yaml | Route: not a route] "  # malformed route
        "[Doc: ] [Doc orders.yaml] [Doc: orders.yaml | Route: GET /orders"  # malformed markers
    )
    assert extract_citations(answer, CHUNKS) == []


def test_answer_without_markers_has_no_citations() -> None:
    assert extract_citations("Plain answer.", CHUNKS) == []
    assert extract_citations("", CHUNKS) == []
    assert extract_citations("[Doc: orders.yaml | Route: GET /orders]", []) == []


def test_citation_fields_come_from_chunk_metadata_not_answer_text() -> None:
    # Matching is case-insensitive, but the citation carries the stored spelling.
    result = extract_citations("[doc: ORDERS.YAML | route: get /orders]", CHUNKS)
    assert [(c.document_filename, c.http_method) for c in result] == [("orders.yaml", "GET")]


def test_route_without_method_matches_by_path() -> None:
    assert len(extract_citations("[Doc: orders.yaml | Route: /orders]", CHUNKS)) == 1


def test_best_ranked_chunk_is_cited_when_several_share_a_route() -> None:
    first, second = chunk("first"), chunk("second")
    result = extract_citations("[Doc: orders.yaml | Route: GET /orders]", [first, second])
    assert [c.chunk_id for c in result] == ["first"]


def test_missing_metadata_does_not_fail() -> None:
    no_name = chunk("n", filename=None)
    no_route = chunk("r", "guide.md", None, None)
    bad_types = RetrievedChunk("b", "p", "d", None, 0, "x", "x", {"route_path": 5}, 0.5)
    chunks = [no_name, no_route, bad_types, ORDERS]
    result = extract_citations(
        "[Doc: guide.md] [Doc: orders.yaml | Route: GET /orders] [Doc: guide.md | Route: /x]",
        chunks,
    )
    assert [c.chunk_id for c in result] == ["r", "c-orders"]
    assert result[0].route_path is None and result[0].http_method is None


def test_escaped_marker_text_is_unescaped() -> None:
    c = chunk("amp", "a&b.yaml", "GET", "/q")
    assert len(extract_citations("[Doc: a&amp;b.yaml | Route: GET /q]", [c])) == 1


@pytest.mark.asyncio
async def test_completed_chat_response_contains_structured_citations() -> None:
    class LLM:
        async def stream_chat(self, system: str, user: str) -> Any:
            for part in ("Lists orders ", "[Doc: orders.yaml | Route: GET /orders]", "."):
                yield part

    service = RagService(None, None, LLM(), None, 1000)  # type: ignore[arg-type]
    prepared = PreparedChat("p", GroundedPrompt("s", "u"), 2, 0.0, 0.0, 1, 0, tuple(CHUNKS))
    frames = [f async for f in service.stream(prepared)]
    done = json.loads(frames[-1].removeprefix("data: "))
    assert done == {
        "done": True,
        "usage": None,
        "citations": [
            {
                "document_id": "d1",
                "document_filename": "orders.yaml",
                "http_method": "GET",
                "route_path": "/orders",
                "chunk_id": "c-orders",
            }
        ],
    }

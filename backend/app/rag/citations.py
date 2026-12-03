"""Citation extraction and reference mapping (TASK-403).

The grounded prompt (TASK-401) tells the model to cite with ``[Doc: <filename> | Route:
<METHOD /path>]`` (docs/ARCHITECTURE.md section 4.4). This module finds those markers in the
finished answer and resolves each one against the chunks that were actually retrieved and sent
to the model.

The answer text is only ever used as a *lookup key*. Every field of a returned
:class:`~app.schemas.chat.Citation` is copied from a retrieved chunk's stored metadata, so a
marker that names a document or route that was not retrieved produces nothing; the model cannot
fabricate a citation. Pure functions, no I/O.
"""

import re
from collections.abc import Sequence
from html import unescape

from app.rag.retriever import RetrievedChunk
from app.schemas.chat import Citation

# ``[Doc: file.yaml | Route: GET /orders]``; the route part is optional. Brackets and pipes are
# the delimiters, so neither can appear inside a captured part.
_MARKER = re.compile(
    r"\[\s*Doc:\s*(?P<doc>[^\[\]|]+?)\s*(?:\|\s*Route:\s*(?P<route>[^\[\]|]*?)\s*)?\]",
    re.IGNORECASE,
)
_ROUTE = re.compile(r"^(?:(?P<method>[A-Za-z]+)\s+)?(?P<path>/\S*)$")


def _text(chunk: RetrievedChunk, key: str) -> str | None:
    value = chunk.metadata.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _split_route(raw: str | None) -> tuple[str | None, str | None] | None:
    """``"GET /a"`` -> ``("GET", "/a")``, ``"/a"`` -> ``(None, "/a")``, empty -> ``(None, None)``.

    Returns ``None`` for text that is not a route at all (a malformed marker).
    """
    text = unescape(raw or "").strip()
    if not text:
        return (None, None)
    match = _ROUTE.match(text)
    if match is None:
        return None
    method = match["method"]
    return (method.upper() if method else None, match["path"])


def _matches(chunk: RetrievedChunk, doc: str, method: str | None, path: str | None) -> bool:
    filename = _text(chunk, "source_filename")
    if filename is None or filename.casefold() != doc.casefold():
        return False
    chunk_path = _text(chunk, "route_path")
    if path is None:
        return chunk_path is None  # ``[Doc: x]`` only names route-less chunks
    if chunk_path != path:
        return False
    chunk_method = _text(chunk, "http_method")
    return method is None or chunk_method is None or chunk_method.upper() == method


def extract_citations(answer: str, chunks: Sequence[RetrievedChunk]) -> list[Citation]:
    """Citations for every marker in ``answer`` that resolves to one of ``chunks``.

    Markers are resolved in order of appearance. When several chunks share a document and route
    the best-ranked one (earliest in ``chunks``) is cited. A chunk is cited at most once however
    many markers point at it. Unknown, malformed or unresolvable markers are ignored.
    """
    citations: list[Citation] = []
    seen: set[str] = set()
    for marker in _MARKER.finditer(answer):
        route = _split_route(marker["route"])
        if route is None:
            continue
        method, path = route
        doc = unescape(marker["doc"]).strip()
        chunk = next((c for c in chunks if _matches(c, doc, method, path)), None)
        if chunk is None or chunk.chunk_id in seen:
            continue
        seen.add(chunk.chunk_id)
        filename = _text(chunk, "source_filename")
        if filename is None:  # unreachable: _matches requires it; keeps the type honest
            continue
        citations.append(
            Citation(
                document_id=chunk.document_id,
                document_filename=filename,
                http_method=_text(chunk, "http_method"),
                route_path=_text(chunk, "route_path"),
                chunk_id=chunk.chunk_id,
            )
        )
    return citations

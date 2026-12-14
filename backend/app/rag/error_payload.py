"""Deterministic analysis of an API error payload against a documented schema (TASK-503).

Two pure, offline helpers used before any LLM is involved:

* :func:`redact_secrets` returns a copy of the payload in which values that look like
  credentials (by key name, or by shape: bearer tokens, JWTs, ``sk-`` keys, ``key=value``
  secrets) are replaced by :data:`REDACTED`. Only the redacted copy may be shown to the model
  or returned to the client.
* :func:`compare_with_schema` walks the payload alongside the documented JSON Schema and lists
  structural mismatches: missing required fields, wrong JSON types, values outside a documented
  enum, fields the schema does not document, and values that match none of the documented
  alternatives. A mismatch never carries a payload *value*, only paths, JSON type names and
  documented facts, so nothing secret can leak through it.

The schemas are the stored, already dereferenced ones (TASK-202); the only ``$ref`` left are
recursive ones, looked up in ``definitions`` (``Document.recursive_schemas``). Walks are bounded
in depth, array items and findings, so a hostile payload or schema cannot make them expensive.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from app.schemas.endpoint import ContentSchema

REDACTED: Final = "[REDACTED]"
MAX_DEPTH: Final = 32
MAX_ARRAY_ITEMS: Final = 50
MAX_MISMATCHES: Final = 50
MAX_FIELD_PATHS: Final = 200
# Schema nodes visited per comparison, across all alternatives: a recursive schema such as
# ``A = {"allOf": [A, A]}`` would otherwise grow exponentially before MAX_DEPTH stops it.
MAX_CHECK_STEPS: Final = 20_000

_SECRET_KEY: Final = re.compile(
    r"pass(?:word|wd|phrase)?|secret|token|api[-_]?key|apikey|authori[sz]ation|cookie|"
    r"credential|private[-_]?key|access[-_]?key|session[-_]?id|signature|bearer",
    re.IGNORECASE,
)
_SECRET_VALUE: Final = re.compile(
    r"\bBearer\s+[A-Za-z0-9._~+/=-]+"  # Authorization header values
    r"|\bBasic\s+[A-Za-z0-9+/=]{8,}"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"  # JWT
    r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"  # provider-style secret keys
    r"|\b(?:api[-_]?key|token|secret|password|passwd)\s*[=:]\s*[^\s,;&\"']+",
    re.IGNORECASE,
)

Issue = Literal[
    "missing_required_field",
    "type_mismatch",
    "enum_mismatch",
    "undocumented_field",
    "no_matching_alternative",
]


@dataclass(frozen=True, slots=True)
class Mismatch:
    """One difference between the payload and the documented schema."""

    path: str  # JSONPath-like location, e.g. "$.error.fields[0].code"
    issue: Issue
    expected: str | None = None  # documented fact (type, enum values, field name)
    actual: str | None = None  # JSON type of the payload value; never the value itself


# ----------------------------------------------------------------------------- redaction


def redact_secrets(payload: Any) -> tuple[Any, list[str]]:
    """Return ``(redacted copy, paths of redacted values)``; ``payload`` is not modified."""
    redacted_paths: list[str] = []

    def walk(node: Any, path: str, depth: int) -> Any:
        if depth > MAX_DEPTH:
            redacted_paths.append(path)
            return REDACTED
        if isinstance(node, dict):
            result: dict[str, Any] = {}
            for key, value in node.items():
                child = _child(path, str(key))
                if _SECRET_KEY.search(str(key)) and value not in (None, "", [], {}):
                    redacted_paths.append(child)
                    result[key] = REDACTED
                else:
                    result[key] = walk(value, child, depth + 1)
            return result
        if isinstance(node, list):
            return [walk(item, f"{path}[{index}]", depth + 1) for index, item in enumerate(node)]
        if isinstance(node, str):
            cleaned = _SECRET_VALUE.sub(REDACTED, node)
            if cleaned != node:
                redacted_paths.append(path)
            return cleaned
        return node

    return walk(payload, "$", 0), redacted_paths


def field_paths(payload: Any) -> list[str]:
    """The field paths present in ``payload`` (array items collapsed to ``[]``), bounded."""
    seen: dict[str, None] = {}
    # Pre-order walk in document order; a path is recorded when its node is visited.
    stack: list[tuple[Any, str, int, bool]] = [(payload, "$", 0, False)]
    while stack and len(seen) < MAX_FIELD_PATHS:
        node, path, depth, is_field = stack.pop()
        if is_field:
            seen.setdefault(path)
        if depth >= MAX_DEPTH:
            continue
        if isinstance(node, dict):
            for key, value in reversed(list(node.items())):
                stack.append((value, _child(path, str(key)), depth + 1, True))
        elif isinstance(node, list):
            for item in reversed(node[:MAX_ARRAY_ITEMS]):
                stack.append((item, f"{path}[]", depth + 1, False))
    return list(seen)


# ------------------------------------------------------------------------ schema comparison


def compare_with_schema(
    payload: Any, schema: Any, definitions: Mapping[str, Any] | None = None
) -> list[Mismatch]:
    """Structural differences between ``payload`` and ``schema`` (at most MAX_MISMATCHES)."""
    checker = _Checker(definitions or {})
    checker.check(payload, schema, "$", 0)
    return checker.found[:MAX_MISMATCHES]


class _Checker:
    def __init__(self, definitions: Mapping[str, Any], budget: list[int] | None = None) -> None:
        self._definitions = definitions
        self._budget = budget if budget is not None else [MAX_CHECK_STEPS]  # shared by probes
        self.found: list[Mismatch] = []

    def _add(self, mismatch: Mismatch) -> None:
        if len(self.found) < MAX_MISMATCHES:
            self.found.append(mismatch)

    def _deref(self, schema: Any) -> Any:
        """Follow recursive ``$ref`` pointers; an unknown pointer checks nothing.

        Only a chain of pointers that leads back to itself without reaching a schema can loop
        here, so the guard is per call. Recursion through the payload is bounded by MAX_DEPTH.
        """
        followed: set[str] = set()
        while isinstance(schema, dict) and isinstance(schema.get("$ref"), str):
            ref = schema["$ref"]
            if ref in followed or ref not in self._definitions:
                return True
            followed.add(ref)
            siblings = {k: v for k, v in schema.items() if k != "$ref"}
            target = self._definitions[ref]
            schema = {**target, **siblings} if isinstance(target, dict) else target
        return schema

    def check(self, value: Any, schema: Any, path: str, depth: int) -> None:
        if depth > MAX_DEPTH or len(self.found) >= MAX_MISMATCHES or self._budget[0] <= 0:
            return
        self._budget[0] -= 1
        schema = self._deref(schema)
        if schema is False:
            self._add(Mismatch(path, "undocumented_field"))
            return
        if not isinstance(schema, dict):
            return  # ``True``, missing or malformed: anything is allowed

        for part in schema.get("allOf") or ():
            self.check(value, part, path, depth + 1)
        for keyword in ("oneOf", "anyOf"):
            variants = schema.get(keyword)
            if (
                isinstance(variants, list)
                and variants
                and not self._any_matches(value, variants, path, depth)
            ):
                alternative = f"one {keyword} alternative"
                self._add(Mismatch(path, "no_matching_alternative", alternative, _type(value)))

        expected = _expected_types(schema)
        if expected and not _type_matches(value, expected):
            self._add(Mismatch(path, "type_mismatch", " | ".join(expected), _type(value)))
            return  # its children cannot be compared meaningfully
        enum = schema.get("enum")
        if isinstance(enum, list) and enum and value not in enum:
            documented = ", ".join(_enum_text(item) for item in enum[:20])
            self._add(Mismatch(path, "enum_mismatch", documented, _type(value)))

        if isinstance(value, dict):
            self._check_object(value, schema, path, depth)
        elif isinstance(value, list):
            items = schema.get("items")
            if items is not None:
                for index, item in enumerate(value[:MAX_ARRAY_ITEMS]):
                    self.check(item, items, f"{path}[{index}]", depth + 1)

    def _check_object(
        self,
        value: dict[str, Any],
        schema: dict[str, Any],
        path: str,
        depth: int,
    ) -> None:
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        required = schema.get("required")
        for name in required if isinstance(required, list) else ():
            if isinstance(name, str) and name not in value:
                self._add(Mismatch(_child(path, name), "missing_required_field", name, None))
        additional = schema.get("additionalProperties")
        for name, item in value.items():
            child = _child(path, str(name))
            if name in properties:
                self.check(item, properties[name], child, depth + 1)
            elif isinstance(additional, dict):
                self.check(item, additional, child, depth + 1)
            elif additional is False or (properties and additional is not True):
                # Not declared. Reported as a fact, not necessarily an error.
                self._add(Mismatch(child, "undocumented_field", None, _type(item)))

    def _any_matches(self, value: Any, variants: list[Any], path: str, depth: int) -> bool:
        for variant in variants:
            probe = _Checker(self._definitions, self._budget)
            probe.check(value, variant, path, depth + 1)
            if not any(m.issue != "undocumented_field" for m in probe.found):
                return True
        return False


# ------------------------------------------------------------------------------- helpers

_JSON_TYPES: Final = ("object", "array", "string", "integer", "number", "boolean", "null")


def _expected_types(schema: Mapping[str, Any]) -> list[str]:
    declared = schema.get("type")
    types = [declared] if isinstance(declared, str) else declared
    if not isinstance(types, list):
        return []
    result = [t for t in types if isinstance(t, str) and t in _JSON_TYPES]
    if result and schema.get("nullable") is True and "null" not in result:  # OpenAPI 3.0
        result.append("null")
    return result


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _type_matches(value: Any, expected: list[str]) -> bool:
    actual = _type(value)
    if actual in expected:
        return True
    return actual == "integer" and "number" in expected


def _enum_text(item: Any) -> str:
    text = item if isinstance(item, str) else repr(item)
    return text if len(text) <= 64 else text[:64] + "..."


_PLAIN_KEY: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _child(path: str, key: str) -> str:
    if _PLAIN_KEY.match(key):
        return f"{path}.{key}"
    escaped = key.replace("\\", "\\\\").replace("'", "\\'")
    return f"{path}['{escaped}']"


def iter_json_schemas(content: Sequence[ContentSchema]) -> Iterator[tuple[str, Any]]:
    """``(media_type, schema)`` of the declared contents that have one, JSON media types first."""
    entries = sorted(content, key=lambda entry: "json" not in entry.media_type.lower())
    for entry in entries:
        if entry.schema_definition is not None:
            yield entry.media_type, entry.schema_definition

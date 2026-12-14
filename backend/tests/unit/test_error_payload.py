"""Unit tests for the deterministic error-payload helpers (TASK-503). Pure, offline."""

from typing import Any

from app.rag.error_payload import (
    MAX_MISMATCHES,
    REDACTED,
    compare_with_schema,
    field_paths,
    iter_json_schemas,
    redact_secrets,
)
from app.schemas.endpoint import ContentSchema

NODE = "#/components/schemas/Node"
DEFINITIONS: dict[str, Any] = {
    NODE: {
        "type": "object",
        "required": ["id"],
        "properties": {"id": {"type": "integer"}, "next": {"$ref": NODE}},
    }
}


def _issues(payload: Any, schema: Any, definitions: Any = None) -> set[tuple[str, str]]:
    return {(m.path, m.issue) for m in compare_with_schema(payload, schema, definitions)}


def test_matching_payload_has_no_mismatches() -> None:
    schema = {
        "type": "object",
        "required": ["n"],
        "properties": {
            "n": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
    }
    assert _issues({"n": 3, "tags": ["a"]}, schema) == set()  # an integer is a valid number


def test_nullable_and_type_lists() -> None:
    assert _issues(None, {"type": "string", "nullable": True}) == set()
    assert _issues(None, {"type": ["string", "null"]}) == set()
    assert _issues(None, {"type": "string"}) == {("$", "type_mismatch")}
    assert _issues(True, {"type": "integer"}) == {("$", "type_mismatch")}  # bool is not int


def test_recursive_references_are_followed_and_cycles_terminate() -> None:
    payload = {"id": 1, "next": {"id": "two", "next": {"next": {"id": 4}}}}
    assert _issues(payload, {"$ref": NODE}, DEFINITIONS) == {
        ("$.next.id", "type_mismatch"),
        ("$.next.next.id", "missing_required_field"),
    }
    # An unknown pointer checks nothing (it is reported by the tools as unresolved).
    assert _issues({"anything": 1}, {"$ref": "#/missing"}, DEFINITIONS) == set()


def test_one_of_requires_a_matching_alternative() -> None:
    schema = {"oneOf": [{"type": "string"}, {"type": "object", "required": ["code"]}]}
    assert _issues("text", schema) == set()
    assert _issues({"code": 1}, schema) == set()
    assert _issues({"other": 1}, schema) == {("$", "no_matching_alternative")}


def test_additional_properties_and_false_schemas() -> None:
    open_map = {"type": "object", "additionalProperties": {"type": "integer"}}
    assert _issues({"a": 1, "b": "x"}, open_map) == {("$.b", "type_mismatch")}
    closed = {"type": "object", "properties": {"a": {}}, "additionalProperties": False}
    assert _issues({"a": 1, "weird key": 2}, closed) == {("$['weird key']", "undocumented_field")}
    assert _issues({"a": 1}, {"properties": {"a": False}}) == {("$.a", "undocumented_field")}


def test_self_referencing_schemas_stay_cheap() -> None:
    loop = "#/loop"
    bomb = {loop: {"allOf": [{"$ref": loop}, {"$ref": loop}], "oneOf": [{"$ref": loop}] * 3}}
    assert _issues({"a": 1}, {"$ref": loop}, bomb) == set()  # returns, bounded by the budget
    chain = {"#/a": {"$ref": "#/b"}, "#/b": {"$ref": "#/a"}}
    assert _issues(1, {"$ref": "#/a"}, chain) == set()  # a pointer cycle checks nothing


def test_findings_are_bounded() -> None:
    schema = {"type": "object", "properties": {"x": {}}}
    payload = {f"k{i}": i for i in range(MAX_MISMATCHES * 3)}
    assert len(compare_with_schema(payload, schema)) == MAX_MISMATCHES


def test_redaction_by_key_and_by_value_shape() -> None:
    payload = {
        "password": "hunter2",
        "refresh_token": "abc",
        "empty_secret": "",
        "detail": "retry with token=abcd1234 later",
        "items": [{"note": "key sk-ABCDEFGHIJKLMNOPQRST leaked"}],
        "count": 3,
    }
    redacted, paths = redact_secrets(payload)
    assert redacted["password"] == redacted["refresh_token"] == REDACTED
    assert redacted["empty_secret"] == ""  # nothing to hide
    assert redacted["detail"] == f"retry with {REDACTED} later"
    assert redacted["items"][0]["note"] == f"key {REDACTED} leaked"
    assert redacted["count"] == 3
    assert paths == ["$.password", "$.refresh_token", "$.detail", "$.items[0].note"]
    assert payload["password"] == "hunter2"  # noqa: S105  (the input is not modified)


def test_field_paths_are_in_document_order() -> None:
    payload = {"b": {"c": [{"d": 1}, {"e": 2}]}, "a": 0}
    assert field_paths(payload) == ["$.b", "$.b.c", "$.b.c[].d", "$.b.c[].e", "$.a"]


def test_json_media_types_are_preferred() -> None:
    contents = [
        ContentSchema(media_type="text/plain", schema_definition={"type": "string"}),
        ContentSchema(media_type="application/xml"),
        ContentSchema(media_type="application/problem+json", schema_definition={"type": "object"}),
    ]
    assert [media for media, _ in iter_json_schemas(contents)] == [
        "application/problem+json",
        "text/plain",
    ]

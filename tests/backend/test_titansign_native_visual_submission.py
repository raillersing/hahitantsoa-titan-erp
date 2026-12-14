import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.native_visual_submission import (
    MAX_BODY_BYTES,
    MAX_POINTS,
    MAX_STROKES,
    VERSION,
    parse_visual_submission,
)


@pytest.fixture
def scope():
    return ChallengeScope(
        uuid4(), "tenant", "request", "revision", "participant", "web", "a" * 64, "b" * 64
    )


@pytest.fixture
def payload(scope):
    return {
        "version": VERSION,
        "session_id": str(scope.session_id),
        "document_sha256": scope.document_sha256,
        "strokes": [[{"x": 0, "y": 0.2}, {"x": 1, "y": 0.8}]],
    }


def encode(payload):
    return json.dumps(payload).encode()


def test_server_hash_and_canonical_geometry(scope, payload):
    value = parse_visual_submission(encode(payload), scope=scope)
    assert value.stroke_count == 1
    assert value.point_count == 2
    assert hashlib.sha256(value.canonical_bytes).hexdigest() == value.submission_sha256
    assert "canonical_bytes" not in repr(value)
    assert json.loads(value.canonical_bytes) == payload
    payload["strokes"][0].insert(0, {"y": 0.2, "x": -0.0})
    assert parse_visual_submission(encode(payload), scope=scope) == value


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", "unknown"),
        ("session_id", str(uuid4())),
        ("document_sha256", "c" * 64),
        ("pressure", 0.5),
        ("device_id", "test"),
        ("identity_verified", True),
        ("timestamp", 100),
    ],
)
def test_reject_extra_fields_or_wrong_binding(scope, payload, field, value):
    payload[field] = value
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(encode(payload), scope=scope)


@pytest.mark.parametrize("value", [True, None, "0.2", -0.1, 1.1, float("nan"), float("inf")])
def test_reject_invalid_coordinate(scope, payload, value):
    payload["strokes"][0][0]["x"] = value
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(encode(payload), scope=scope)


@pytest.mark.parametrize("field", ["pressure", "t", "tilt", "device", "timestamp"])
def test_reject_dynamic_point_metadata(scope, payload, field):
    payload["strokes"][0][0][field] = 0
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(encode(payload), scope=scope)


@pytest.mark.parametrize(
    "strokes",
    [
        [],
        [[]],
        [[{"x": 0, "y": 0}]],
        [[{"x": 0, "y": 0}, {"x": 0, "y": 0}]],
        [[{"x": 0, "y": 0}]] * (MAX_STROKES + 1),
        [[{"x": 0, "y": 0}] * (MAX_POINTS + 1)],
    ],
)
def test_reject_empty_or_unbounded_capture(scope, payload, strokes):
    payload["strokes"] = strokes
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(encode(payload), scope=scope)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{" + b"x" * MAX_BODY_BYTES,
        b"\xff",
        b'{"version":"a","version":"b"}',
        b"[" * 2000 + b"]" * 2000,
    ],
)
def test_malformed_body_rejected(scope, body):
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(body, scope=scope)


def test_wrong_server_scope_and_distinct_geometry(scope, payload):
    original = parse_visual_submission(encode(payload), scope=scope)
    payload["strokes"][0].reverse()
    assert parse_visual_submission(encode(payload), scope=scope) != original
    with pytest.raises(SignatureLifecycleError, match="signature_capture_invalid"):
        parse_visual_submission(encode(payload), scope=replace(scope, session_id=uuid4()))

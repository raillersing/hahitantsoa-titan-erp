"""Synthetic notifications and API observations; no live account or signature."""

import base64
import hmac
import json
from dataclasses import asdict, replace
from uuid import UUID, uuid4

import pytest

from apps.signatures.providers.docusign.connect_hmac import ConnectAuthenticationError
from apps.signatures.providers.docusign.connect_reconciliation import (
    AuthoritativeEnvelopeStatus,
    ConnectReconciliationError,
    EnvelopeBinding,
    ReconciliationCursor,
    admit_connect_notice,
    binding_digest,
    finish_refresh,
    request_refresh,
)

KEY = b"k" * 32


@pytest.fixture
def binding():
    return EnvelopeBinding(uuid4(), uuid4(), uuid4(), "a" * 64, uuid4(), uuid4(), "123", 1)


def message(binding, event="envelope-completed", timestamp="2026-12-10T10:00:00.1234567Z"):
    return {
        "event": event,
        "apiVersion": "v2.1",
        "configurationId": 123,
        "generatedDateTime": timestamp,
        "retryCount": 0,
        "data": {
            "accountId": str(binding.account_id),
            "envelopeId": str(binding.envelope_id),
            "envelopeSummary": {"status": "completed", "email": "fixture@example.invalid"},
        },
        "uri": "https://example.invalid/never-follow",
    }


def admit(binding, payload=None, key=KEY):
    if payload is None:
        payload = message(binding)
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    header = base64.b64encode(hmac.digest(key, raw, "sha256")).decode()
    return admit_connect_notice(
        raw_body=raw,
        signature_headers=(("X-DocuSign-Signature-1", header),),
        trusted_account_keys=(KEY,),
        binding=binding,
    )


@pytest.mark.parametrize(
    "event",
    [
        "envelope-sent",
        "envelope-delivered",
        "envelope-completed",
        "envelope-declined",
        "envelope-voided",
        "envelope-corrected",
    ],
)
def test_admission_only_hint(binding, event):
    hint = admit(binding, message(binding, event))
    assert hint.event == event
    assert hint.binding_sha256 == binding_digest(binding)
    assert hint.generated_at.endswith("1234567Z")
    assert set(asdict(hint)) == {"binding_sha256", "body_sha256", "event", "generated_at"}
    assert "fixture@example.invalid" not in repr(hint)
    assert "example.invalid" not in repr(hint)


def test_hmac_first(binding):
    with pytest.raises(ConnectAuthenticationError):
        admit(binding, b"not JSON", key=b"q" * 32)


@pytest.mark.parametrize(
    "field,value",
    [
        ("event", "recipient-completed"),
        ("event", []),
        ("apiVersion", "v2.0"),
        ("configurationId", "124"),
        ("configurationId", True),
        ("configurationId", 123.0),
        ("configurationId", "0123"),
        ("configurationId", None),
        ("generatedDateTime", "2026-02-30T10:00:00Z"),
        ("generatedDateTime", "2026-12-10T10:00:00"),
        ("generatedDateTime", "2026-12-10T10:00:00.12345678Z"),
        ("generatedDateTime", 0),
        ("data", []),
        ("data", None),
    ],
)
def test_malformed_or_foreign_notice(binding, field, value):
    payload = message(binding)
    payload[field] = value
    with pytest.raises(ConnectReconciliationError):
        admit(binding, payload)


@pytest.mark.parametrize("field", ["accountId", "envelopeId"])
@pytest.mark.parametrize("value", [str(uuid4()), str(UUID(int=0)), "x", None, 1])
def test_scope_substitution(binding, field, value):
    payload = message(binding)
    payload["data"][field] = value
    with pytest.raises(ConnectReconciliationError):
        admit(binding, payload)


@pytest.mark.parametrize(
    "field", ["event", "data", "apiVersion", "configurationId", "generatedDateTime"]
)
def test_missing_required(binding, field):
    payload = message(binding)
    del payload[field]
    with pytest.raises(ConnectReconciliationError):
        admit(binding, payload)


@pytest.mark.parametrize(
    "payload",
    [
        b"{}",
        b"[]",
        b"null",
        b"\xff",
        b'{"x":NaN}',
        b'{"event":"a","event":"b"}',
        b'{"data":{"accountId":"a","accountId":"b"}}',
        b"[" * 2000 + b"]" * 2000,
    ],
)
def test_strict_parser(binding, payload):
    with pytest.raises(ConnectReconciliationError):
        admit(binding, payload)


def test_configuration_string_and_uppercase_uuid(binding):
    payload = message(binding)
    payload["configurationId"] = "123"
    payload["data"]["accountId"] = str(binding.account_id).upper()
    assert admit(binding, payload).binding_sha256 == binding_digest(binding)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", UUID(int=0)),
        ("request_id", "not-a-uuid"),
        ("revision_id", UUID(int=0)),
        ("document_sha256", "A" * 64),
        ("account_id", UUID(int=0)),
        ("envelope_id", UUID(int=0)),
        ("configuration_id", "0"),
        ("configuration_version", True),
        ("configuration_version", 2**63),
    ],
)
def test_invalid_binding(binding, field, value):
    with pytest.raises(ConnectReconciliationError):
        binding_digest(replace(binding, **{field: value}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", uuid4()),
        ("request_id", uuid4()),
        ("revision_id", uuid4()),
        ("document_sha256", "b" * 64),
        ("account_id", uuid4()),
        ("envelope_id", uuid4()),
        ("configuration_id", "124"),
        ("configuration_version", 2),
    ],
)
def test_binding_fingerprint_covers_scope(binding, field, value):
    assert binding_digest(binding) != binding_digest(replace(binding, **{field: value}))


def request(binding, cursor, hint=None, recorded=False):
    return request_refresh(
        binding=binding, cursor=cursor, hint=hint or admit(binding), already_recorded=recorded
    )


def observation(binding, generation, status="completed"):
    return AuthoritativeEnvelopeStatus(
        binding_digest(binding), generation, binding.account_id, binding.envelope_id, status
    )


def finish(binding, cursor, generation, observed=None):
    return finish_refresh(
        binding=binding,
        cursor=cursor,
        fetched_generation=generation,
        observation=observed or observation(binding, generation),
    )


def test_duplicate_and_out_of_order(binding):
    cursor = ReconciliationCursor(binding_digest(binding))
    first = admit(binding)
    cursor = request(binding, cursor, first)
    assert request(binding, cursor, first, True) == cursor
    # An older sent event arrives during a fetch triggered by completion.
    old = admit(binding, message(binding, "envelope-sent", "2026-12-09T10:00:00Z"))
    cursor = request(binding, cursor, old)
    assert cursor.requested == 2 and cursor.processed == 0
    result = finish(binding, cursor, 1)
    assert result.disposition == "stale_refresh" and result.cursor == cursor
    result = finish(binding, cursor, 2)
    assert result.disposition == "verify_evidence_required"
    assert result.cursor.processed == 2
    assert finish(binding, result.cursor, 2).disposition == "stale_refresh"


def test_retry_changed_body_is_extra_refresh_only(binding):
    cursor = request(binding, ReconciliationCursor(binding_digest(binding)))
    payload = message(binding)
    payload["retryCount"] = 1
    hint = admit(binding, payload)
    assert hint.body_sha256 != admit(binding).body_sha256
    assert request(binding, cursor, hint).requested == 2


@pytest.mark.parametrize(
    "status,expected",
    [
        ("created", "awaiting_provider"),
        ("sent", "awaiting_provider"),
        ("delivered", "awaiting_provider"),
        ("completed", "verify_evidence_required"),
        ("declined", "review_declined"),
        ("voided", "review_voided"),
    ],
)
def test_authoritative_status_not_notification_status(binding, status, expected):
    cursor = request(binding, ReconciliationCursor(binding_digest(binding)))
    result = finish(binding, cursor, 1, observation(binding, 1, status))
    assert result.disposition == expected
    assert result.cursor.processed == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("binding_sha256", "b" * 64),
        ("fetched_generation", 2),
        ("fetched_generation", True),
        ("account_id", uuid4()),
        ("envelope_id", uuid4()),
        ("status", "signed"),
        ("status", []),
        ("status", True),
    ],
)
def test_foreign_api_response(binding, field, value):
    cursor = request(binding, ReconciliationCursor(binding_digest(binding)))
    with pytest.raises(ConnectReconciliationError):
        finish(binding, cursor, 1, replace(observation(binding, 1), **{field: value}))


@pytest.mark.parametrize("requested,processed", [(-1, 0), (0, 1), (True, 0), (2**63, 0), (1, True)])
def test_invalid_cursor(binding, requested, processed):
    with pytest.raises(ConnectReconciliationError):
        request(binding, ReconciliationCursor(binding_digest(binding), requested, processed))


@pytest.mark.parametrize("generation", [0, -1, 2, True, "1"])
def test_bad_fetch_generation(binding, generation):
    cursor = request(binding, ReconciliationCursor(binding_digest(binding)))
    with pytest.raises(ConnectReconciliationError):
        finish(binding, cursor, generation)


def test_no_cursor_overflow(binding):
    cursor = ReconciliationCursor(binding_digest(binding), 2**63 - 1, 0)
    with pytest.raises(ConnectReconciliationError):
        request(binding, cursor)


def test_foreign_hint_and_cursor(binding):
    cursor = ReconciliationCursor(binding_digest(binding))
    other = replace(binding, tenant_id=uuid4())
    with pytest.raises(ConnectReconciliationError):
        request(binding, cursor, admit(other))
    with pytest.raises(ConnectReconciliationError):
        request(other, cursor)


@pytest.mark.parametrize(
    "field,value",
    [
        ("body_sha256", "A" * 64),
        ("body_sha256", None),
        ("event", []),
        ("event", "recipient-completed"),
        ("generated_at", "invalid"),
    ],
)
def test_malformed_hint_cannot_be_recorded(binding, field, value):
    cursor = ReconciliationCursor(binding_digest(binding))
    with pytest.raises(ConnectReconciliationError):
        request(binding, cursor, replace(admit(binding), **{field: value}))


@pytest.mark.parametrize("recorded", [0, 1, None, "true"])
def test_duplicate_flag_must_be_boolean(binding, recorded):
    with pytest.raises(ConnectReconciliationError):
        request(binding, ReconciliationCursor(binding_digest(binding)), recorded=recorded)


def test_prior_configuration_response_cannot_ack_new_binding(binding):
    newer = replace(binding, configuration_version=2)
    cursor = request(newer, ReconciliationCursor(binding_digest(newer)))
    with pytest.raises(ConnectReconciliationError):
        finish(newer, cursor, 1, observation(binding, 1))

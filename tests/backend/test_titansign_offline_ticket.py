import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from apps.signatures.sync.offline_envelope import (
    MAX_CAPTURE_BYTES,
    EncryptedCapture,
    decrypt_capture,
    encrypt_capture,
)
from apps.signatures.sync.offline_ticket import (
    MAX_TICKET_BYTES,
    OfflineScope,
    OfflineTicketError,
    SignedOfflineTicket,
    issue_offline_ticket,
    ticket_fingerprint,
    verify_offline_ticket,
)

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
DEADLINE = NOW + timedelta(hours=2)
KEY = bytes(range(32))  # Synthetic test key only.


@pytest.fixture
def ctx():
    scope = OfflineScope(
        *(uuid4() for _ in range(5)), "native_web", "a" * 64, "b" * 64, "c" * 64, "d" * 64
    )
    key = Ed25519PrivateKey.generate()
    issue_args = dict(
        scope=scope,
        ticket_id=uuid4(),
        key_id="key-1",
        signing_key=key,
        now=NOW,
        request_expires_at=DEADLINE,
    )
    signed = issue_offline_ticket(**issue_args)
    verify_args = dict(
        expected_scope=scope,
        expected_key_id="key-1",
        pinned_key=key.public_key(),
        now=NOW,
        request_expires_at=DEADLINE,
    )
    return signed, issue_args, verify_args


def test_verified_ticket_and_canonical_round_trip(ctx):
    signed, issue, verify = ctx
    ticket = verify_offline_ticket(signed, **verify)
    assert ticket.ticket_id == issue["ticket_id"] and ticket.scope == issue["scope"]
    assert ticket.expires_at == NOW + timedelta(hours=1)
    assert len(ticket_fingerprint(signed)) == 32
    assert len(signed.signature) == 64
    assert signed == issue_offline_ticket(**issue)
    assert signed.payload.hex() not in repr(signed)


@pytest.mark.parametrize(
    "field", ["tenant_id", "request_id", "revision_id", "participant_id", "device_id"]
)
def test_uuid_scope_substitution(ctx, field):
    signed, _, verify = ctx
    verify["expected_scope"] = replace(verify["expected_scope"], **{field: uuid4()})
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(signed, **verify)


@pytest.mark.parametrize(
    "field", ["document_sha256", "policy_sha256", "consent_sha256", "capabilities_sha256"]
)
def test_digest_scope_substitution(ctx, field):
    signed, _, verify = ctx
    verify["expected_scope"] = replace(verify["expected_scope"], **{field: "e" * 64})
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(signed, **verify)


def test_provider_and_signing_key_substitution(ctx):
    signed, _, verify = ctx
    for updated in [
        dict(expected_scope=replace(verify["expected_scope"], provider="native_wacom_stu")),
        dict(expected_key_id="key-2"),
        dict(pinned_key=Ed25519PrivateKey.generate().public_key()),
    ]:
        with pytest.raises(OfflineTicketError):
            verify_offline_ticket(signed, **(verify | updated))


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", "docusign"),
        ("provider", []),
        ("tenant_id", UUID(int=0)),
        ("device_id", "device"),
        ("policy_sha256", "F" * 64),
        ("consent_sha256", "a" * 63),
    ],
)
def test_invalid_scope(ctx, field, value):
    with pytest.raises(OfflineTicketError):
        replace(ctx[1]["scope"], **{field: value})


@pytest.mark.parametrize("ttl", [True, 0, -1, 3601, 1.0, "3600", None])
def test_invalid_ttl(ctx, ttl):
    with pytest.raises(OfflineTicketError):
        issue_offline_ticket(**ctx[1], ttl_seconds=ttl)


@pytest.mark.parametrize(
    "instant",
    [
        NOW - timedelta(microseconds=1),
        NOW + timedelta(hours=1),
        NOW + timedelta(hours=2),
        NOW.replace(tzinfo=None),
    ],
)
def test_server_clock_boundary(ctx, instant):
    signed, _, verify = ctx
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(signed, **(verify | {"now": instant}))


def test_shortened_request_deadline_and_timezone(ctx):
    _, issue, verify = ctx
    deadline = NOW + timedelta(minutes=5)
    signed = issue_offline_ticket(**(issue | {"request_expires_at": deadline}))
    last = (deadline - timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=3)))
    ticket = verify_offline_ticket(
        signed, **(verify | {"now": last, "request_expires_at": deadline})
    )
    assert ticket.expires_at == deadline
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(
            signed, **(verify | {"request_expires_at": deadline - timedelta(seconds=1)})
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("payload", b""),
        ("payload", b"a" * (MAX_TICKET_BYTES + 1)),
        ("payload", b"[]"),
        ("signature", bytes(64)),
        ("signature", b"x" * 63),
        ("signature", None),
    ],
)
def test_malformed_or_tampered_ticket(ctx, field, value):
    signed, _, verify = ctx
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(replace(signed, **{field: value}), **verify)


@pytest.mark.parametrize(
    "mutation", ["whitespace", "uppercase_uuid", "nested", "object", "extra", "invalid_time"]
)
def test_even_valid_signature_requires_canonical_claims(ctx, mutation):
    signed, issue, verify = ctx
    values = json.loads(signed.payload)
    if mutation == "whitespace":
        payload = signed.payload + b" "
    else:
        if mutation == "uppercase_uuid":
            values[0] = values[0].upper()
        elif mutation == "nested":
            values[0] = [values[0]]
        elif mutation == "object":
            values = {"ticket": values}
        elif mutation == "extra":
            values.append("extra")
        else:
            values[12] = "not a date"
        payload = json.dumps(values, separators=(",", ":")).encode()
    crafted = SignedOfflineTicket(
        payload, issue["signing_key"].sign(b"titansign-offline-ticket-v1\x00" + payload)
    )
    with pytest.raises(OfflineTicketError):
        verify_offline_ticket(crafted, **verify)


def test_real_aes_gcm_roundtrip_and_random_nonce(ctx):
    signed = ctx[0]
    data = b"synthetic capture: no personal or biometric data"
    a = encrypt_capture(signed_ticket=signed, key=KEY, capture_bytes=data)
    b = encrypt_capture(signed_ticket=signed, key=KEY, capture_bytes=data)
    assert a.nonce != b.nonce and a.ciphertext != b.ciphertext
    assert data not in a.ciphertext
    assert decrypt_capture(signed_ticket=signed, key=KEY, envelope=a) == data
    assert a.ciphertext.hex() not in repr(a)


@pytest.mark.parametrize("field", ["nonce", "ciphertext"])
def test_authenticated_envelope_tampering(ctx, field):
    signed = ctx[0]
    envelope = encrypt_capture(signed_ticket=signed, key=KEY, capture_bytes=b"capture")
    old = getattr(envelope, field)
    bad = replace(envelope, **{field: bytes([old[0] ^ 1]) + old[1:]})
    with pytest.raises(OfflineTicketError):
        decrypt_capture(signed_ticket=signed, key=KEY, envelope=bad)


def test_ciphertext_cannot_move_to_other_ticket_or_key(ctx):
    signed, issue, _ = ctx
    envelope = encrypt_capture(signed_ticket=signed, key=KEY, capture_bytes=b"capture")
    other = issue_offline_ticket(**(issue | {"ticket_id": uuid4()}))
    for ticket, key in [(other, KEY), (signed, b"z" * 32)]:
        with pytest.raises(OfflineTicketError):
            decrypt_capture(signed_ticket=ticket, key=key, envelope=envelope)


@pytest.mark.parametrize("key", [b"x" * 16, b"x" * 31, b"x" * 33, "x" * 32, None])
def test_reject_invalid_key(ctx, key):
    with pytest.raises(OfflineTicketError):
        encrypt_capture(signed_ticket=ctx[0], key=key, capture_bytes=b"capture")


@pytest.mark.parametrize(
    "payload", [b"", None, "capture", bytearray(b"capture"), b"x" * (MAX_CAPTURE_BYTES + 1)]
)
def test_reject_invalid_capture(ctx, payload):
    with pytest.raises(OfflineTicketError):
        encrypt_capture(signed_ticket=ctx[0], key=KEY, capture_bytes=payload)


@pytest.mark.parametrize(
    "envelope",
    [
        EncryptedCapture(b"x" * 11, b"x" * 17),
        EncryptedCapture(b"x" * 12, b"x" * 16),
        EncryptedCapture(b"x" * 12, None),
        None,
    ],
)
def test_reject_invalid_envelope(ctx, envelope):
    with pytest.raises(OfflineTicketError):
        decrypt_capture(signed_ticket=ctx[0], key=KEY, envelope=envelope)

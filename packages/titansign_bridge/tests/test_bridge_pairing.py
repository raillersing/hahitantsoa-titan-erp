import concurrent.futures
import json
import threading
from uuid import uuid4

import pytest
from bridge_pairing import (
    MAX_TICKET_BYTES,
    MAX_TTL_SECONDS,
    SIGNING_PREFIX,
    VERSION,
    PairingGate,
    PairingRejected,
    canonical_ticket,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ORIGIN = "https://erp.example.invalid"
HOST = "127.0.0.1:8765"


class Clock:
    wall = 1000
    mono = 50


@pytest.fixture
def harness():
    clock = Clock()
    signer = Ed25519PrivateKey.generate()
    gate = PairingGate(
        origin=ORIGIN,
        listen_ip="127.0.0.1",
        port=8765,
        device_ref="fixture-device",
        public_key=signer.public_key(),
        wall_clock=lambda: clock.wall,
        monotonic_clock=lambda: clock.mono,
    )
    payload = dict(
        version=VERSION,
        bridge_id=gate.bridge_id,
        origin=ORIGIN,
        host=HOST,
        session_id=str(uuid4()),
        tenant_id="ergon-fixture",
        request_id="request-1",
        revision_id="revision-1",
        participant_id="participant-1",
        provider="native_wacom_stu",
        device_ref="fixture-device",
        capabilities_sha256="a" * 64,
        document_sha256="b" * 64,
        issued_at=1000,
        expires_at=1060,
    )
    context = dict(
        method="POST",
        headers=[("Origin", ORIGIN), ("Host", HOST)],
        local_ip="127.0.0.1",
        peer_ip="127.0.0.1",
    )
    return gate, signer, clock, payload, context


def stage(harness, *, payload=None, context=None, ticket=None, signature=None):
    gate, signer, _, original, transport = harness
    if ticket is None:
        ticket = canonical_ticket(original if payload is None else payload)
    if signature is None:
        signature = signer.sign(SIGNING_PREFIX + ticket)
    return gate.stage(ticket, signature, **(transport if context is None else context))


def test_exact_signed_scope_and_explicit_local_approval(harness):
    gate, _, _, payload, _ = harness
    digest = stage(harness)
    assert gate.active_scope() is None
    pending = gate.pending_scope()
    assert pending.document_sha256 == payload["document_sha256"]
    assert pending.session_id == payload["session_id"]
    assert pending.tenant_id == payload["tenant_id"]
    assert pending.request_id == payload["request_id"]
    assert pending.revision_id == payload["revision_id"]
    assert pending.participant_id == payload["participant_id"]
    assert pending.provider == payload["provider"]
    assert pending.capabilities_sha256 == payload["capabilities_sha256"]
    assert pending.device_ref == payload["device_ref"]
    assert gate.approve(digest) == pending == gate.active_scope()
    assert gate.pending_scope() is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("origin", "https://evil.example.invalid"),
        ("host", "evil.example.invalid:8765"),
        ("bridge_id", str(uuid4())),
        ("device_ref", "other"),
        ("provider", "other"),
        ("provider", "native_web"),
        ("provider", "wacom_commercial"),
        ("version", "v2"),
        ("session_id", "00000000-0000-0000-0000-000000000000"),
        ("session_id", "not-uuid"),
        ("tenant_id", ""),
        ("request_id", "with space"),
        ("revision_id", 1),
        ("participant_id", "a" * 129),
        ("document_sha256", "B" * 64),
        ("capabilities_sha256", "z" * 64),
        ("issued_at", True),
        ("issued_at", 1001),
        ("expires_at", 1000),
        ("expires_at", 1000 + MAX_TTL_SECONDS + 1),
        ("expires_at", 1060.0),
    ],
)
def test_even_signed_invalid_ticket_rejected(harness, field, value):
    gate, _, _, payload, _ = harness
    with pytest.raises(PairingRejected, match="^bridge_pairing_rejected$"):
        stage(harness, payload={**payload, field: value})
    assert gate.pending_scope() is None
    assert gate.active_scope() is None


@pytest.mark.parametrize(
    "mutation",
    [
        {"method": "GET"},
        {"local_ip": "0.0.0.0"},
        {"peer_ip": "192.168.1.9"},
        {"peer_ip": "::ffff:127.0.0.1"},
        {"headers": [("Host", HOST)]},
        {"headers": [("Origin", ORIGIN)]},
        {"headers": [("Origin", "null"), ("Host", HOST)]},
        {"headers": [("Origin", ORIGIN + "/"), ("Host", HOST)]},
        {"headers": [("Origin", ORIGIN + ".evil.invalid"), ("Host", HOST)]},
        {"headers": [("Origin", ORIGIN), ("Host", "localhost:8765")]},
        {"headers": [("Origin", ORIGIN), ("Host", "rebind.invalid:8765")]},
        {"headers": [("Origin", ORIGIN), ("Host", "127.0.0.1:8766")]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("origin", ORIGIN)]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("host", HOST)]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("Forwarded", "for=127.0.0.1")]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("X-Forwarded-For", "127.0.0.1")]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("Via", "proxy")]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("X", "a" * 8192)]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("X", "\r\nfoo")]},
        {"headers": [("Origin", ORIGIN), ("Host", HOST)] + [("X", "1")] * 64},
        {"headers": [("Origin", ORIGIN), ("Host", HOST), ("X",)]},
    ],
)
def test_origin_host_loopback_and_proxy_denials(harness, mutation):
    gate, _, _, _, context = harness
    with pytest.raises(PairingRejected):
        stage(harness, context={**context, **mutation})
    assert gate.pending_scope() is None


@pytest.mark.parametrize(
    "case",
    [
        "wrong-key",
        "wrong-domain",
        "tamper",
        "short-signature",
        "oversize",
        "duplicate-key",
        "extra-key",
        "missing-key",
        "pretty-json",
        "nan",
        "array",
        "invalid-ascii",
    ],
)
def test_wire_and_signature_denials(harness, case):
    _, signer, _, payload, _ = harness
    ticket = canonical_ticket(payload)
    signature = None
    if case == "wrong-key":
        signature = Ed25519PrivateKey.generate().sign(SIGNING_PREFIX + ticket)
    elif case == "wrong-domain":
        signature = signer.sign(ticket)
    elif case == "tamper":
        signature = signer.sign(SIGNING_PREFIX + ticket)
        ticket = canonical_ticket({**payload, "document_sha256": "c" * 64})
    elif case == "short-signature":
        signature = b"x" * 63
    elif case == "oversize":
        ticket = b"x" * (MAX_TICKET_BYTES + 1)
    elif case == "duplicate-key":
        ticket = ticket[:-1] + b',"version":"titansign-bridge-pairing-v1"}'
    elif case == "extra-key":
        ticket = canonical_ticket({**payload, "pressure": 0.7})
    elif case == "missing-key":
        ticket = canonical_ticket({k: v for k, v in payload.items() if k != "origin"})
    elif case == "pretty-json":
        ticket = json.dumps(payload).encode()
    elif case == "nan":
        ticket = ticket.replace(b'"issued_at":1000', b'"issued_at":NaN')
    elif case == "array":
        ticket = b"[]"
    elif case == "invalid-ascii":
        ticket = b"\xff"
    with pytest.raises(PairingRejected):
        stage(harness, ticket=ticket, signature=signature)


def test_no_approval_without_exact_reviewed_digest(harness):
    gate, _, _, _, _ = harness
    with pytest.raises(PairingRejected):
        gate.approve("a" * 64)
    digest = stage(harness)
    with pytest.raises(PairingRejected):
        gate.approve("a" * 64)
    assert gate.active_scope() is None
    assert gate.approve(digest) is not None
    with pytest.raises(PairingRejected):
        gate.approve(digest)


@pytest.mark.parametrize("state", ["pending", "paired"])
@pytest.mark.parametrize("clock_name", ["wall", "mono"])
def test_expiration_is_terminal_even_after_clock_rollback(harness, state, clock_name):
    gate, _, clock, _, _ = harness
    digest = stage(harness)
    if state == "paired":
        gate.approve(digest)
    if clock_name == "wall":
        clock.wall = 1060
    else:
        clock.mono = 110
        clock.wall = 900  # wall clock rolled back, monotonic deadline still applies
    assert gate.active_scope() is None
    assert gate.pending_scope() is None
    clock.wall, clock.mono = 1000, 50
    with pytest.raises(PairingRejected):
        stage(harness)
    with pytest.raises(PairingRejected):
        gate.approve(digest)


def test_expired_at_initial_stage(harness):
    _, _, clock, _, _ = harness
    clock.wall = 1060
    with pytest.raises(PairingRejected):
        stage(harness)


@pytest.mark.parametrize("state", ["new", "pending", "paired"])
def test_cancel_disconnect_close_terminal(harness, state):
    gate, _, _, _, _ = harness
    if state != "new":
        digest = stage(harness)
        if state == "paired":
            gate.approve(digest)
    gate.close()
    gate.close()
    assert gate.pending_scope() is None
    assert gate.active_scope() is None
    with pytest.raises(PairingRejected):
        stage(harness)


def test_concurrent_replay_single_winner(harness):
    gate, _, _, _, _ = harness
    start = threading.Barrier(8)

    def try_stage():
        start.wait(timeout=5)
        try:
            return stage(harness)
        except PairingRejected:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: try_stage(), range(8)))
    accepted = [r for r in results if r is not None]
    assert len(accepted) == 1
    assert gate.approve(accepted[0]) is not None
    with pytest.raises(PairingRejected):
        stage(harness)


def test_ticket_cannot_replay_in_new_instance(harness):
    gate, signer, clock, payload, context = harness
    other = PairingGate(
        origin=ORIGIN,
        listen_ip="127.0.0.1",
        port=8765,
        device_ref="fixture-device",
        public_key=signer.public_key(),
        wall_clock=lambda: clock.wall,
        monotonic_clock=lambda: clock.mono,
    )
    assert gate.bridge_id != other.bridge_id
    with pytest.raises(PairingRejected):
        stage((other, signer, clock, payload, context))


@pytest.mark.parametrize(
    "origin,ip,port",
    [
        ("http://erp.example.invalid", "127.0.0.1", 8765),
        (ORIGIN + "/", "127.0.0.1", 8765),
        (ORIGIN + ":443", "127.0.0.1", 8765),
        (ORIGIN + ":65536", "127.0.0.1", 8765),
        (ORIGIN, "0.0.0.0", 8765),
        ("https://-erp.example.invalid", "127.0.0.1", 8765),
        ("https://erp..example.invalid", "127.0.0.1", 8765),
        (ORIGIN, "::", 8765),
        (ORIGIN, "localhost", 8765),
        (ORIGIN, "127.0.0.1", 0),
    ],
)
def test_invalid_configuration(origin, ip, port):
    with pytest.raises(PairingRejected):
        PairingGate(
            origin=origin,
            listen_ip=ip,
            port=port,
            device_ref="fixture-device",
            public_key=Ed25519PrivateKey.generate().public_key(),
        )


def test_ipv6_exact_loopback(harness):
    _, signer, clock, payload, _ = harness
    gate = PairingGate(
        origin=ORIGIN,
        listen_ip="::1",
        port=8765,
        device_ref="fixture-device",
        public_key=signer.public_key(),
        wall_clock=lambda: clock.wall,
        monotonic_clock=lambda: clock.mono,
    )
    payload = {**payload, "bridge_id": gate.bridge_id, "host": "[::1]:8765"}
    context = dict(
        method="POST",
        headers=[("origin", ORIGIN), ("host", "[::1]:8765")],
        local_ip="::1",
        peer_ip="::1",
    )
    digest = stage((gate, signer, clock, payload, context))
    assert gate.approve(digest).session_id == payload["session_id"]


@pytest.mark.parametrize("clock_name", ["wall", "mono"])
@pytest.mark.parametrize("bad_clock", [float("nan"), float("inf"), -float("inf")])
def test_invalid_clock_refuses_stage_and_closes_active_pairing(harness, clock_name, bad_clock):
    gate, _, clock, _, _ = harness
    previous = getattr(clock, clock_name)
    setattr(clock, clock_name, bad_clock)
    with pytest.raises(PairingRejected):
        stage(harness)
    setattr(clock, clock_name, previous)
    gate.approve(stage(harness))
    setattr(clock, clock_name, bad_clock)
    assert gate.active_scope() is None
    setattr(clock, clock_name, previous)
    assert gate.active_scope() is None

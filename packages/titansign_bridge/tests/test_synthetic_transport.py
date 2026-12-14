"""Tests for TS-014 synthetic loopback bridge transport & disabled physical hardware guard."""

from uuid import uuid4

import pytest
from bridge_pairing import (
    SIGNING_PREFIX,
    VERSION,
    PairingGate,
    PairingRejected,
    canonical_ticket,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from synthetic_transport import (
    BridgeDeviceError,
    DisabledPhysicalWacomAdapter,
    LoopbackHttpRequest,
    SyntheticLoopbackBridgeTransport,
    SyntheticWacomDeviceAdapter,
)

ORIGIN = "https://erp.example.invalid"


def _make_ticket(gate: PairingGate, signer: Ed25519PrivateKey) -> tuple[bytes, bytes]:
    payload = {
        "version": VERSION,
        "bridge_id": gate.bridge_id,
        "origin": ORIGIN,
        "host": "127.0.0.1:8765",
        "session_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "request_id": str(uuid4()),
        "revision_id": str(uuid4()),
        "participant_id": str(uuid4()),
        "provider": "native_wacom_stu",
        "capabilities_sha256": "a" * 64,
        "document_sha256": "b" * 64,
        "device_ref": "synthetic-stu-01",
        "issued_at": 1000,
        "expires_at": 1060,
    }
    raw = canonical_ticket(payload)
    return raw, signer.sign(SIGNING_PREFIX + raw)


def _make_gate(signer: Ed25519PrivateKey) -> PairingGate:
    return PairingGate(
        origin=ORIGIN,
        listen_ip="127.0.0.1",
        port=8765,
        device_ref="synthetic-stu-01",
        public_key=signer.public_key(),
        wall_clock=lambda: 1010,
        monotonic_clock=lambda: 10.0,
    )


def test_synthetic_loopback_pair_and_approve_nominal():
    signer = Ed25519PrivateKey.generate()
    gate = _make_gate(signer)
    device = SyntheticWacomDeviceAdapter()
    transport = SyntheticLoopbackBridgeTransport(gate=gate, device=device)
    raw, sig = _make_ticket(gate, signer)

    resp = transport.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/pair",
            headers=(("origin", ORIGIN), ("host", "127.0.0.1:8765")),
            body=raw,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig,
    )
    assert resp.status == 202 and resp.code == "pairing_staged" and resp.ticket_digest is not None

    scope = transport.approve_local(resp.ticket_digest)
    assert scope.device_ref == "synthetic-stu-01"
    assert gate.active_scope() == scope


def test_physical_wacom_adapter_is_fail_closed_disabled():
    signer = Ed25519PrivateKey.generate()
    gate = _make_gate(signer)
    physical = DisabledPhysicalWacomAdapter()
    transport = SyntheticLoopbackBridgeTransport(gate=gate, device=physical)
    raw, sig = _make_ticket(gate, signer)

    resp = transport.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/pair",
            headers=(("origin", ORIGIN), ("host", "127.0.0.1:8765")),
            body=raw,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig,
    )
    assert resp.status == 503 and resp.code == "physical_hardware_disabled"
    with pytest.raises(BridgeDeviceError, match="physical_hardware_disabled"):
        transport.approve_local("0" * 64)


def test_disconnect_and_permission_refusal_close_gate_without_fallback():
    signer = Ed25519PrivateKey.generate()
    gate = _make_gate(signer)
    device = SyntheticWacomDeviceAdapter(permission_granted=False)
    transport = SyntheticLoopbackBridgeTransport(gate=gate, device=device)
    raw, sig = _make_ticket(gate, signer)

    resp = transport.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/pair",
            headers=(("origin", ORIGIN), ("host", "127.0.0.1:8765")),
            body=raw,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig,
    )
    assert resp.status == 503 and resp.code == "device_permission_denied"

    # Active gate closes permanently on device disconnect.
    gate2 = _make_gate(signer)
    device2 = SyntheticWacomDeviceAdapter()
    transport2 = SyntheticLoopbackBridgeTransport(gate=gate2, device=device2)
    raw2, sig2 = _make_ticket(gate2, signer)
    staged = transport2.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/pair",
            headers=(("origin", ORIGIN), ("host", "127.0.0.1:8765")),
            body=raw2,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig2,
    )
    assert staged.status == 202 and staged.ticket_digest is not None
    transport2.handle_device_disconnect()
    with pytest.raises(BridgeDeviceError, match="device_disconnected"):
        transport2.approve_local(staged.ticket_digest)
    with pytest.raises(PairingRejected):
        gate2.approve(staged.ticket_digest)


def test_wrong_origin_or_route_is_rejected():
    signer = Ed25519PrivateKey.generate()
    gate = _make_gate(signer)
    transport = SyntheticLoopbackBridgeTransport(gate=gate, device=SyntheticWacomDeviceAdapter())
    raw, sig = _make_ticket(gate, signer)

    r_404 = transport.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/unknown",
            headers=(("origin", ORIGIN), ("host", "127.0.0.1:8765")),
            body=raw,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig,
    )
    assert r_404.status == 404

    r_403 = transport.handle_pair_request(
        LoopbackHttpRequest(
            method="POST",
            path="/v1/pair",
            headers=(("origin", "https://evil.example.invalid"), ("host", "127.0.0.1:8765")),
            body=raw,
            local_ip="127.0.0.1",
            peer_ip="127.0.0.1",
        ),
        signature=sig,
    )
    assert r_403.status == 403 and r_403.code == "pairing_rejected"

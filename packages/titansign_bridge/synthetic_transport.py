"""TS-014 synthetic loopback transport and hardware interface boundary (OFF for real devices).

Provides an in-process / loopback-only synthetic transport adapter over `PairingGate`
and an explicit hardware interface contract. Physical Wacom STU USB/HID drivers,
OS installers, vendor SDKs, and commercial providers remain explicitly DISABLED.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from bridge_pairing import PairingGate, PairingRejected, PairingScope


class BridgeDeviceError(RuntimeError):
    """Raised when a bridge device operation is refused, disconnected, or disabled."""


class DeviceConnectionState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTED_SYNTHETIC = "connected_synthetic"
    PERMISSION_DENIED = "permission_denied"
    HARDWARE_DISABLED = "hardware_disabled"


@dataclass(frozen=True, slots=True)
class LoopbackHttpRequest:
    method: str
    path: str
    headers: tuple[tuple[str, str], ...]
    body: bytes
    local_ip: str
    peer_ip: str


@dataclass(frozen=True, slots=True)
class LoopbackHttpResponse:
    status: int
    code: str
    ticket_digest: str | None = None


class HardwareDeviceAdapter(Protocol):
    """Minimal hardware interface contract; physical Wacom STU drivers stay disabled."""

    @property
    def is_synthetic(self) -> bool: ...

    @property
    def state(self) -> DeviceConnectionState: ...

    def ensure_ready(self) -> None: ...

    def disconnect(self) -> None: ...


class DisabledPhysicalWacomAdapter:
    """Explicit fail-closed placeholder ensuring unqualified physical hardware stays OFF."""

    is_synthetic = False
    state = DeviceConnectionState.HARDWARE_DISABLED

    def ensure_ready(self) -> None:
        raise BridgeDeviceError("physical_wacom_hardware_disabled_unqualified")

    def disconnect(self) -> None:
        return None


class SyntheticWacomDeviceAdapter:
    """Deterministic synthetic device adapter for qualification without physical hardware."""

    is_synthetic = True

    def __init__(self, *, permission_granted: bool = True, connected: bool = True) -> None:
        self._permission_granted = permission_granted
        self._connected = connected

    @property
    def state(self) -> DeviceConnectionState:
        if not self._permission_granted:
            return DeviceConnectionState.PERMISSION_DENIED
        if not self._connected:
            return DeviceConnectionState.DISCONNECTED
        return DeviceConnectionState.CONNECTED_SYNTHETIC

    def ensure_ready(self) -> None:
        if not self._permission_granted:
            raise BridgeDeviceError("device_permission_denied")
        if not self._connected:
            raise BridgeDeviceError("device_disconnected")

    def revoke_permission(self) -> None:
        self._permission_granted = False

    def disconnect(self) -> None:
        self._connected = False


class SyntheticLoopbackBridgeTransport:
    """Bound synthetic loopback HTTP handler wrapping `PairingGate` + `HardwareDeviceAdapter`.

    Enforces:
    - Exact endpoint `/v1/pair` and strict `PairingGate` verification (Ed25519,
      origin/host/loopback, anti-replay, TTL, body-size ceiling).
    - Physical hardware adapters rejected fail-closed (`hardware_disabled`).
    - Device disconnect or permission revocation closes the active `PairingGate`
      immediately with zero silent fallback to another provider.
    """

    def __init__(self, *, gate: PairingGate, device: HardwareDeviceAdapter) -> None:
        self._gate = gate
        self._device = device

    def handle_pair_request(
        self,
        request: LoopbackHttpRequest,
        *,
        signature: bytes,
    ) -> LoopbackHttpResponse:
        if request.path != "/v1/pair":
            return LoopbackHttpResponse(status=404, code="bridge_route_not_found")
        if not self._device.is_synthetic:
            self._gate.close()
            return LoopbackHttpResponse(status=503, code="physical_hardware_disabled")
        try:
            self._device.ensure_ready()
        except BridgeDeviceError as exc:
            self._gate.close()
            return LoopbackHttpResponse(status=503, code=str(exc))

        try:
            digest = self._gate.stage(
                request.body,
                signature,
                method=request.method,
                headers=list(request.headers),
                local_ip=request.local_ip,
                peer_ip=request.peer_ip,
            )
        except PairingRejected:
            return LoopbackHttpResponse(status=403, code="pairing_rejected")
        return LoopbackHttpResponse(status=202, code="pairing_staged", ticket_digest=digest)

    def approve_local(self, ticket_digest: str) -> PairingScope:
        if not self._device.is_synthetic:
            self._gate.close()
            raise BridgeDeviceError("physical_hardware_disabled")
        try:
            self._device.ensure_ready()
        except BridgeDeviceError:
            self._gate.close()
            raise
        return self._gate.approve(ticket_digest)

    def handle_device_disconnect(self) -> None:
        self._device.disconnect()
        self._gate.close()

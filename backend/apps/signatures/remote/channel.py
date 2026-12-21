"""Isolated remote delivery channel abstraction (LOT G — simulated only, zero real SMTP/SMS)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SimulatedDeliveryRecord:
    """In-memory / test receipt for an isolated simulated notification (no external I/O)."""

    kind: str  # "invitation_link" | "otp_code"
    tenant_id: UUID
    invitation_id: UUID
    masked_recipient: str
    channel_name: str
    dispatched_at_iso: str
    # Sensitive payload kept strictly in memory for test/local reception simulation only.
    payload_preview: str


class RemoteChannel(Protocol):
    """Pluggable remote delivery interface; live SMTP/SMS providers remain locked OFF."""

    channel_name: str

    def send_invitation_link(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        masked_recipient: str,
        signing_url: str,
        expires_at_iso: str,
    ) -> SimulatedDeliveryRecord: ...

    def send_otp_code(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        masked_recipient: str,
        otp_code: str,
        expires_at_iso: str,
    ) -> SimulatedDeliveryRecord: ...


def mask_recipient_contact(raw: str) -> str:
    """Mask email or phone so logs/API never leak full personal contact details."""
    clean = " ".join((raw or "").split()).strip()
    if not clean:
        return "destinataire-masque"
    if "@" in clean:
        local, domain = clean.split("@", 1)
        head = local[:2] if len(local) >= 2 else local[:1]
        return f"{head}***@{domain}"
    if len(clean) >= 6:
        return f"{clean[:3]}***{clean[-2:]}"
    return "***"


class SimulatedRemoteChannel:
    """Deterministic local/reception channel that NEVER opens sockets, SMTP, or SMS APIs."""

    channel_name = "simulated_isolated"

    def __init__(self) -> None:
        self.deliveries: list[SimulatedDeliveryRecord] = []

    def send_invitation_link(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        masked_recipient: str,
        signing_url: str,
        expires_at_iso: str,
    ) -> SimulatedDeliveryRecord:
        rec = SimulatedDeliveryRecord(
            kind="invitation_link",
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            masked_recipient=mask_recipient_contact(masked_recipient),
            channel_name=self.channel_name,
            dispatched_at_iso=datetime.now(UTC).isoformat(),
            payload_preview=f"URL de signature isolée (expire {expires_at_iso})",
        )
        self.deliveries.append(rec)
        return rec

    def send_otp_code(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        masked_recipient: str,
        otp_code: str,
        expires_at_iso: str,
    ) -> SimulatedDeliveryRecord:
        rec = SimulatedDeliveryRecord(
            kind="otp_code",
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            masked_recipient=mask_recipient_contact(masked_recipient),
            channel_name=self.channel_name,
            dispatched_at_iso=datetime.now(UTC).isoformat(),
            payload_preview=f"Code OTP simulé généré (expire {expires_at_iso})",
        )
        self.deliveries.append(rec)
        return rec

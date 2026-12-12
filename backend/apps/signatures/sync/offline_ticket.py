"""TS-025 signed capture preauthorization, not a signature or acceptance.

A trusted server issues tickets after checking Core state, identity, enrollment,
consent and policy. Only a pinned Ed25519 public key may verify a ticket. At
upload, the server must recheck current state with its own clock under Core
locks, consume the ticket once atomically with evidence staging, and revalidate
capture. Device timestamps cannot establish a trusted signing time. No local
capture or ticket may confirm an ERP reservation or final signature.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

MAX_TTL_SECONDS = 3600
MAX_TICKET_BYTES = 4096
_HEX = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
_PROVIDERS = frozenset({"native_web", "native_wacom_stu"})
_ERROR = "offline_ticket_unavailable"
_DOMAIN = b"titansign-offline-ticket-v1\x00"


class OfflineTicketError(ValueError):
    pass


def _utc(value):
    try:
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError
        return value.astimezone(UTC)
    except OverflowError, ValueError, TypeError:
        raise OfflineTicketError(_ERROR) from None


def _uuid(value):
    return isinstance(value, UUID) and bool(value.int)


@dataclass(frozen=True, slots=True)
class OfflineScope:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    participant_id: UUID
    device_id: UUID
    provider: str
    document_sha256: str
    policy_sha256: str
    consent_sha256: str
    capabilities_sha256: str

    def __post_init__(self):
        if (
            not all(
                _uuid(v)
                for v in (
                    self.tenant_id,
                    self.request_id,
                    self.revision_id,
                    self.participant_id,
                    self.device_id,
                )
            )
            or type(self.provider) is not str
            or self.provider not in _PROVIDERS
            or not all(
                type(v) is str and _HEX.fullmatch(v)
                for v in (
                    self.document_sha256,
                    self.policy_sha256,
                    self.consent_sha256,
                    self.capabilities_sha256,
                )
            )
        ):
            raise OfflineTicketError(_ERROR)


@dataclass(frozen=True, slots=True)
class OfflineTicket:
    ticket_id: UUID
    scope: OfflineScope
    key_id: str
    issued_at: datetime
    expires_at: datetime

    def __post_init__(self):
        if (
            not _uuid(self.ticket_id)
            or type(self.scope) is not OfflineScope
            or type(self.key_id) is not str
            or not _KEY.fullmatch(self.key_id)
        ):
            raise OfflineTicketError(_ERROR)
        issued, expires = _utc(self.issued_at), _utc(self.expires_at)
        if not timedelta(0) < expires - issued <= timedelta(seconds=MAX_TTL_SECONDS):
            raise OfflineTicketError(_ERROR)
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)


@dataclass(frozen=True, slots=True)
class SignedOfflineTicket:
    payload: bytes = field(repr=False)
    signature: bytes = field(repr=False)


def _canonical(ticket):
    s = ticket.scope
    return json.dumps(
        [
            str(ticket.ticket_id),
            str(s.tenant_id),
            str(s.request_id),
            str(s.revision_id),
            str(s.participant_id),
            str(s.device_id),
            s.provider,
            s.document_sha256,
            s.policy_sha256,
            s.consent_sha256,
            s.capabilities_sha256,
            ticket.key_id,
            ticket.issued_at.isoformat(timespec="microseconds"),
            ticket.expires_at.isoformat(timespec="microseconds"),
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")


def issue_offline_ticket(
    *, scope, ticket_id, key_id, signing_key, now, request_expires_at, ttl_seconds=MAX_TTL_SECONDS
):
    """Server-only; caller must authorize scope and durably register ticket ID."""
    if (
        type(ttl_seconds) is not int
        or not 0 < ttl_seconds <= MAX_TTL_SECONDS
        or not isinstance(signing_key, Ed25519PrivateKey)
    ):
        raise OfflineTicketError(_ERROR)
    issued, deadline = _utc(now), _utc(request_expires_at)
    if deadline <= issued:
        raise OfflineTicketError(_ERROR)
    expires = issued + min(deadline - issued, timedelta(seconds=ttl_seconds))
    ticket = OfflineTicket(ticket_id, scope, key_id, issued, expires)
    payload = _canonical(ticket)
    return SignedOfflineTicket(payload, signing_key.sign(_DOMAIN + payload))


def verify_offline_ticket(
    signed, *, expected_scope, expected_key_id, pinned_key, now, request_expires_at
):
    """Authenticate canonical claims at a trusted instant; no replay consumption."""
    if (
        type(signed) is not SignedOfflineTicket
        or type(signed.payload) is not bytes
        or not 0 < len(signed.payload) <= MAX_TICKET_BYTES
        or type(signed.signature) is not bytes
        or len(signed.signature) != 64
        or not isinstance(pinned_key, Ed25519PublicKey)
        or type(expected_scope) is not OfflineScope
        or type(expected_key_id) is not str
        or not _KEY.fullmatch(expected_key_id)
    ):
        raise OfflineTicketError(_ERROR)
    try:
        pinned_key.verify(signed.signature, _DOMAIN + signed.payload)
        values = json.loads(signed.payload.decode("ascii"))
        if type(values) is not list or len(values) != 14 or any(type(v) is not str for v in values):
            raise ValueError
        scope = OfflineScope(*(UUID(v) for v in values[1:6]), *values[6:11])
        ticket = OfflineTicket(
            UUID(values[0]),
            scope,
            values[11],
            datetime.fromisoformat(values[12]),
            datetime.fromisoformat(values[13]),
        )
        instant, deadline = _utc(now), _utc(request_expires_at)
        if (
            signed.payload != _canonical(ticket)
            or scope != expected_scope
            or ticket.key_id != expected_key_id
            or not ticket.issued_at <= instant < min(ticket.expires_at, deadline)
            or ticket.expires_at > deadline
        ):
            raise ValueError
        return ticket
    except InvalidSignature, ValueError, TypeError, OverflowError, RecursionError:
        raise OfflineTicketError(_ERROR) from None


def ticket_fingerprint(signed):
    """Bind local ciphertext to exact signed ticket bytes; not verification."""
    if (
        type(signed) is not SignedOfflineTicket
        or type(signed.payload) is not bytes
        or not 0 < len(signed.payload) <= MAX_TICKET_BYTES
        or type(signed.signature) is not bytes
        or len(signed.signature) != 64
    ):
        raise OfflineTicketError(_ERROR)
    return sha256(_DOMAIN + signed.payload + signed.signature).digest()

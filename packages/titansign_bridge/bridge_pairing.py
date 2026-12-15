"""TS-014 isolated pairing gate, NOT an HTTP service or hardware adapter.

The caller is trusted native code. Only a separately authorized server may
sign a ticket. No private key, network listener, or device I/O belongs here.
"""

import hashlib
import json
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import NoReturn
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

VERSION = "titansign-bridge-pairing-v1"
SIGNING_PREFIX = b"titansign-bridge-pairing-v1\x00"
MAX_TICKET_BYTES = 4096
NATIVE_STU_PROVIDER = "native_wacom_stu"  # Existing candidate registry #981.
MAX_HEADERS = 64
MAX_HEADER_CHARS = 8192
MAX_TTL_SECONDS = 120  # Proposed ceiling for the isolated candidate, not ERP policy.
_HEX = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ORIGIN = re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_FIELDS = frozenset(
    {
        "version",
        "bridge_id",
        "origin",
        "host",
        "session_id",
        "tenant_id",
        "request_id",
        "revision_id",
        "participant_id",
        "provider",
        "capabilities_sha256",
        "document_sha256",
        "device_ref",
        "issued_at",
        "expires_at",
    }
)


class PairingRejected(ValueError):
    """Uniform denial; no untrusted content is included in the error."""


def _deny() -> NoReturn:
    raise PairingRejected("bridge_pairing_rejected")


def _uuid(value: object) -> bool:
    try:
        return type(value) is str and UUID(value).int != 0 and str(UUID(value)) == value
    except ValueError, TypeError, AttributeError:
        return False


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _deny()
        result[key] = value
    return result


def _constant(_):
    _deny()


def canonical_ticket(payload: dict) -> bytes:
    """Canonical wire bytes; does not authorize or sign anything."""
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


@dataclass(frozen=True, slots=True)
class PairingScope:
    session_id: str
    tenant_id: str
    request_id: str
    revision_id: str
    participant_id: str
    provider: str
    capabilities_sha256: str
    document_sha256: str
    device_ref: str


class PairingGate:
    """One local pairing attempt, one signed ticket, no reset or reuse.

    Create a fresh instance after explicit local device selection. The ephemeral
    bridge ID must be delivered to the authorized issuer by a future transport.
    `approve` is a native local action, never a browser endpoint. Socket metadata
    and raw headers passed to `stage` must originate from a trusted HTTP adapter.
    A process holding the returned scope is NOT a proof of ERP signature.
    """

    def __init__(
        self,
        *,
        origin,
        listen_ip,
        port,
        device_ref,
        public_key,
        wall_clock=time.time,
        monotonic_clock=time.monotonic,
    ):
        if type(origin) is not str or not _ORIGIN.fullmatch(origin):
            _deny()
        try:
            parsed = urlsplit(origin)
            if (
                not parsed.hostname
                or len(parsed.hostname) > 253
                or any(not _DNS_LABEL.fullmatch(label) for label in parsed.hostname.split("."))
                or (parsed.port is not None and parsed.port == 0)
            ):
                _deny()
            # Browser Origin serializes default HTTPS port without :443.
            if parsed.port == 443 or (
                parsed.port is not None and not origin.endswith(f":{parsed.port}")
            ):
                _deny()
        except ValueError:
            _deny()
        if (
            listen_ip not in ("127.0.0.1", "::1")
            or type(port) is not int
            or not 1 <= port <= 65535
            or type(device_ref) is not str
            or not _IDENTIFIER.fullmatch(device_ref)
            or not isinstance(public_key, Ed25519PublicKey)
        ):
            _deny()
        self._origin = origin
        self._listen_ip = listen_ip
        self._host = f"{listen_ip}:{port}" if listen_ip == "127.0.0.1" else f"[::1]:{port}"
        self._device_ref = device_ref
        self._public_key = public_key
        self._wall = wall_clock
        self._mono = monotonic_clock
        self._bridge_id = str(uuid4())
        self._lock = threading.Lock()
        self._state = "new"
        self._scope = None
        self._digest = None
        self._expires = 0
        self._deadline = 0.0

    @property
    def bridge_id(self) -> str:
        return self._bridge_id

    def _check_transport(self, *, method, headers, local_ip, peer_ip) -> None:
        if method != "POST" or local_ip != self._listen_ip or peer_ip != self._listen_ip:
            _deny()
        if type(headers) not in (list, tuple) or len(headers) > MAX_HEADERS:
            _deny()
        origins, hosts = [], []
        for entry in headers:
            if type(entry) not in (list, tuple) or len(entry) != 2:
                _deny()
            name, value = entry
            if (
                type(name) is not str
                or type(value) is not str
                or not name
                or len(name) + len(value) > MAX_HEADER_CHARS
                or any(c in name or c in value for c in ("\r", "\n", "\x00"))
            ):
                _deny()
            key = name.lower()
            if key in ("forwarded", "via", "proxy-connection") or key.startswith("x-forwarded-"):
                _deny()
            if key == "origin":
                origins.append(value)
            elif key == "host":
                hosts.append(value)
        if origins != [self._origin] or hosts != [self._host]:
            _deny()

    def _close(self) -> None:
        self._state = "closed"
        self._scope = self._digest = None
        self._expires = 0
        self._deadline = 0.0

    def _check_expiry(self) -> None:
        if self._state not in ("pending", "paired"):
            return
        now, mono = self._wall(), self._mono()
        if (
            not math.isfinite(now)
            or not math.isfinite(mono)
            or now >= self._expires
            or mono >= self._deadline
        ):
            self._close()

    def stage(self, ticket: bytes, signature: bytes, *, method, headers, local_ip, peer_ip) -> str:
        """Validate signed ticket and transport. Return digest for local review."""
        self._check_transport(method=method, headers=headers, local_ip=local_ip, peer_ip=peer_ip)
        if (
            type(ticket) is not bytes
            or not 0 < len(ticket) <= MAX_TICKET_BYTES
            or type(signature) is not bytes
            or len(signature) != 64
        ):
            _deny()
        try:
            self._public_key.verify(signature, SIGNING_PREFIX + ticket)
            payload = json.loads(
                ticket.decode("ascii"), object_pairs_hook=_unique, parse_constant=_constant
            )
            if (
                type(payload) is not dict
                or set(payload) != _FIELDS
                or canonical_ticket(payload) != ticket
            ):
                _deny()
        except InvalidSignature, ValueError, TypeError, RecursionError:
            _deny()
        if (
            payload["version"] != VERSION
            or payload["bridge_id"] != self._bridge_id
            or payload["origin"] != self._origin
            or payload["host"] != self._host
            or payload["device_ref"] != self._device_ref
            or payload["provider"] != NATIVE_STU_PROVIDER
            or not _uuid(payload["session_id"])
        ):
            _deny()
        for key in (
            "tenant_id",
            "request_id",
            "revision_id",
            "participant_id",
            "provider",
            "device_ref",
        ):
            if type(payload[key]) is not str or not _IDENTIFIER.fullmatch(payload[key]):
                _deny()
        for key in ("capabilities_sha256", "document_sha256"):
            if type(payload[key]) is not str or not _HEX.fullmatch(payload[key]):
                _deny()
        issued, expires = payload["issued_at"], payload["expires_at"]
        if (
            type(issued) is not int
            or type(expires) is not int
            or not 0 < expires - issued <= MAX_TTL_SECONDS
        ):
            _deny()
        with self._lock:
            now, mono = self._wall(), self._mono()
            self._check_expiry()
            if (
                self._state != "new"
                or not math.isfinite(now)
                or not math.isfinite(mono)
                or not issued <= now < expires
            ):
                _deny()
            self._scope = PairingScope(**{k: payload[k] for k in PairingScope.__dataclass_fields__})
            self._digest = hashlib.sha256(ticket).hexdigest()
            self._expires = expires
            self._deadline = mono + (expires - now)
            self._state = "pending"
            return self._digest

    def pending_scope(self) -> PairingScope | None:
        """For trusted local review UI only, never serialized to the browser."""
        with self._lock:
            self._check_expiry()
            return self._scope if self._state == "pending" else None

    def approve(self, reviewed_digest: str) -> PairingScope:
        """Local approval of the exact staged ticket, single use and atomic."""
        with self._lock:
            self._check_expiry()
            if (
                self._state != "pending"
                or self._scope is None
                or type(reviewed_digest) is not str
                or reviewed_digest != self._digest
            ):
                _deny()
            self._state = "paired"
            return self._scope

    def active_scope(self) -> PairingScope | None:
        with self._lock:
            self._check_expiry()
            return self._scope if self._state == "paired" else None

    def close(self) -> None:
        """Use for cancel, revoke, device disconnect, teardown or transport error."""
        with self._lock:
            self._close()

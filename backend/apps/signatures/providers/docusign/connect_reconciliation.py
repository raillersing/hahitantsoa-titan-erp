"""TS-022 JSON SIM ingress and reconciliation boundary (candidate, no runtime).

Only trusted server configuration may supply keys and existing envelope bindings.
Notifications are wake-up hints, never proof, authorization, or state transitions.
Persist event deduplication and reconciliation generations atomically before ACK;
no network URL from a notification is used. Vendor API access is a separate task.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.signatures.providers.docusign.connect_hmac import authenticate_connect_body

_EVENTS = frozenset(
    {
        "envelope-sent",
        "envelope-delivered",
        "envelope-completed",
        "envelope-declined",
        "envelope-voided",
        "envelope-corrected",
    }
)
_STATUSES = frozenset({"created", "sent", "delivered", "completed", "declined", "voided"})
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CONFIG = re.compile(r"[1-9][0-9]{0,18}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?Z")
_ERROR = "signature_connect_reconciliation_invalid"
_MAX_GENERATION = 2**63 - 1


class ConnectReconciliationError(ValueError):
    """Safe error without notification payload or external identifiers."""


def _uuid(value: object) -> UUID:
    if type(value) is not str or len(value) != 36:
        raise ConnectReconciliationError(_ERROR)
    try:
        result = UUID(value)
    except ValueError:
        raise ConnectReconciliationError(_ERROR) from None
    if not result.int or str(result) != value.lower():
        raise ConnectReconciliationError(_ERROR)
    return result


def _config(value: object) -> str:
    if type(value) is int and 0 < value < 10**19:
        value = str(value)
    if type(value) is not str or not _CONFIG.fullmatch(value):
        raise ConnectReconciliationError(_ERROR)
    return value


def _timestamp(value: object) -> str:
    if type(value) is not str or not _TIMESTAMP.fullmatch(value):
        raise ConnectReconciliationError(_ERROR)
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise ConnectReconciliationError(_ERROR) from None
    # Preserve the vendor's seventh fractional digit. Never order notifications
    # or grant authority using their reported timestamps.
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ConnectReconciliationError(_ERROR)
        result[key] = value
    return result


def _reject_constant(_value):
    raise ConnectReconciliationError(_ERROR)


@dataclass(frozen=True, slots=True)
class EnvelopeBinding:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    document_sha256: str
    account_id: UUID
    envelope_id: UUID
    configuration_id: str
    configuration_version: int


def _validate_binding(binding: EnvelopeBinding) -> None:
    if (
        not isinstance(binding, EnvelopeBinding)
        or any(
            not isinstance(value, UUID) or not value.int
            for value in (
                binding.tenant_id,
                binding.request_id,
                binding.revision_id,
                binding.account_id,
                binding.envelope_id,
            )
        )
        or type(binding.document_sha256) is not str
        or not _DIGEST.fullmatch(binding.document_sha256)
        or type(binding.configuration_id) is not str
        or not _CONFIG.fullmatch(binding.configuration_id)
        or type(binding.configuration_version) is not int
        or not (0 < binding.configuration_version <= _MAX_GENERATION)
    ):
        raise ConnectReconciliationError(_ERROR)


def binding_digest(binding: EnvelopeBinding) -> str:
    _validate_binding(binding)
    fields = [
        "titansign-docusign-envelope-v1",
        str(binding.tenant_id),
        str(binding.request_id),
        str(binding.revision_id),
        binding.document_sha256,
        str(binding.account_id),
        str(binding.envelope_id),
        binding.configuration_id,
        binding.configuration_version,
    ]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class ReconciliationHint:
    binding_sha256: str
    body_sha256: str
    event: str
    generated_at: str


def admit_connect_notice(
    *,
    raw_body: bytes,
    signature_headers: tuple[tuple[str, str], ...],
    trusted_account_keys: tuple[bytes, ...],
    binding: EnvelopeBinding,
) -> ReconciliationHint:
    """Authenticate before parsing; use only a known tenant/account/envelope mapping.

    Configuration is selected independently by the listener. This boundary
    expects an existing mapping, e.g. a per-envelope listener; account-wide
    routing requires an additional authenticated server-side lookup. An authenticated
    message for a different mapping must not enqueue work. Only the allowlisted
    envelope events are accepted; optional summary data is never trusted or saved.
    """
    _validate_binding(binding)
    auth = authenticate_connect_body(
        raw_body=raw_body,
        signature_headers=signature_headers,
        trusted_account_keys=trusted_account_keys,
    )
    try:
        value = json.loads(
            raw_body.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if type(value) is not dict or type(value.get("data")) is not dict:
            raise ConnectReconciliationError(_ERROR)
        event = value["event"]
        if type(event) is not str or event not in _EVENTS or value.get("apiVersion") != "v2.1":
            raise ConnectReconciliationError(_ERROR)
        data = value["data"]
        if (
            _uuid(data["accountId"]) != binding.account_id
            or _uuid(data["envelopeId"]) != binding.envelope_id
            or _config(value["configurationId"]) != binding.configuration_id
        ):
            raise ConnectReconciliationError(_ERROR)
        generated = _timestamp(value["generatedDateTime"])
    except KeyError, TypeError, ValueError, RecursionError:
        raise ConnectReconciliationError(_ERROR) from None
    return ReconciliationHint(binding_digest(binding), auth.body_sha256, event, generated)


@dataclass(frozen=True, slots=True)
class ReconciliationCursor:
    binding_sha256: str
    requested: int = 0
    processed: int = 0


def _validate_cursor(cursor: ReconciliationCursor, digest: str) -> None:
    if (
        not isinstance(cursor, ReconciliationCursor)
        or cursor.binding_sha256 != digest
        or type(cursor.requested) is not int
        or type(cursor.processed) is not int
        or not 0 <= cursor.processed <= cursor.requested <= _MAX_GENERATION
    ):
        raise ConnectReconciliationError(_ERROR)


def request_refresh(
    *,
    binding: EnvelopeBinding,
    cursor: ReconciliationCursor,
    hint: ReconciliationHint,
    already_recorded: bool,
) -> ReconciliationCursor:
    """Caller locks cursor and inserts unique (binding_sha256, body_sha256) receipt.

    The boolean MUST indicate an existing receipt (a conflicting insert) in the
    same transaction; a new insert passes False. ACK only after commit.
    A retry with changed body may trigger an extra refresh, never an extra signature.
    Do not order/drop hints by event type or timestamp.
    """
    digest = binding_digest(binding)
    _validate_cursor(cursor, digest)
    if (
        not isinstance(hint, ReconciliationHint)
        or hint.binding_sha256 != digest
        or type(hint.body_sha256) is not str
        or not _DIGEST.fullmatch(hint.body_sha256)
        or type(hint.event) is not str
        or hint.event not in _EVENTS
        or type(already_recorded) is not bool
    ):
        raise ConnectReconciliationError(_ERROR)
    _timestamp(hint.generated_at)
    if already_recorded:
        return cursor
    if cursor.requested == _MAX_GENERATION:
        raise ConnectReconciliationError(_ERROR)
    return ReconciliationCursor(digest, cursor.requested + 1, cursor.processed)


@dataclass(frozen=True, slots=True)
class AuthoritativeEnvelopeStatus:
    """Only an authorized server API client may construct this observation."""

    binding_sha256: str
    fetched_generation: int
    account_id: UUID
    envelope_id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    cursor: ReconciliationCursor
    disposition: str


def finish_refresh(
    *,
    binding: EnvelopeBinding,
    cursor: ReconciliationCursor,
    fetched_generation: int,
    observation: AuthoritativeEnvelopeStatus,
) -> ReconciliationResult:
    """CAS guard: caller locks cursor, rechecks current binding and authorization.

    A newer hint invalidates an in-flight fetch. The worker fetches again; no
    stale response can acknowledge the new generation. Even completed status
    only requests independent document/evidence verification by TitanSign.
    Persist the disposition (including any downstream verification job) and
    cursor advance together. This function performs no persistence or ACK.
    """
    digest = binding_digest(binding)
    _validate_cursor(cursor, digest)
    if (
        type(fetched_generation) is not int
        or not 0 < fetched_generation <= cursor.requested
        or not isinstance(observation, AuthoritativeEnvelopeStatus)
        or observation.binding_sha256 != digest
        or type(observation.fetched_generation) is not int
        or observation.fetched_generation != fetched_generation
        or observation.account_id != binding.account_id
        or observation.envelope_id != binding.envelope_id
        or type(observation.status) is not str
        or observation.status not in _STATUSES
    ):
        raise ConnectReconciliationError(_ERROR)
    if fetched_generation != cursor.requested or fetched_generation <= cursor.processed:
        return ReconciliationResult(cursor, "stale_refresh")
    disposition = {
        "completed": "verify_evidence_required",
        "declined": "review_declined",
        "voided": "review_voided",
    }.get(observation.status, "awaiting_provider")
    return ReconciliationResult(
        ReconciliationCursor(digest, cursor.requested, fetched_generation), disposition
    )

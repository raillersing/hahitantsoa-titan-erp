"""Draft consent binding; not identity verification or legal authorization."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from apps.signatures.challenge import ChallengeScope
from apps.signatures.idempotency import completion_fingerprint
from apps.signatures.lifecycle import SignatureLifecycleError

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class ConsentAcceptance:
    scope: ChallengeScope
    policy_sha256: str
    version: str
    text_sha256: str
    locale: str
    actor_ref: str
    signer_ref: str
    accepted_at: datetime
    accepted: bool


def consent_fingerprint(
    acceptance: ConsentAcceptance,
    *,
    scope: ChallengeScope,
    policy_sha256: str,
    version: str,
    text_sha256: str,
    locale: str,
    signer_ref: str,
    starts_at: datetime,
    ends_at: datetime,
) -> str:
    """Bind a trusted acceptance to the exact displayed text and capture window.

    The caller must independently authenticate the actor and verify authority,
    policy, displayed text and the server-recorded acceptance timestamp.
    """
    error = "signature_consent_required"
    if not isinstance(acceptance, ConsentAcceptance) or acceptance.accepted is not True:
        raise SignatureLifecycleError(error)
    if not isinstance(scope, ChallengeScope) or acceptance.scope != scope:
        raise SignatureLifecycleError(error)
    if (
        acceptance.policy_sha256 != policy_sha256
        or acceptance.version != version
        or acceptance.text_sha256 != text_sha256
        or acceptance.locale != locale
        or acceptance.signer_ref != signer_ref
    ):
        raise SignatureLifecycleError(error)
    identifiers = (version, locale, acceptance.actor_ref, signer_ref)
    if any(not isinstance(x, str) or not _IDENTIFIER.fullmatch(x) for x in identifiers):
        raise SignatureLifecycleError(error)
    digests = (policy_sha256, text_sha256)
    if any(not isinstance(x, str) or not _DIGEST.fullmatch(x) for x in digests):
        raise SignatureLifecycleError(error)
    try:
        times = (starts_at, acceptance.accepted_at, ends_at)
        if any(not isinstance(x, datetime) or x.utcoffset() is None for x in times):
            raise SignatureLifecycleError(error)
        start, accepted, end = (x.astimezone(UTC) for x in times)
    except (OverflowError, ValueError) as exc:
        raise SignatureLifecycleError(error) from exc
    if not start <= accepted <= end:
        raise SignatureLifecycleError(error)
    payload = json.dumps(
        [
            "titansign-consent-v1",
            policy_sha256,
            version,
            text_sha256,
            locale,
            acceptance.actor_ref,
            signer_ref,
            accepted.isoformat(timespec="microseconds"),
        ],
        separators=(",", ":"),
    )
    return completion_fingerprint(scope, hashlib.sha256(payload.encode("ascii")).hexdigest())

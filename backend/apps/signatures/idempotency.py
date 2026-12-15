"""Draft completion fingerprint; not a replay authorization or storage layer.

The service must independently authenticate and authorize each retry, lock the
scoped idempotency record and enforce uniqueness in the database. Only a
committed success may be returned; a matching digest alone is insufficient.
"""

import hashlib
import json
import re
import secrets
from dataclasses import asdict

from apps.signatures.challenge import ChallengeScope

_HEX_256 = re.compile(r"[0-9a-f]{64}")


def completion_fingerprint(scope: ChallengeScope, submission_sha256: str) -> str:
    """Bind a server-computed canonical submission digest to the exact scope.

    The future submission contract must cover every semantic input, including
    verified evidence, consent, policy and actor. Do not accept a client digest
    as authoritative. Never include the raw challenge or biometric payload.
    """
    if not isinstance(scope, ChallengeScope):
        raise ValueError("signature_idempotency_scope_invalid")
    if not isinstance(submission_sha256, str) or not _HEX_256.fullmatch(submission_sha256):
        raise ValueError("signature_idempotency_submission_invalid")
    fields = asdict(scope)
    fields["session_id"] = str(scope.session_id)
    payload = json.dumps(
        ["titansign-completion-v1", fields, submission_sha256],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def require_matching_completion(stored: str, incoming: str) -> None:
    """Reject malformed fingerprints or conflicting reuse of a scoped key."""
    for digest in (stored, incoming):
        if not isinstance(digest, str) or not _HEX_256.fullmatch(digest):
            raise ValueError("signature_idempotency_fingerprint_invalid")
    if not secrets.compare_digest(stored, incoming):
        raise ValueError("signature_idempotency_conflict")

"""Draft challenge binding for TS-007; not authorization or replay protection.

Only the server may construct the scope and store the digest. The token must
never be logged. Verification must precede atomic single-use consumption.
"""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from uuid import UUID

_HEX_256 = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass(frozen=True, slots=True)
class ChallengeScope:
    session_id: UUID
    tenant_id: str
    request_id: str
    revision_id: str
    participant_id: str
    provider: str
    capabilities_sha256: str
    document_sha256: str

    def __post_init__(self):
        if not isinstance(self.session_id, UUID) or self.session_id.int == 0:
            raise ValueError("signature_challenge_scope_invalid")
        for value in (
            self.tenant_id,
            self.request_id,
            self.revision_id,
            self.participant_id,
            self.provider,
        ):
            if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                raise ValueError("signature_challenge_scope_invalid")
        for value in (self.capabilities_sha256, self.document_sha256):
            if not isinstance(value, str) or not _HEX_256.fullmatch(value):
                raise ValueError("signature_challenge_scope_invalid")


def _digest(scope: ChallengeScope, token: str) -> str:
    binding = json.dumps(
        [
            "titansign-challenge-v1",
            str(scope.session_id),
            scope.tenant_id,
            scope.request_id,
            scope.revision_id,
            scope.participant_id,
            scope.provider,
            scope.capabilities_sha256,
            scope.document_sha256,
            token,
        ],
        separators=(",", ":"),
    )
    return hashlib.sha256(binding.encode("ascii")).hexdigest()


def issue_challenge(scope: ChallengeScope) -> tuple[str, str]:
    """Return a transient 256-bit token and its scope-bound storage digest."""
    if not isinstance(scope, ChallengeScope):
        raise ValueError("signature_challenge_scope_invalid")
    token = secrets.token_hex(32)
    return token, _digest(scope, token)


def verify_challenge(scope: ChallengeScope, token: str, expected_digest: str) -> bool:
    """Verify binding only; caller must recheck state, TTL, rights and consume."""
    if not isinstance(scope, ChallengeScope):
        return False
    if not isinstance(token, str) or not _HEX_256.fullmatch(token):
        return False
    if not isinstance(expected_digest, str) or not _HEX_256.fullmatch(expected_digest):
        return False
    return secrets.compare_digest(_digest(scope, token), expected_digest)

"""TS-023 opaque lookup tokens; no public endpoint, database or authorization.

Store only the digest, with a unique index and server-owned scoped reference.
The resolver must enforce revocation/expiry and authorization, rate limits and
identical unknown/revoked responses. Use private TLS, no token/URL logs or
analytics, no third-party resources or referrers. A lookup is not a PDF proof.
"""

import re
import secrets
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest

from apps.signatures.trust.verification_report import Outcome, VerificationReport

_TOKEN = re.compile(r"[0-9a-f]{64}")
_DOMAIN = b"titansign-public-verify-v1:"


@dataclass(frozen=True, slots=True)
class IssuedLookup:
    token: str = field(repr=False)
    digest: str


def lookup_digest(token: str) -> str:
    """Compute the lookup index from a canonical 256-bit random opaque token."""
    if type(token) is not str or not _TOKEN.fullmatch(token):
        raise ValueError("signature_verify_token_invalid")
    return sha256(_DOMAIN + token.encode("ascii")).hexdigest()


def issue_lookup() -> IssuedLookup:
    token = secrets.token_hex(32)
    return IssuedLookup(token, lookup_digest(token))


def matches_lookup(token: str, stored_digest: str) -> bool:
    if type(stored_digest) is not str or not _TOKEN.fullmatch(stored_digest):
        return False
    try:
        return compare_digest(lookup_digest(token), stored_digest)
    except ValueError:
        return False


def public_result(report: VerificationReport | None) -> dict[str, str]:
    """Only a coarse result, never identifiers, hashes, roles, PDFs or errors.

    Call only after resolving an active authorized lookup and independently
    verifying the uploaded/document bytes; otherwise pass None. Do not infer
    legal validity or identity from the public result.
    """
    if type(report) is VerificationReport and report.outcome is Outcome.ALL_CHECKS_PASSED:
        return {"status": "checks_passed"}
    return {"status": "not_confirmed"}

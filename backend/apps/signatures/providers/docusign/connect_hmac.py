"""TS-022: authentication of raw DocuSign Connect notification bytes only.

Official contract: https://developers.docusign.com/platform/webhooks/connect/validate
The HTTP boundary must preserve original body bytes and every signature header,
including duplicates, cap request bodies BEFORE buffering, enforce HTTPS and
resolve a trusted account-scoped key ring. Never derive keys from payload IDs.
No JSON/XML parser, network, OAuth, replay detection or business transition.
Authentication does not establish envelope status, tenant or signed PDF validity.
"""

import base64
import binascii
import hashlib
import hmac
import re
from dataclasses import dataclass

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_SIGNATURE_HEADERS = 100
# Local operational bounds; not claims about vendor secret-key format.
MAX_ACTIVE_KEYS = 4
_MIN_KEY_BYTES = 32
_MAX_KEY_BYTES = 1024
_HEADER = re.compile(r"x-docusign-signature-([1-9][0-9]{0,2})", re.ASCII | re.IGNORECASE)
_ERROR = "signature_connect_authentication_failed"


class ConnectAuthenticationError(ValueError):
    """Notification cannot be admitted; never include secrets or message content."""


@dataclass(frozen=True, slots=True)
class AuthenticatedConnectBody:
    """Body integrity metadata only; not authorization or replay protection."""

    body_sha256: str
    size_bytes: int


def _parse_signatures(headers: tuple[tuple[str, str], ...]) -> tuple[bytes, ...]:
    # Only signature headers are accepted here. The HTTP adapter must pass all
    # such headers without joining or deduplication. Header order is irrelevant.
    if type(headers) is not tuple or not 1 <= len(headers) <= MAX_SIGNATURE_HEADERS:
        raise ConnectAuthenticationError(_ERROR)
    indices: set[int] = set()
    signatures: list[bytes] = []
    for pair in headers:
        if type(pair) is not tuple or len(pair) != 2:
            raise ConnectAuthenticationError(_ERROR)
        name, value = pair
        if type(name) is not str or len(name) > 64 or type(value) is not str:
            raise ConnectAuthenticationError(_ERROR)
        match = _HEADER.fullmatch(name)
        if match is None or len(value) != 44:
            raise ConnectAuthenticationError(_ERROR)
        index = int(match.group(1))
        if index > MAX_SIGNATURE_HEADERS or index in indices:
            raise ConnectAuthenticationError(_ERROR)
        indices.add(index)
        try:
            digest = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ConnectAuthenticationError(_ERROR) from None
        if len(digest) != 32 or base64.b64encode(digest).decode("ascii") != value:
            raise ConnectAuthenticationError(_ERROR)
        signatures.append(digest)
    return tuple(signatures)


def authenticate_connect_body(
    *,
    raw_body: bytes,
    signature_headers: tuple[tuple[str, str], ...],
    trusted_account_keys: tuple[bytes, ...],
) -> AuthenticatedConnectBody:
    """Require at least one HMAC-SHA256 match, with no header-index/key mapping.

    DocuSign can renumber headers when a key is removed. Compare each configured
    key to every provided signature, without returning the successful key index.
    The key ring must be obtained from authorized server configuration scoped
    to the listener/account. Shared integrator keys require separate authenticated
    account/envelope mapping. A valid HMAC can be replayed: durable deduplication
    and reconciliation are required before any change of state.
    """
    if (
        type(raw_body) is not bytes
        or not 0 < len(raw_body) <= MAX_BODY_BYTES
        or type(trusted_account_keys) is not tuple
        or not 1 <= len(trusted_account_keys) <= MAX_ACTIVE_KEYS
        or any(
            type(key) is not bytes or not _MIN_KEY_BYTES <= len(key) <= _MAX_KEY_BYTES
            for key in trusted_account_keys
        )
        or len(set(trusted_account_keys)) != len(trusted_account_keys)
    ):
        raise ConnectAuthenticationError(_ERROR)
    signatures = _parse_signatures(signature_headers)
    matched = False
    for key in trusted_account_keys:
        expected = hmac.digest(key, raw_body, "sha256")
        for signature in signatures:
            matched |= hmac.compare_digest(expected, signature)
    if not matched:
        raise ConnectAuthenticationError(_ERROR)
    return AuthenticatedConnectBody(hashlib.sha256(raw_body).hexdigest(), len(raw_body))

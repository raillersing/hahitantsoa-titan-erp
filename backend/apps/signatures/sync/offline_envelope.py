"""Authenticated capture envelope; no key storage or filesystem persistence.

Caller supplies a dedicated, securely provisioned per-ticket 256-bit key, never
an invitation token or a password. The trusted device must persist the envelope
atomically and protect the key in OS secure storage. At reconciliation, verify
the ticket and current rights separately before accepting any plaintext.
"""

import secrets
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from apps.signatures.sync.offline_ticket import OfflineTicketError, ticket_fingerprint

MAX_CAPTURE_BYTES = 16 * 1024 * 1024
_ERROR = "offline_capture_unavailable"
_DOMAIN = b"titansign-offline-capture-v1\x00"


@dataclass(frozen=True, slots=True)
class EncryptedCapture:
    nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


def _cipher(key):
    if type(key) is not bytes or len(key) != 32:
        raise OfflineTicketError(_ERROR)
    return AESGCM(key)


def encrypt_capture(*, signed_ticket, key, capture_bytes):
    if type(capture_bytes) is not bytes or not 0 < len(capture_bytes) <= MAX_CAPTURE_BYTES:
        raise OfflineTicketError(_ERROR)
    aad = _DOMAIN + ticket_fingerprint(signed_ticket)
    cipher = _cipher(key)
    nonce = secrets.token_bytes(12)
    return EncryptedCapture(nonce, cipher.encrypt(nonce, capture_bytes, aad))


def decrypt_capture(*, signed_ticket, key, envelope):
    if (
        type(envelope) is not EncryptedCapture
        or type(envelope.nonce) is not bytes
        or len(envelope.nonce) != 12
        or type(envelope.ciphertext) is not bytes
        or not 16 < len(envelope.ciphertext) <= MAX_CAPTURE_BYTES + 16
    ):
        raise OfflineTicketError(_ERROR)
    aad = _DOMAIN + ticket_fingerprint(signed_ticket)
    try:
        return _cipher(key).decrypt(envelope.nonce, envelope.ciphertext, aad)
    except InvalidTag:
        raise OfflineTicketError(_ERROR) from None

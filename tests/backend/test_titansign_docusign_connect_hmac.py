"""TS-022 raw-body authentication; only synthetic keys/messages."""

import base64
import hashlib
import hmac
from dataclasses import asdict

import pytest

from apps.signatures.providers.docusign.connect_hmac import (
    MAX_BODY_BYTES,
    ConnectAuthenticationError,
    authenticate_connect_body,
)

KEY = b"x" * 32
OTHER = b"y" * 32
BODY = '{"event":"synthetic","text":"é"}\r\n'.encode()


def signature(key=KEY, body=BODY):
    return base64.b64encode(hmac.digest(key, body, "sha256")).decode("ascii")


def verify(body=BODY, headers=None, keys=(KEY,)):
    return authenticate_connect_body(
        raw_body=body,
        signature_headers=(("X-DocuSign-Signature-1", signature()),)
        if headers is None
        else headers,
        trusted_account_keys=keys,
    )


def test_valid_raw_body():
    assert asdict(verify()) == {
        "body_sha256": hashlib.sha256(BODY).hexdigest(),
        "size_bytes": len(BODY),
    }


def test_rfc4231_case_6():
    # Independent known-answer vector, RFC 4231 section 4.7, SHA-256.
    body = b"Test Using Larger Than Block-Size Key - Hash Key First"
    key = b"\xaa" * 131
    digest = bytes.fromhex("60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54")
    assert verify(body, (("X-DocuSign-Signature-1", base64.b64encode(digest).decode()),), (key,))


@pytest.mark.parametrize(
    "body",
    [
        BODY.rstrip(),
        BODY.replace(b"\r\n", b"\n"),
        BODY.replace(b"synthetic", b"modified"),
        BODY.decode().encode("utf-16"),
        b"",
        "text",
        bytearray(BODY),
    ],
)
def test_raw_body_required(body):
    with pytest.raises(ConnectAuthenticationError):
        verify(body)


@pytest.mark.parametrize("index", [1, 2, 99, 100])
def test_rotation_no_index_mapping(index):
    headers = ((f"x-DoCuSiGn-SiGnAtUrE-{index}", signature(OTHER)),)
    assert verify(headers=headers, keys=(KEY, OTHER))


def test_one_matching_header_suffices():
    assert verify(
        headers=(
            ("X-DocuSign-Signature-1", signature(OTHER)),
            ("X-DocuSign-Signature-2", signature()),
        )
    )


@pytest.mark.parametrize(
    "keys",
    [
        (),
        (OTHER,),
        (KEY, KEY),
        (b"short",),
        ("x" * 32,),
        (b"x" * 1025,),
        [KEY],
        (KEY, OTHER, b"z" * 32, b"a" * 32, b"b" * 32),
    ],
)
def test_keyring_fail_closed(keys):
    with pytest.raises(
        ConnectAuthenticationError, match="^signature_connect_authentication_failed$"
    ):
        verify(keys=keys)


@pytest.mark.parametrize(
    "name",
    [
        "X-DocuSign-Signature-0",
        "X-DocuSign-Signature-01",
        "X-DocuSign-Signature-101",
        "X-DocuSign-Signature-١",
        "X-DocuSign-Signature-1 ",
        "X-DocuSign-Signature",
        "Authorization",
    ],
)
def test_invalid_header_name(name):
    with pytest.raises(ConnectAuthenticationError):
        verify(headers=((name, signature()),))


@pytest.mark.parametrize(
    "value",
    [
        "",
        "!" * 44,
        "A" * 44,
        "A" * 43,
        signature() + " ",
        signature().replace("=", "A"),
        signature() + "," + signature(),
        b"A" * 44,
        "é" * 44,
    ],
)
def test_invalid_header_value(value):
    with pytest.raises(ConnectAuthenticationError):
        verify(headers=(("X-DocuSign-Signature-1", value),))


def test_noncanonical_base64_pad_bits():
    original = signature()
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    noncanonical = original[:-2] + alphabet[alphabet.index(original[-2]) + 1] + "="
    assert base64.b64decode(noncanonical) == base64.b64decode(original)
    with pytest.raises(ConnectAuthenticationError):
        verify(headers=(("X-DocuSign-Signature-1", noncanonical),))


@pytest.mark.parametrize(
    "headers",
    [
        (),
        [],
        (("X-DocuSign-Signature-1",),),
        (("X-DocuSign-Signature-1", signature()), ("x-docusign-signature-1", signature())),
        tuple((f"X-DocuSign-Signature-{i}", signature()) for i in range(1, 102)),
    ],
)
def test_invalid_header_collection(headers):
    with pytest.raises(ConnectAuthenticationError):
        verify(headers=headers)


def test_oversize_rejected():
    with pytest.raises(ConnectAuthenticationError):
        verify(b"x" * (MAX_BODY_BYTES + 1))


def test_max_size_allowed():
    body = b"x" * MAX_BODY_BYTES
    assert (
        verify(body, (("X-DocuSign-Signature-1", signature(body=body)),)).size_bytes
        == MAX_BODY_BYTES
    )


def test_hmac_does_not_claim_replay_prevention():
    # The same authenticated notification is still cryptographically valid.
    # Deduplication belongs in a durable inbox, not in this stateless function.
    assert verify() == verify()

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import pytest

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.final_document_readback import (
    MAX_PDF_BYTES,
    PDFArtifactRef,
    PDFReadbackScope,
    PDFReadbackSource,
    pdf_artifact_key,
    read_verified_pdf_pair,
    verify_pdf_integrity,
)
from apps.signatures.lifecycle import SignatureLifecycleError


def fingerprint(data):
    return ArtifactFingerprint(sha256(data).hexdigest(), len(data))


@pytest.fixture
def pair():
    # Synthetic bytes only: the readback boundary is not a PDF parser.
    original = b"%PDF-1.7\noriginal\n%%EOF\n"
    final = b"%PDF-1.7\nfinal\n%%EOF\n"
    tenant, request, revision = uuid4(), uuid4(), uuid4()
    a = PDFArtifactRef(tenant, request, revision, "original", fingerprint(original))
    b = PDFArtifactRef(tenant, request, revision, "final", fingerprint(final))
    scope = PDFReadbackScope(
        tenant, request, revision, a.fingerprint.sha256_hex, b.fingerprint.sha256_hex
    )
    objects = {pdf_artifact_key(a): original, pdf_artifact_key(b): final}
    opened = []

    def open_immutable(key):
        opened.append(key)
        return BytesIO(objects[key])

    return scope, PDFReadbackSource(a, b, open_immutable), objects, opened


def test_exact_bytes_and_canonical_scoped_keys(pair):
    scope, source, objects, opened = pair
    assert read_verified_pdf_pair(scope, source) == tuple(objects.values())
    assert opened == list(objects)
    assert all(str(scope.tenant_id) in key and str(scope.revision_id) in key for key in opened)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", uuid4()),
        ("request_id", uuid4()),
        ("revision_id", uuid4()),
        ("kind", "original"),
        ("kind", "../outside"),
        ("fingerprint", ArtifactFingerprint("0" * 64, 16)),
        ("fingerprint", ArtifactFingerprint("x" * 64, 16)),
        ("fingerprint", ArtifactFingerprint("0" * 64, True)),
        ("fingerprint", ArtifactFingerprint("0" * 64, MAX_PDF_BYTES + 1)),
    ],
)
def test_reject_reference_substitution_before_opening_either_file(pair, field, value):
    scope, source, _, opened = pair
    source = replace(source, final=replace(source.final, **{field: value}))
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        read_verified_pdf_pair(scope, source)
    assert opened == []


@pytest.mark.parametrize("kind", ["original", "final"])
@pytest.mark.parametrize("change", ["same_size", "truncate", "append"])
def test_reject_changed_storage_bytes(pair, kind, change):
    scope, source, objects, _ = pair
    key = pdf_artifact_key(getattr(source, kind))
    data = objects[key]
    objects[key] = {
        "same_size": data.replace(b"PDF", b"PDE"),
        "truncate": data[:-1],
        "append": data + b"x",
    }[change]
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        read_verified_pdf_pair(scope, source)


@pytest.mark.parametrize("data", [b"not a PDF", b"%PDF-1.7\nmissing end"])
def test_matching_hash_does_not_override_basic_pdf_checks(pair, data):
    scope, source, objects, _ = pair
    final = replace(source.final, fingerprint=fingerprint(data))
    objects[pdf_artifact_key(final)] = data
    scope = replace(scope, final_sha256=final.fingerprint.sha256_hex)
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        read_verified_pdf_pair(scope, replace(source, final=final))


def test_missing_object_fails_closed(pair):
    scope, source, _, _ = pair

    def missing(key):
        raise FileNotFoundError(key)

    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        read_verified_pdf_pair(scope, replace(source, open_immutable=missing))


def test_oversized_stream_chunk_rejected(pair):
    scope, source, _, _ = pair

    class BadStream(BytesIO):
        def read(self, size):
            return b"x" * (size + 1)

    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        read_verified_pdf_pair(scope, replace(source, open_immutable=lambda key: BadStream()))


def test_integrity_report_distinguishes_unassessed_cryptographic_trust(pair):
    scope, source, objects, opened = pair
    report = verify_pdf_integrity(scope, source)
    assert report.original == fingerprint(objects[pdf_artifact_key(source.original)])
    assert report.final == fingerprint(objects[pdf_artifact_key(source.final)])
    assert (report.pades, report.certificate_trust, report.trusted_timestamp) == (
        "not_assessed",
        "not_assessed",
        "not_assessed",
    )
    assert opened == list(objects)


def test_integrity_report_is_unavailable_after_final_artifact_change(pair):
    scope, source, objects, _ = pair
    key = pdf_artifact_key(source.final)
    objects[key] = objects[key].replace(b"final", b"other")
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        verify_pdf_integrity(scope, source)

"""Pure tests: bytes, policy, path identity, immutable retry. No real PKI claim."""

from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.paper_sealed_artifact import (
    final_paper_storage_path,
    require_paper_seal_policy,
    verify_paper_artifact_pair,
    write_verified_immutable,
)

SCAN = b"%PDF-1.7\n1 0 obj\nendobj\n%%EOF\n"
SEALED = SCAN + b"2 0 obj\nendobj\n%%EOF\n"


def digest(raw):
    return sha256(raw).hexdigest()


def args():
    return dict(
        scan_bytes=SCAN,
        final_bytes=SEALED,
        scan_sha256=digest(SCAN),
        final_sha256=digest(SEALED),
        scan_size_bytes=len(SCAN),
        require_seal=True,
        verify_seal=lambda scan, final: None,
    )


def test_verified_derived_artifact_calls_verifier_with_exact_bytes():
    seen = []
    values = args()
    values["verify_seal"] = lambda scan, final: seen.append((scan, final))
    verify_paper_artifact_pair(**values)
    assert seen == [(SCAN, SEALED)]


@pytest.mark.parametrize(
    "field,value",
    [
        ("scan_bytes", b"not a PDF"),
        ("final_bytes", b"not a PDF"),
        ("scan_sha256", "0" * 64),
        ("final_sha256", "0" * 64),
        ("scan_sha256", "Z" * 64),
        ("final_sha256", None),
        ("scan_size_bytes", len(SCAN) + 1),
        ("scan_size_bytes", True),
        ("require_seal", False),
        ("require_seal", 1),
        ("verify_seal", None),
        ("scan_bytes", bytearray(SCAN)),
        ("final_bytes", bytearray(SEALED)),
    ],
)
def test_invalid_inputs_fail_closed(field, value):
    values = args()
    values[field] = value
    with pytest.raises(SignatureLifecycleError):
        verify_paper_artifact_pair(**values)


def test_rewritten_pdf_with_correct_digest_is_not_incremental_derivative():
    values = args()
    replacement = b"%PDF-1.7\n3 0 obj\nendobj\n%%EOF\n"
    values.update(final_bytes=replacement, final_sha256=digest(replacement))
    with pytest.raises(SignatureLifecycleError):
        verify_paper_artifact_pair(**values)


def test_unsealed_historical_bytes_allowed_only_when_not_required():
    values = args()
    values.update(final_bytes=SCAN, final_sha256=digest(SCAN), require_seal=False, verify_seal=None)
    verify_paper_artifact_pair(**values)
    values["require_seal"] = True
    with pytest.raises(SignatureLifecycleError, match="signature_pades_seal_required"):
        verify_paper_artifact_pair(**values)


def test_verifier_failure_propagates():
    def reject(*_):
        raise SignatureLifecycleError("seal_invalid")

    values = args()
    values["verify_seal"] = reject
    with pytest.raises(SignatureLifecycleError, match="seal_invalid"):
        verify_paper_artifact_pair(**values)


@pytest.mark.parametrize(
    "policy,runtime,expected",
    [
        (True, False, True),
        (True, True, True),
        (False, False, False),
        (False, True, False),
        (None, False, False),
    ],
)
def test_frozen_policy_wins_over_runtime(policy, runtime, expected):
    assert (
        require_paper_seal_policy(
            SimpleNamespace(pades_seal_required=policy), runtime_required=runtime
        )
        is expected
    )


@pytest.mark.parametrize("value", [None, 1, 0, "false", []])
def test_legacy_required_or_invalid_policy_refused(value):
    with pytest.raises(SignatureLifecycleError):
        require_paper_seal_policy(SimpleNamespace(pades_seal_required=value), runtime_required=True)


def test_canonical_path_and_bad_scope():
    values = dict(
        tenant_id=UUID(int=1),
        revision_id=UUID(int=2),
        request_id=UUID(int=3),
        final_sha256=digest(SEALED),
    )
    assert final_paper_storage_path(**values) == (
        f"titansign/{values['tenant_id']}/{values['revision_id']}/{values['request_id']}/"
        f"final/{values['final_sha256']}.pdf"
    )
    for key, bad in [
        ("tenant_id", UUID(int=0)),
        ("revision_id", "../"),
        ("request_id", None),
        ("final_sha256", "../secret"),
    ]:
        with pytest.raises(SignatureLifecycleError):
            final_paper_storage_path(**{**values, key: bad})


class Store:
    def __init__(self, existing=None):
        self.raw = existing

    def write_immutable(self, path, raw):
        if self.raw is not None:
            raise FileExistsError(path)
        self.raw = raw

    def read_bytes(self, path):
        return self.raw


@pytest.mark.parametrize("existing", [None, SEALED])
def test_new_or_exact_retry_is_read_back(existing):
    store = Store(existing)
    write_verified_immutable(store, path="private", raw=SEALED)
    assert store.raw == SEALED


def test_wrong_existing_immutable_bytes_rejected():
    with pytest.raises(SignatureLifecycleError):
        write_verified_immutable(Store(SCAN), path="private", raw=SEALED)


def test_write_that_silently_corrupts_bytes_rejected():
    class Corrupt(Store):
        def write_immutable(self, path, raw):
            self.raw = b"corrupt"

    with pytest.raises(SignatureLifecycleError):
        write_verified_immutable(Corrupt(), path="private", raw=SEALED)


@pytest.mark.parametrize(
    "scenario",
    [
        "ok",
        "wrong_subfilter",
        "partial_coverage",
        "already_signed",
        "multiple_signatures",
        "wrong_cert",
        "invalid_crypto",
        "missing_coverage",
        "page_rewrite",
        "other_form_field",
        "extra_revision",
        "unknown_diff",
    ],
)
def test_organizational_seal_verification_control_flow(monkeypatch, scenario):
    """Simulate pyHanko API only: verify rejection gates, not real cryptography."""
    import sys
    from types import ModuleType

    from apps.signatures.paper_sealed_artifact import verify_organizational_paper_seal

    reader = ModuleType("pyhanko.pdf_utils.reader")
    signature = SimpleNamespace(
        field_name="ErgonOrgSeal",
        sig_object={
            "/SubFilter": (
                "/adbe.pkcs7.detached" if scenario == "wrong_subfilter" else "/ETSI.CAdES.detached"
            )
        },
        evaluate_signature_coverage=lambda: SimpleNamespace(
            name=("ENTIRE_REVISION" if scenario == "partial_coverage" else "ENTIRE_FILE")
        ),
    )

    def read(stream, strict):
        is_scan = stream.getvalue() == SCAN
        signatures = (
            ([signature] if scenario == "already_signed" else [])
            if is_scan
            else ([signature, signature] if scenario == "multiple_signatures" else [signature])
        )
        return SimpleNamespace(
            embedded_signatures=signatures,
            xrefs=SimpleNamespace(
                total_revisions=1 if is_scan else (3 if scenario == "extra_revision" else 2)
            ),
        )

    reader.PdfFileReader = read
    monkeypatch.setitem(sys.modules, "pyhanko.pdf_utils.reader", reader)
    diff_module = ModuleType("apps.signatures.trust.paper_diff")

    def review_file(final_reader, base_revision, field_name):
        assert field_name == "ErgonOrgSeal"
        assert base_revision == 0
        if scenario == "unknown_diff":
            return object()
        return SimpleNamespace(
            modification_level=SimpleNamespace(
                name="OTHER" if scenario == "page_rewrite" else "FORM_FILLING"
            ),
            changed_form_fields={"changed-price"}
            if scenario == "other_form_field"
            else {"ErgonOrgSeal"},
        )

    diff_module.review_paper_seal_delta = review_file
    monkeypatch.setitem(sys.modules, "apps.signatures.trust.paper_diff", diff_module)
    verifier = ModuleType("apps.signatures.trust.pyhanko_verifier")
    verifier.verify_pdf_pades_strict = lambda *a, **k: SimpleNamespace(
        verified=scenario != "invalid_crypto",
        signature_count=1,
        signatures=(
            SimpleNamespace(
                covers_whole_document=scenario != "missing_coverage",
                cert_sha256="b" * 64 if scenario == "wrong_cert" else "a" * 64,
            ),
        ),
    )
    monkeypatch.setitem(sys.modules, "apps.signatures.trust.pyhanko_verifier", verifier)
    if scenario == "ok":
        verify_organizational_paper_seal(
            SCAN, SEALED, trust_roots_pem=(b"test",), expected_cert_sha256="a" * 64
        )
    else:
        with pytest.raises(SignatureLifecycleError):
            verify_organizational_paper_seal(
                SCAN, SEALED, trust_roots_pem=(b"test",), expected_cert_sha256="a" * 64
            )

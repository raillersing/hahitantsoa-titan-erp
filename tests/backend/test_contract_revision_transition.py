from hashlib import sha256
from uuid import UUID

import pytest

from apps.documents.contract_revision_content import freeze_contract_revision_content
from apps.documents.contract_revision_transition import (
    build_expected_signature_binding,
    validate_revision_application_binding,
)

DOSSIER = UUID(int=1)
DOCUMENT = UUID(int=2)
SIGNED = b"%PDF-1.7\nsynthetic fixture, not a real signature\n%%EOF"


def chain(scope, count):
    rows = []
    for number in range(1, count + 1):
        identity = {
            "scope": scope,
            "dossier_id": str(DOSSIER),
            "document_id": str(UUID(int=DOCUMENT.int + number - 1)),
        }
        html = {"sha256": "a" * 64, "size_bytes": 12}
        content = {
            "artifacts": {"identity": identity, "html": html, "pdf": {"sha256": "b" * 64}},
            "render_capture": {"identity": identity, "html": html},
        }
        rows.append(
            freeze_contract_revision_content(
                scope=scope,
                dossier_id=DOSSIER,
                revision=number,
                predecessor_sha256=rows[-1][1] if rows else None,
                content=content,
            )
        )
    return rows


def binding(scope="titan", count=2):
    expected = build_expected_signature_binding(
        scope=scope, dossier_id=DOSSIER, revisions=chain(scope, count)
    )
    claims = {
        **expected,
        "proof_id": "test-verifier-fixture",
        "signed_pdf_sha256": sha256(SIGNED).hexdigest(),
    }
    return expected, claims


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("count", [1, 2, 3])
def test_exact_binding_and_predecessor_check(scope, count):
    expected, claims = binding(scope, count)
    result = validate_revision_application_binding(
        expected=expected,
        verified_claims=claims,
        signed_pdf_bytes=SIGNED,
        current_effective_sha256=expected["predecessor_sha256"],
    )
    assert result == "eligible_for_transactional_checks"
    replay = validate_revision_application_binding(
        expected=expected,
        verified_claims=claims,
        signed_pdf_bytes=SIGNED,
        current_effective_sha256=expected["content_sha256"],
    )
    assert replay == "already_effective_candidate"


@pytest.mark.parametrize(
    "field",
    [
        "scope",
        "dossier_id",
        "revision",
        "predecessor_sha256",
        "content_sha256",
        "document_id",
        "unsigned_pdf_sha256",
        "proof_id",
        "signed_pdf_sha256",
    ],
)
def test_mismatched_or_missing_claim_is_rejected(field):
    expected, claims = binding()
    claims[field] = None
    with pytest.raises(ValueError):
        validate_revision_application_binding(
            expected=expected,
            verified_claims=claims,
            signed_pdf_bytes=SIGNED,
            current_effective_sha256=expected["predecessor_sha256"],
        )


def test_wrong_signed_artifact_or_stale_effective_predecessor_is_rejected():
    expected, claims = binding()
    with pytest.raises(ValueError, match="Signed PDF"):
        validate_revision_application_binding(
            expected=expected,
            verified_claims=claims,
            signed_pdf_bytes=SIGNED + b"modified",
            current_effective_sha256=expected["predecessor_sha256"],
        )
    with pytest.raises(ValueError, match="predecessor"):
        validate_revision_application_binding(
            expected=expected,
            verified_claims=claims,
            signed_pdf_bytes=SIGNED,
            current_effective_sha256="f" * 64,
        )


def test_unbound_proposal_cannot_create_signature_target():
    row = freeze_contract_revision_content(
        scope="titan",
        dossier_id=DOSSIER,
        revision=1,
        predecessor_sha256=None,
        content={"total_amount": "100.00"},
    )
    with pytest.raises(ValueError, match="render-bound"):
        build_expected_signature_binding(scope="titan", dossier_id=DOSSIER, revisions=[row])

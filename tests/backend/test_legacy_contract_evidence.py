from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from apps.documents.legacy_contract_evidence import inspect_legacy_contract_documents

DOSSIER = UUID(int=1)
NOW = datetime(2026, 11, 28, tzinfo=UTC)


def document(scope, **overrides):
    return SimpleNamespace(
        **{
            "pk": UUID(int=3),
            "business_scope": scope,
            "reservation_draft_id": DOSSIER if scope == "titan" else None,
            "hahitantsoa_event_draft_id": DOSSIER if scope == "hahitantsoa" else None,
            "template_key": (
                "titan.material_contract.v1" if scope == "titan" else "hahitantsoa.contract.v1"
            ),
            "status": "generated",
            "amendment_sequence": None,
            "amendment_source_document_id": None,
            "pdf_storage_path": "fixture.pdf",
            "pdf_generated_at": NOW,
            "pdf_content_checksum": "a" * 64,
            **overrides,
        }
    )


def inspect(scope, docs, *, signed_at=NOW, signed_by=UUID(int=2)):
    draft = SimpleNamespace(
        pk=DOSSIER, contract_signed_at=signed_at, contract_signed_by_id=signed_by
    )
    return inspect_legacy_contract_documents(scope=scope, draft=draft, documents=docs)


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_legacy_contract_marker_never_becomes_revision_proof(scope):
    result = inspect(scope, [document(scope)])
    assert result["signature_marker"] == "present"
    assert result["evidence_status"] == "legacy_unverified"
    assert result["documents"][0]["pdf_metadata_complete"] is True
    assert "effective_revision" not in result


def test_legacy_inventory_keeps_voided_and_multiple_documents_without_selecting_latest():
    docs = [
        document("titan"),
        document("titan", pk=UUID(int=4), status="voided", pdf_content_checksum=None),
        document(
            "titan",
            pk=UUID(int=5),
            template_key="titan.material_amendment.v1",
            amendment_sequence=1,
            amendment_source_document_id=UUID(int=3),
        ),
        document("hahitantsoa"),
        document("titan", reservation_draft_id=UUID(int=8)),
    ]
    result = inspect("titan", docs)
    assert len(result["documents"]) == 3
    assert result["documents"][1]["status"] == "voided"
    assert result["documents"][1]["pdf_metadata_complete"] is False
    assert result["documents"][2]["source_document_id"] == str(UUID(int=3))
    assert result["evidence_status"] == "legacy_unverified"


@pytest.mark.parametrize(
    ("at", "by", "marker"),
    [(None, None, "missing"), (NOW, None, "incomplete"), (None, UUID(int=2), "incomplete")],
)
def test_empty_legacy_inventory_never_invents_contract(at, by, marker):
    result = inspect("hahitantsoa", [], signed_at=at, signed_by=by)
    assert result["documents"] == []
    assert result["signature_marker"] == marker
    assert result["evidence_status"] == "no_contract_document"

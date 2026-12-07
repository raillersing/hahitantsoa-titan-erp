"""Read-only legacy contract inventory; metadata is not signed revision evidence."""

import re


def inspect_legacy_contract_documents(*, scope, draft, documents):
    """Retain owned contract/amendment references without inventing V1 or a signature.

    The caller supplies the dossier's documents, including voided and prepared records.
    The result does not inspect storage bytes, select an effective revision or authorize
    any write. A complete PDF metadata record and signature marker remain unverified.
    """
    if scope not in ("titan", "hahitantsoa"):
        raise ValueError("Unsupported contract scope.")
    if scope == "titan":
        owner_field, other_field = "reservation_draft_id", "hahitantsoa_event_draft_id"
        template_keys = {"titan.material_contract.v1", "titan.material_amendment.v1"}
    else:
        owner_field, other_field = "hahitantsoa_event_draft_id", "reservation_draft_id"
        template_keys = {"hahitantsoa.contract.v1", "hahitantsoa.contract_amendment.v1"}
    signed_at = draft.contract_signed_at is not None
    signed_by = draft.contract_signed_by_id is not None
    marker = "missing"
    if signed_at or signed_by:
        marker = "present" if signed_at and signed_by else "incomplete"
    candidates = []
    for doc in documents:
        if (
            doc.business_scope != scope
            or doc.template_key not in template_keys
            or getattr(doc, owner_field) != draft.pk
            or getattr(doc, other_field) is not None
        ):
            continue
        checksum = doc.pdf_content_checksum
        candidates.append(
            {
                "document_id": str(doc.pk),
                "template_key": doc.template_key,
                "status": doc.status,
                "amendment_sequence": doc.amendment_sequence,
                "source_document_id": (
                    str(doc.amendment_source_document_id)
                    if doc.amendment_source_document_id
                    else None
                ),
                "pdf_metadata_complete": bool(
                    doc.pdf_storage_path
                    and doc.pdf_generated_at
                    and isinstance(checksum, str)
                    and re.fullmatch(r"[0-9a-f]{64}", checksum)
                ),
            }
        )
    return {
        "scope": scope,
        "dossier_id": str(draft.pk),
        "signature_marker": marker,
        "evidence_status": "legacy_unverified" if candidates else "no_contract_document",
        "documents": sorted(candidates, key=lambda row: row["document_id"]),
    }

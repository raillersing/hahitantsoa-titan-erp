"""Opt-in capture of actual renderer input and byte integrity for new contracts.

These are internal qualification primitives, not signatures or evidence of acceptance.
Never call them to reconstruct a historical contract from current master data.
"""

import hashlib
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

CONTRACT_KEYS = {
    "titan.material_contract.v1": ("titan", "material_contract"),
    "titan.material_amendment.v1": ("titan", "material_amendment"),
    "hahitantsoa.contract.v1": ("hahitantsoa", "contract"),
    "hahitantsoa.contract_amendment.v1": ("hahitantsoa", "contract_amendment"),
}
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024


def _json_value(value):
    if value is None or type(value) in (bool, int):
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, "f")
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Render datetime must be timezone-aware.")
        return value.isoformat()
    if isinstance(value, (date, UUID)):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if type(value) is dict and all(type(key) is str for key in value):
        return {key: _json_value(item) for key, item in value.items()}
    raise ValueError("Unsupported contract render value.")


def _identity(document):
    expected = CONTRACT_KEYS.get(document.template_key)
    if expected != (document.business_scope, document.document_type):
        raise ValueError("Expected a supported contract or amendment.")
    titan_id = document.reservation_draft_id
    event_id = document.hahitantsoa_event_draft_id
    if document.business_scope == "titan" and titan_id is not None and event_id is None:
        dossier_id = titan_id
    elif document.business_scope == "hahitantsoa" and event_id is not None and titan_id is None:
        dossier_id = event_id
    else:
        raise ValueError("Invalid contract document owner.")
    if not document.template_version or not document.document_reference:
        raise ValueError("Document template version and reference are required.")
    valid_until = document.valid_until
    if valid_until is not None and valid_until.utcoffset() is None:
        raise ValueError("Contract validity must be timezone-aware.")
    return {
        "document_id": str(document.pk),
        "scope": document.business_scope,
        "dossier_id": str(dossier_id),
        "template_key": document.template_key,
        "template_version": document.template_version,
        "document_reference": document.document_reference,
        "document_date": _json_value(document.document_date),
        "amendment_sequence": document.amendment_sequence,
        "amendment_source_document_id": _json_value(document.amendment_source_document_id),
        "valid_until": valid_until.astimezone(UTC).isoformat() if valid_until else None,
    }


def capture_render_input(*, document, template_path, render_context):
    """Detach exactly the selected renderer input before rendering; keep it private."""
    if (
        document.status != "prepared"
        or document.storage_path
        or document.content_checksum
        or document.pdf_storage_path
        or document.pdf_content_checksum
        or document.pdf_generated_at is not None
        or document.issued_at is not None
    ):
        raise ValueError("Render capture requires a new prepared contract.")
    if document.document_type == "contract" and document.valid_until is None:
        raise ValueError("An initial Hahitantsoa contract requires explicit validity.")
    if not isinstance(template_path, str) or not template_path:
        raise ValueError("Render template path is required.")
    if type(render_context) is not dict or not render_context:
        raise ValueError("Explicit renderer input is required.")
    return {
        "identity": _identity(document),
        "template_path": template_path,
        "context": _json_value(render_context),
    }


def _fingerprint(content):
    if type(content) is not bytes or not 0 < len(content) <= MAX_ARTIFACT_BYTES:
        raise ValueError("Artifact must contain bounded nonempty bytes.")
    return {"sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}


def capture_render_output(*, render_input, html_content):
    """Bind the exact HTML emitted in the same trusted render invocation."""
    if not isinstance(html_content, str) or not html_content.strip():
        raise ValueError("Rendered HTML is empty.")
    return {**render_input, "html": _fingerprint(html_content.encode("utf-8"))}


def read_contract_artifact(*, storage, path):
    """Read a bounded artifact from trusted storage; never accept a user-supplied path."""
    if not path or path.startswith("/") or ".." in path or "\\" in path:
        raise ValueError("Invalid contract artifact path.")
    with storage.open(path, "rb") as artifact:
        content = artifact.read(MAX_ARTIFACT_BYTES + 1)
    _fingerprint(content)
    return content


def verify_contract_html_bytes(*, document, render_capture, html_bytes):
    """Verify the precise HTML input that a new PDF generation is about to consume."""
    if render_capture["identity"] != _identity(document):
        raise ValueError("Document identity differs from the captured render.")
    if document.status not in {"generated", "issued"} or not document.storage_path:
        raise ValueError("Document has no generated HTML.")
    html = _fingerprint(html_bytes)
    if (
        html != render_capture["html"]
        or html["sha256"] != document.content_checksum
        or html["size_bytes"] != document.generated_content_size_bytes
    ):
        raise ValueError("Contract HTML integrity mismatch.")
    return html


def verify_contract_pdf_bytes(pdf_bytes):
    """Check PDF byte bounds and envelope; this is not full PDF parsing."""
    pdf = _fingerprint(pdf_bytes)
    if not pdf_bytes.startswith(b"%PDF-") or not pdf_bytes.rstrip().endswith(b"%%EOF"):
        raise ValueError("Invalid PDF envelope.")
    return pdf


def verify_contract_artifact_bytes(*, document, render_capture, html_bytes, pdf_bytes):
    """Check actual bytes against a trusted new-render capture and stored metadata.

    The caller must obtain bytes from trusted storage under the document lock.
    This does not prove the PDF derives from the HTML or that either was signed.
    """
    html = verify_contract_html_bytes(
        document=document, render_capture=render_capture, html_bytes=html_bytes
    )
    if document.pdf_generated_at is None or not document.pdf_storage_path:
        raise ValueError("Document has no generated PDF.")
    pdf = verify_contract_pdf_bytes(pdf_bytes)
    if pdf["sha256"] != document.pdf_content_checksum:
        raise ValueError("Contract PDF integrity mismatch.")
    return {"identity": _identity(document), "html": html, "pdf": pdf}

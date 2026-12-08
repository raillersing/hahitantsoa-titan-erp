from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest

from apps.documents.contract_revision_render import (
    capture_render_input,
    capture_render_output,
    verify_contract_artifact_bytes,
)


def document(scope="titan"):
    return SimpleNamespace(
        pk=UUID(int=1),
        reservation_draft_id=UUID(int=2) if scope == "titan" else None,
        hahitantsoa_event_draft_id=UUID(int=2) if scope == "hahitantsoa" else None,
        business_scope=scope,
        template_key=(
            "titan.material_contract.v1" if scope == "titan" else "hahitantsoa.contract.v1"
        ),
        document_type="material_contract" if scope == "titan" else "contract",
        template_version="v1",
        document_reference="CT-1",
        document_date=date(2027, 1, 1),
        amendment_sequence=None,
        amendment_source_document_id=None,
        valid_until=datetime.now(UTC) + timedelta(days=15),
        status="prepared",
        storage_path=None,
        content_checksum=None,
        generated_content_size_bytes=None,
        pdf_storage_path=None,
        pdf_content_checksum=None,
        pdf_generated_at=None,
        issued_at=None,
    )


@dataclass(frozen=True)
class RenderLine:
    amount: Decimal
    item_id: UUID
    when: datetime
    due: date


HTML = "<html>Contrat à 100 Ariary</html>"
PDF = b"%PDF-1.7\nfixture only\n%%EOF\n"


def capture(doc, context=None):
    render_input = capture_render_input(
        document=doc,
        template_path="documents/contract.html",
        render_context={"context": {"amount": "100.00"}} if context is None else context,
    )
    return capture_render_output(render_input=render_input, html_content=HTML)


def generated(doc):
    doc.status = "generated"
    doc.storage_path = "documents/test.html"
    doc.content_checksum = sha256(HTML.encode()).hexdigest()
    doc.generated_content_size_bytes = len(HTML.encode())
    doc.pdf_storage_path = "documents/test.pdf"
    doc.pdf_content_checksum = sha256(PDF).hexdigest()
    doc.pdf_generated_at = datetime.now(UTC)
    return doc


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_render_capture_preserves_selected_values_and_exact_bytes(scope):
    doc = document(scope)
    line = RenderLine(Decimal("100.00"), UUID(int=3), datetime.now(UTC), date(2027, 1, 1))
    context = {"lines": (line,), "terms": {"access": "day_before"}}
    evidence = capture(doc, context)
    context["terms"]["access"] = "same_day"
    assert evidence["context"]["terms"]["access"] == "day_before"
    assert evidence["context"]["lines"][0]["amount"] == "100.00"
    assert evidence["context"]["lines"][0]["item_id"] == str(line.item_id)
    assert evidence["context"]["lines"][0]["due"] == "2027-01-01"
    assert evidence["context"]["lines"][0]["when"] == line.when.isoformat()
    verified = verify_contract_artifact_bytes(
        document=generated(doc), render_capture=evidence, html_bytes=HTML.encode(), pdf_bytes=PDF
    )
    assert verified["html"]["size_bytes"] == len(HTML.encode())
    assert verified["pdf"]["sha256"] == sha256(PDF).hexdigest()


@pytest.mark.parametrize(
    "case", ["html", "pdf", "owner", "metadata", "version", "envelope", "validity"]
)
def test_artifact_verification_rejects_mismatch(case):
    doc = document()
    evidence = capture(doc)
    generated(doc)
    html_bytes, pdf_bytes = HTML.encode(), PDF
    if case == "html":
        html_bytes += b"changed"
    elif case == "pdf":
        pdf_bytes += b"changed"
    elif case == "owner":
        doc.reservation_draft_id = UUID(int=5)
    elif case == "metadata":
        doc.generated_content_size_bytes += 1
    elif case == "version":
        doc.template_version = "v2"
    elif case == "validity":
        doc.valid_until += timedelta(days=1)
    elif case == "envelope":
        pdf_bytes = b"not a PDF"
        doc.pdf_content_checksum = sha256(pdf_bytes).hexdigest()
    with pytest.raises(ValueError):
        verify_contract_artifact_bytes(
            document=doc, render_capture=evidence, html_bytes=html_bytes, pdf_bytes=pdf_bytes
        )


@pytest.mark.parametrize("case", ["generated", "wrong_owner", "unknown_type", "float", "naive"])
def test_capture_fails_closed(case):
    doc = document()
    context = {"total": "100.00"}
    if case == "generated":
        generated(doc)
    elif case == "wrong_owner":
        doc.hahitantsoa_event_draft_id = UUID(int=3)
    elif case == "unknown_type":
        doc.document_type = "invoice"
    elif case == "float":
        context["total"] = 100.01
    elif case == "naive":
        context["when"] = datetime(2027, 1, 1)
    with pytest.raises(ValueError):
        capture(doc, context)

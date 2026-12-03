from hashlib import sha256

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.test import Client
from django.utils import timezone

from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.documents.pdf import MockPDFGenerator, WeasyPrintPDFGenerator
from apps.documents.services import generate_document_instance_pdf


def test_real_pdf_renderer_preserves_content_distinction():
    generator = WeasyPrintPDFGenerator()
    first_html = "<html><body><p>Baseline document A</p></body></html>"
    second_html = "<html><body><p>Baseline document B</p></body></html>"

    first_pdf = generator.generate_pdf(first_html)
    second_pdf = generator.generate_pdf(second_html)

    assert first_pdf.startswith(b"%PDF-")
    assert first_pdf.rstrip().endswith(b"%%EOF")
    assert second_pdf.startswith(b"%PDF-")
    assert second_pdf.rstrip().endswith(b"%%EOF")
    assert first_pdf != MockPDFGenerator().generate_pdf(first_html)
    assert sha256(first_pdf).digest() != sha256(second_pdf).digest()


@pytest.mark.django_db(transaction=True)
def test_real_pdf_storage_download_and_issuance_are_consistent(
    client, django_user_model, settings, tmp_path, monkeypatch
):
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    actor = django_user_model.objects.create_user(username="ts000-pdf-staff", is_staff=True)
    client.force_login(actor)

    html = b"<html><body><p>Synthetic TitanSign baseline</p></body></html>"
    html_path = storage.save("documents/baseline/source.html", ContentFile(html))
    instance = DocumentInstance.objects.create(
        template_key="titan.proforma.v1",
        template_version="1",
        template_label="Baseline",
        business_scope="titan",
        document_type="proforma",
        template_status="active",
        template_source_kind="generated_from_brand_style",
        template_source_reference="synthetic",
        template_path="documents/titan_proforma.html",
        template_preview_path="",
        reservation_public_reference="T-TS000",
        reservation_status="draft",
        customer_display_name="Synthetic customer",
        status=DocumentInstanceStatus.GENERATED,
        prepared_at=timezone.now(),
        storage_path=html_path,
        content_checksum=sha256(html).hexdigest(),
        generated_content_size_bytes=len(html),
    )

    issued = generate_document_instance_pdf(document_instance=instance, actor=actor)
    issued.refresh_from_db()
    with storage.open(issued.pdf_storage_path, "rb") as artifact:
        original = artifact.read()
    assert original.startswith(b"%PDF-")
    assert original.rstrip().endswith(b"%%EOF")
    assert original != MockPDFGenerator().generate_pdf(html.decode())
    assert issued.pdf_content_checksum == sha256(original).hexdigest()
    assert issued.status == DocumentInstanceStatus.ISSUED
    assert issued.issued_at is not None

    repeated = generate_document_instance_pdf(document_instance=issued, actor=actor)
    assert repeated.pdf_storage_path == issued.pdf_storage_path
    assert repeated.pdf_content_checksum == issued.pdf_content_checksum
    assert repeated.issued_at == issued.issued_at

    response = client.get(f"/api/v1/documents/instances/{issued.id}/pdf/")
    try:
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        downloaded = b"".join(response.streaming_content)
    finally:
        response.close()
    assert downloaded == original
    assert sha256(downloaded).hexdigest() == issued.pdf_content_checksum

    response = Client().get(f"/api/v1/documents/instances/{issued.id}/pdf/")
    assert response.status_code in {401, 403}
    response.close()

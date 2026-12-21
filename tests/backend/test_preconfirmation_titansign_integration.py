"""Integrated PostgreSQL tests for LOT A + LOT C: Preconfirmation revision via TitanSign."""

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import (
    DocumentInstance,
    PreconfirmationRevisionApplication,
)
from apps.documents.preconfirmation_revision import (
    create_preconfirmation_titansign_request,
    has_active_preconfirmation_revision,
    issue_preconfirmation_revision,
    propose_preconfirmation_revision,
)
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.hahitantsoa.services import confirm_hahitantsoa_event_draft
from apps.inventory.models import InventoryAvailability, InventoryItem
from apps.payments.services import PaymentLifecycleError, record_confirmed_deposit
from apps.reservations.confirmation import confirm_reservation_draft
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_preconfirmation_revision_signed_via_titansign_paper_scan_and_projected(
    scope, django_user_model, settings, tmp_path
):
    if connection.vendor != "postgresql":
        pytest.skip("TitanSign outbox projection requires PostgreSQL")

    from django.core.management import call_command

    from apps.signatures.erp_runtime_gateway import (
        LazyERPCommercialSignatureGateway,
        _titansign_search_path,
    )
    from apps.signatures.saas_protocols import SingleTenantErgonResolver

    schema = f"ts_preconf_{uuid4().hex[:8]}"
    settings.MEDIA_ROOT = tmp_path
    settings.PRECONFIRMATION_REVISION_ENABLED = True
    settings.TITANSIGN_ENABLED = True
    settings.TITANSIGN_SCHEMA = schema
    settings.TITANSIGN_PADES_SEAL_ENABLED = False
    settings.TITANSIGN_PADES_SEAL_REQUIRED = False
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"

    # Bootstrap isolated TitanSign schema cleanly (migrations 0001..0007)
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    call_command("migrate_titansign", schema=schema)

    uploader = django_user_model.objects.create_user(
        username=f"uploader-{scope}-{uuid4().hex[:6]}", is_staff=True, is_superuser=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"reviewer-{scope}-{uuid4().hex[:6]}", is_staff=True, is_superuser=True
    )
    customer = Customer.objects.create(display_name=f"TS Preconf {scope}", email="c@example.test")
    now = timezone.now()
    start, end = now + timedelta(days=3), now + timedelta(days=4)
    item = InventoryItem.objects.create(
        name="Chaises TS", kind="article", reported_inventory_quantity=300
    )
    common = dict(
        customer=customer,
        start_at=start,
        end_at=end,
        contract_signed_at=now,
        contract_signed_by=uploader,
    )
    if scope == "titan":
        draft = ReservationDraft.objects.create(
            **common, subtotal_amount=3010, total_amount=3010, required_deposit_amount=752.50
        )
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"reservation_draft": draft}
        key = "titan.material_contract.v1"
        doc_type = "material_contract"
        expected_total = "3000.00"
        expected_deposit = "750.00"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            **common,
            event_name="Gala TS 300",
            rental_type="logistics",
            logistics_amount=3010,
            total_amount=3010,
            required_deposit_amount=3500,
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"hahitantsoa_event_draft": draft}
        key = "hahitantsoa.contract.v1"
        doc_type = "contract"
        expected_total = "3000.00"
        expected_deposit = "3000.00"

    orig_pdf = b"%PDF-1.7\n1 0 obj<<>>endobj\norig-contract\n%%EOF"
    (tmp_path / "orig.pdf").write_bytes(orig_pdf)
    orig_doc = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="1.0.0",
        document_type=doc_type,
        business_scope=scope,
        reservation_public_reference=draft.public_reference,
        document_reference=f"CT-TS-{scope.upper()}-1",
        status="generated",
        pdf_generated_at=now - timedelta(minutes=1),
        pdf_content_checksum=sha256(orig_pdf).hexdigest(),
        pdf_storage_path="orig.pdf",
        valid_until=now + timedelta(days=7),
    )

    try:
        # 1. Propose + issue definitive contract PDF
        proposal = propose_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            previous_document_id=orig_doc.pk,
            operation_id=uuid4(),
            reason="Régularisation via TitanSign",
            quantities={item.pk: 300},
            actor=uploader,
        )
        issuance = issue_preconfirmation_revision(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=uploader
        )
        issued_doc = issuance.issued_document

        # 2. Create real TitanSign request bound to the issued revised contract
        ts_req = create_preconfirmation_titansign_request(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=uploader
        )
        request_id = ts_req["request_id"]
        assert ts_req["document_sha256"] == issuance.pdf_sha256

        # Idempotent call returns same request
        ts_req_2 = create_preconfirmation_titansign_request(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=uploader
        )
        assert ts_req_2["request_id"] == request_id

        # dossier_context targets the issued revised contract automatically
        gw = LazyERPCommercialSignatureGateway(using="default")
        ctx = gw.dossier_context(actor=uploader, activity=scope, dossier_id=draft.pk)
        assert ctx["document_id"] == str(issued_doc.pk)
        assert ctx["active_request"]["request_id"] == request_id

        # Payment still blocked while unsigned
        with pytest.raises(PaymentLifecycleError, match="révision du contrat est en cours"):
            record_confirmed_deposit(
                actor=uploader,
                payment_method="cash",
                amount=Decimal(expected_deposit),
                idempotency_key=f"ts-blk-{scope}",
                **owner,
            )

        # 3. Upload physically signed PDF scan & approve via DISTINCT reviewer -> outbox -> apply!
        import io

        from pypdf import PdfReader, PdfWriter

        issued_bytes = (tmp_path / issued_doc.pdf_storage_path).read_bytes()
        writer = PdfWriter()
        reader = PdfReader(io.BytesIO(issued_bytes))
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata({"/Subject": "Physically signed preconfirmation revision scan"})
        buf = io.BytesIO()
        writer.write(buf)
        signed_scan_bytes = buf.getvalue()
        scan_sha = sha256(signed_scan_bytes).hexdigest()

        from uuid import UUID

        with _titansign_search_path(schema=schema, using="default"):
            uploaded = gw.upload_paper_scan(
                actor=uploader,
                request_id=UUID(request_id),
                pdf_bytes=signed_scan_bytes,
                scan_sha256=scan_sha,
                scan_size_bytes=len(signed_scan_bytes),
            )
            reviewed = gw.review_paper_scan(
                actor=reviewer,
                request_id=UUID(request_id),
                scan_id=uploaded.scan_id,
                decision="approved",
                note="Scan signé comparé page par page et validé.",
            )
        assert reviewed.decision == "approved"
        assert reviewed.projection_status == "projected"

        # 4. Verify transactional application & ERP-SYNC invariants
        assert has_active_preconfirmation_revision(scope=scope, dossier_id=draft.pk) is False
        app = PreconfirmationRevisionApplication.objects.get(proposal=proposal)
        assert app.provider == "titansign_paper_scan_review"
        assert app.signed_pdf_sha256 == scan_sha
        assert app.titansign_request_id == UUID(request_id)
        assert app.previous_contract_sha256 == orig_doc.pdf_content_checksum

        draft.refresh_from_db()
        assert draft.lines.get(is_deleted=False).quantity == 300
        assert str(draft.total_amount) == expected_total
        assert str(draft.required_deposit_amount) == expected_deposit
        orig_doc.refresh_from_db()
        assert orig_doc.pdf_content_checksum == sha256(orig_pdf).hexdigest()
        assert not draft.payments.exists()
        assert not InventoryAvailability.objects.exists()

        # 5. Payment & confirmation reopen cleanly (record_confirmed_deposit auto-confirms)
        deposit_result = record_confirmed_deposit(
            actor=reviewer,
            payment_method="cash",
            amount=Decimal(expected_deposit),
            idempotency_key=f"ts-ok-{scope}",
            **owner,
        )
        confirmed = (
            deposit_result.reservation_draft
            if scope == "titan"
            else deposit_result.hahitantsoa_event_draft
        )
        confirmed.refresh_from_db()
        if confirmed.status != "confirmed":
            if scope == "titan":
                confirmed = confirm_reservation_draft(
                    reservation_draft=confirmed, actor=reviewer
                ).reservation_draft
            else:
                confirmed = confirm_hahitantsoa_event_draft(
                    event_draft=confirmed, actor=reviewer
                ).event_draft
        assert confirmed.status == "confirmed"
        assert InventoryAvailability.objects.filter(inventory_item=item).exists()
        _ = SingleTenantErgonResolver
    finally:
        with connections["default"].cursor() as cursor:
            cursor.execute("SET search_path TO public")
            cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope,validity_days", [("titan", 2), ("hahitantsoa", 3)])
def test_preconfirmation_preserves_short_business_validity_and_clamps_titansign_ttl(
    scope, validity_days, django_user_model, settings, tmp_path
):
    """Commercial validity is never forced to 8 days; TitanSign clamps only its signing TTL."""
    if connection.vendor != "postgresql":
        pytest.skip("TitanSign request issuance requires PostgreSQL")

    from datetime import datetime

    from django.core.management import call_command

    schema = f"ts_ttl_{uuid4().hex[:8]}"
    settings.MEDIA_ROOT = tmp_path
    settings.PRECONFIRMATION_REVISION_ENABLED = True
    settings.TITANSIGN_ENABLED = True
    settings.TITANSIGN_SCHEMA = schema
    settings.TITANSIGN_PADES_SEAL_ENABLED = False
    settings.TITANSIGN_PADES_SEAL_REQUIRED = False
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"

    with connection.cursor() as cursor:
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    call_command("migrate_titansign", schema=schema)

    actor = django_user_model.objects.create_user(
        username=f"ttl-op-{scope}-{uuid4().hex[:6]}", is_staff=True, is_superuser=True
    )
    customer = Customer.objects.create(display_name=f"TTL {scope}", email="ttl@example.test")
    now = timezone.now()
    item = InventoryItem.objects.create(
        name="Chaises TTL", kind="article", reported_inventory_quantity=300
    )
    common = dict(
        customer=customer,
        start_at=now + timedelta(days=5),
        end_at=now + timedelta(days=6),
        contract_signed_at=now,
        contract_signed_by=actor,
    )
    if scope == "titan":
        draft = ReservationDraft.objects.create(
            **common, subtotal_amount=3010, total_amount=3010, required_deposit_amount=752.50
        )
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"reservation_draft": draft}
        key, doc_type = "titan.material_contract.v1", "material_contract"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            **common,
            event_name="TTL Event",
            rental_type="logistics",
            logistics_amount=3010,
            total_amount=3010,
            required_deposit_amount=3500,
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"hahitantsoa_event_draft": draft}
        key, doc_type = "hahitantsoa.contract.v1", "contract"

    orig_pdf = b"%PDF-1.7\norig-ttl\n%%EOF"
    (tmp_path / "orig-ttl.pdf").write_bytes(orig_pdf)
    orig_doc = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="1.0.0",
        document_type=doc_type,
        business_scope=scope,
        reservation_public_reference=draft.public_reference,
        document_reference=f"CT-TTL-{scope.upper()}",
        status="generated",
        pdf_generated_at=now - timedelta(minutes=1),
        pdf_content_checksum=sha256(orig_pdf).hexdigest(),
        pdf_storage_path="orig-ttl.pdf",
        proforma_validity_days=validity_days,
        valid_until=now + timedelta(days=validity_days),
    )

    try:
        before = timezone.now()
        proposal = propose_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            previous_document_id=orig_doc.pk,
            operation_id=uuid4(),
            reason="Test durée commerciale exacte",
            quantities={item.pk: 300},
            actor=actor,
        )
        issuance = issue_preconfirmation_revision(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
        )
        issued_doc = issuance.issued_document
        issued_doc.refresh_from_db()
        assert issued_doc.valid_until is not None
        assert issued_doc.valid_until <= before + timedelta(days=validity_days, minutes=1)
        assert issued_doc.valid_until >= before + timedelta(days=validity_days - 1)

        ts_req = create_preconfirmation_titansign_request(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
        )
        expires_at = datetime.fromisoformat(ts_req["expires_at"])
        assert expires_at <= issued_doc.valid_until
        assert expires_at > before + timedelta(hours=12)
    finally:
        with connections["default"].cursor() as cursor:
            cursor.execute("SET search_path TO public")
            cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')

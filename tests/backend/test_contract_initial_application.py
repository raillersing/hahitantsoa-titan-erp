"""Isolated database qualification of the paper-review to initial marker transition."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import connection, connections
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.contract_hahitantsoa_amendment import apply_hahitantsoa_approved_amendment
from apps.documents.contract_initial_application import apply_initial_approved_paper_contract
from apps.documents.contract_scan_review import review_paper_contract_scan
from apps.documents.contract_titan_amendment import (
    apply_titan_approved_amendment,
    prepare_titan_signed_amendment,
)
from apps.documents.contract_workflow import project_contract_documents
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
    UploadedAttachment,
)
from apps.documents.runtime import DocumentRuntimeGenerationError, generate_document_instance_html
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    create_document_instance_from_reservation_draft,
    generate_document_instance_pdf,
)
from apps.hahitantsoa.commercial_terms import get_hahitantsoa_commercial_terms
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.hahitantsoa.services import (
    apply_hahitantsoa_event_draft_amendment_request,
    create_hahitantsoa_event_draft_amendment_request,
    mark_hahitantsoa_event_draft_contract_signed,
)
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.payments.models import Payment, PaymentMethod
from apps.payments.services import record_confirmed_deposit
from apps.reservations.amendments import create_reservation_draft_amendment
from apps.reservations.confirmation import mark_reservation_draft_contract_signed
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "scope,confirmed_titan", [("titan", False), ("titan", True), ("hahitantsoa", False)]
)
@pytest.mark.parametrize("origin", ["prepared", "proforma", "new"])
def test_initial_paper_application_atomic_and_idempotent(
    scope, confirmed_titan, origin, tmp_path, monkeypatch, settings, django_user_model
):
    def prepare_concurrently(url, body):
        if origin != "new" or connection.vendor != "postgresql":
            return api.post(url, body, format="json")
        barrier = Barrier(2)

        def submit():
            try:
                client = APIClient()
                client.force_authenticate(user=actor)
                barrier.wait(timeout=10)
                return client.post(url, body, format="json")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = (executor.submit(submit) for _ in range(2))
            response, duplicate = first.result(timeout=90), second.result(timeout=90)
        assert response.status_code == duplicate.status_code == 201
        assert response.data == duplicate.data
        return response

    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    actor = django_user_model.objects.create_user(username="apply-staff", is_staff=True)
    reviewer = django_user_model.objects.create_user(username="apply-reviewer", is_staff=True)
    customer = Customer.objects.create(display_name="Application fixture")
    start = timezone.now() + timedelta(days=10)
    fields = {
        "customer": customer,
        "start_at": start,
        "end_at": start + timedelta(hours=8),
        "total_amount": Decimal("100.00"),
        "required_deposit_amount": Decimal("25.00"),
    }
    if scope == "titan":
        draft = ReservationDraft.objects.create(subtotal_amount=Decimal("100.00"), **fields)
        item = InventoryItem.objects.create(
            name="Fixture item", kind="material", reported_inventory_quantity=100
        )
        ReservationDraftLine.objects.create(
            reservation_draft=draft,
            inventory_item=item,
            quantity=1,
            unit_rental_price=Decimal("100.00"),
        )
        owner = {"reservation_draft": draft}
        key, kind = "titan.material_contract.v1", "material_contract"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            event_name="Fixture", space_rental_amount=Decimal("100.00"), **fields
        )
        owner = {"hahitantsoa_event_draft": draft}
        key, kind = "hahitantsoa.contract.v1", "contract"
    if scope == "titan":
        proforma = create_document_instance_from_reservation_draft(
            reservation_draft=draft, template_key="titan.proforma.v1", actor=actor
        )
    else:
        proforma = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=draft, template_key="hahitantsoa.proforma.v1", actor=actor
        )
    generated = generate_document_instance_html(document_instance=proforma, actor=actor)
    proforma = generate_document_instance_pdf(
        document_instance=generated.document_instance, actor=actor
    )
    original_proforma_digest = proforma.pdf_content_checksum

    document = None
    payload = {}
    if origin == "prepared":
        document = DocumentInstance.objects.create(
            **owner,
            customer=customer,
            template_key=key,
            template_version="v1",
            template_label="Fixture",
            business_scope=scope,
            document_type=kind,
            document_reference="TEST-INITIAL-APPLY",
            valid_until=timezone.now() + timedelta(days=15),
            reservation_public_reference=draft.public_reference,
            reservation_status=draft.status,
            customer_display_name=customer.display_name,
        )
        payload = {"document_id": str(document.pk)}
    elif origin == "proforma":
        payload = {"proforma_id": str(proforma.pk)}
    if origin == "new":
        settings.TITAN_CONTRACT_VALIDITY_DAYS = 24
    api = APIClient()
    api.force_authenticate(user=actor)
    prepare_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/prepare-initial/"
    disabled = api.post(prepare_url, payload, format="json")
    assert disabled.status_code == 404
    with monkeypatch.context() as patch:
        patch.setattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", True, raising=False)
        patch.setattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", True, raising=False)
        workflow_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/workflow/"
        assert api.get(workflow_url).data["initial_proposal_enabled"] is True
        if document is not None:
            with pytest.raises(DocumentRuntimeGenerationError, match="parcours versionné"):
                generate_document_instance_html(document_instance=document, actor=actor)
        if origin == "proforma":
            count_before = draft.document_instances.count()
            legacy_create_url = (
                f"/api/v1/documents/reservation-drafts/{draft.pk}/instances/"
                if scope == "titan"
                else f"/api/v1/hahitantsoa/event-drafts/{draft.pk}/documents/"
            )
            legacy_create = api.post(legacy_create_url, {"template_key": key}, format="json")
            assert legacy_create.status_code == 400
            assert legacy_create.data["code"] == "bound_contract_generation_required"
            legacy_convert = api.post(
                f"/api/v1/documents/instances/{proforma.pk}/convert-to-contract/",
                format="json",
            )
            assert legacy_convert.status_code == 400
            assert legacy_convert.data["code"] == "bound_contract_generation_required"
            assert draft.document_instances.count() == count_before
        prepared = api.post(prepare_url, payload, format="json")
        assert prepared.status_code == 201
        replay = api.post(prepare_url, {}, format="json")
        assert replay.status_code == 201
        assert replay.data == prepared.data
        replay = api.post(prepare_url, payload, format="json")
        assert replay.data == prepared.data
        assert ContractRevisionProposal.objects.count() == 1
        assert api.get(workflow_url).data["has_bound_contract"] is True
        assert api.get(workflow_url).data["initial_proposal_enabled"] is False
    proposal = ContractRevisionProposal.objects.get(pk=prepared.data["proposal_id"])
    document = draft.document_instances.get(template_key=key)
    workflow_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/workflow/"
    assert api.get(workflow_url).data["amendment_mode"] == "blocked"
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    assert projection[str(document.pk)]["state"] == "proposed"
    document.refresh_from_db()
    original_digest = document.pdf_content_checksum
    original_validity = document.valid_until
    if origin != "prepared":
        days = (
            (24 if origin == "new" else 15)
            if scope == "titan"
            else get_hahitantsoa_commercial_terms().contract_validity_days
        )
        # The PDF preserves the validity fixed during preparation, before issuance.
        validity_reference = document.issued_at or document.created_at
        assert original_validity.timestamp() == pytest.approx(
            (validity_reference + timedelta(days=days)).timestamp(), abs=120
        )
    settings.TITAN_CONTRACT_VALIDITY_DAYS = 31
    with pytest.raises(DocumentRuntimeGenerationError, match="parcours versionné"):
        generate_document_instance_html(document_instance=document, actor=actor, force=True)
    retrieved = generate_document_instance_pdf(document_instance=document, actor=actor)
    assert retrieved.pk == document.pk
    assert retrieved.pdf_content_checksum == original_digest
    assert retrieved.valid_until == original_validity
    with pytest.raises(ValueError, match="approved application receipt"):
        if scope == "titan":
            mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
        else:
            mark_hahitantsoa_event_draft_contract_signed(event_draft=draft, actor=actor)
    # Deliberately synthetic attachment: only the ERP flow is under test.
    signed = b"%PDF-1.7\nmanual review test fixture only\n%%EOF"
    attachment = UploadedAttachment(
        **owner,
        customer=customer,
        category="other",
        original_name="scan.pdf",
        content_type="application/pdf",
        size_bytes=len(signed),
        sha256=sha256(signed).hexdigest(),
        created_by=actor,
        updated_by=actor,
    )
    attachment.file.save("scan.pdf", ContentFile(signed), save=False)
    attachment.save()
    review = review_paper_contract_scan(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        attachment_id=attachment.pk,
        expected_scan_sha256=attachment.sha256,
        expected_proposal_sha256=proposal.content_sha256,
        approved=True,
        compared_all_pages=True,
        signer_identity_checked=True,
        review_note="Synthetic human review fixture.",
        actor=reviewer,
    )
    args = {
        "scope": scope,
        "dossier_id": draft.pk,
        "proposal_id": proposal.pk,
        "review_id": review.pk,
        "operation_id": uuid4(),
        "actor": actor,
    }
    draft.notes = "Changed after signing"
    draft.save(update_fields=["notes"])
    with pytest.raises(ValueError, match="Business data"):
        apply_initial_approved_paper_contract(**args)
    draft.notes = ""
    draft.save(update_fields=["notes"])
    original_create = AuditEvent.objects.create

    def fail_application_audit(**kwargs):
        if kwargs.get("action") == "contract_revision_application.created":
            raise RuntimeError("fixture rollback")
        return original_create(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AuditEvent.objects, "create", fail_application_audit)
        with pytest.raises(RuntimeError, match="fixture rollback"):
            apply_initial_approved_paper_contract(**args)
    draft.refresh_from_db()
    assert draft.contract_signed_at is None
    assert ContractRevisionApplication.objects.count() == 0

    if origin == "new":
        settings.TITAN_CONTRACT_VALIDITY_DAYS = 24
    api = APIClient()
    api.force_authenticate(user=actor)
    url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{proposal.pk}/apply-initial/"
    payload = {"review_id": str(review.pk), "operation_id": str(args["operation_id"])}
    assert api.post(url, payload, format="json").status_code == 404
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True
    assert api.post(url, payload, format="json").status_code == 404
    settings.CONTRACT_INITIAL_APPLICATION_API_ENABLED = True
    comparison_url = (
        f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{proposal.pk}/{attachment.pk}/"
    )
    comparison = api.get(comparison_url)
    assert comparison.status_code == 200
    assert comparison.data["can_apply_initial"] is True
    assert comparison.data["application_receipt_id"] is None
    api.force_authenticate(user=None)
    assert api.post(url, payload, format="json").status_code in (401, 403)
    api.force_authenticate(user=actor)
    applied = api.post(url, payload, format="json")
    assert applied.status_code == 200
    assert applied.data["status"] == "contract_applied"
    assert applied["Cache-Control"] == "private, no-store"
    receipt = ContractRevisionApplication.objects.get(pk=applied.data["receipt_id"])
    replay = api.post(url, payload, format="json")
    assert replay.status_code == 200
    assert replay.data["receipt_id"] == str(receipt.pk)
    comparison = api.get(comparison_url)
    assert comparison.status_code == 200
    assert comparison.data["can_apply_initial"] is False
    assert comparison.data["application_receipt_id"] == str(receipt.pk)
    draft.refresh_from_db()
    assert receipt.proposal_id == proposal.pk
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    assert projection[str(document.pk)]["state"] == "effective"
    assert projection[str(document.pk)]["applied_at"] is not None
    assert draft.contract_signed_at is not None
    assert draft.contract_signed_by_id == actor.pk
    assert draft.status == "draft"
    assert draft.required_deposit_received_at is None
    assert not draft.payments.exists()
    assert not draft.inventory_availability_blocks.exists()
    assert apply_initial_approved_paper_contract(**args).pk == receipt.pk
    assert ContractRevisionApplication.objects.count() == 1
    with pytest.raises(ValueError, match="Replay"):
        apply_initial_approved_paper_contract(**{**args, "operation_id": uuid4()})

    def assert_revised_proforma(amendment_document_id, sequence=1):
        original = DocumentInstance.objects.get(pk=proforma.pk)
        revised = draft.document_instances.get(
            template_key=f"{scope}.proforma.v1", amendment_sequence=sequence
        )
        assert original.pdf_content_checksum == original_proforma_digest
        assert original.status in {"generated", "issued"}
        assert revised.document_reference == original.document_reference
        assert str(revised.amendment_source_document_id) == str(amendment_document_id)
        assert revised.pdf_generated_at is not None
        assert revised.pdf_content_checksum != original_proforma_digest
        assert not draft.document_instances.filter(template_key=f"{scope}.invoice.v1").exists()
        return revised

    def approve_amendment(candidate, filename):
        content = f"%PDF-1.7\nSynthetic amendment review {filename}\n%%EOF".encode()
        scan = UploadedAttachment(
            **owner,
            customer=customer,
            category="other",
            original_name=filename,
            content_type="application/pdf",
            size_bytes=len(content),
            sha256=sha256(content).hexdigest(),
            created_by=actor,
            updated_by=actor,
        )
        scan.file.save(filename, ContentFile(content), save=False)
        scan.save()
        return review_paper_contract_scan(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=candidate.pk,
            attachment_id=scan.pk,
            expected_scan_sha256=scan.sha256,
            expected_proposal_sha256=candidate.content_sha256,
            approved=True,
            compared_all_pages=True,
            signer_identity_checked=True,
            review_note="Synthetic amendment fixture.",
            actor=reviewer,
        )

    if scope == "hahitantsoa":
        recorded = record_confirmed_deposit(
            actor=actor,
            hahitantsoa_event_draft=draft,
            payment_method=PaymentMethod.CASH,
            amount=Decimal("25.00"),
            idempotency_key="fixture-hahitantsoa-deposit",
        )
        draft.refresh_from_db()
        assert draft.status == "confirmed"
        assert recorded.payment.amount == Decimal("25.00")
        request = create_hahitantsoa_event_draft_amendment_request(
            event_draft=draft,
            actor=actor,
            reason="Changement de salle et tarif négocié",
            changed_venue_name="Salle annexe",
            changed_space_rental_amount=Decimal("150.00"),
        ).amendment_request
        with pytest.raises(ValueError, match="versionné"):
            apply_hahitantsoa_event_draft_amendment_request(
                event_draft=draft, amendment_request=request, actor=actor
            )
        prepare_amend_url = (
            f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/prepare-amendment/"
        )
        request_body = {"request_id": str(request.pk)}
        assert api.post(prepare_amend_url, request_body, format="json").status_code == 404
        settings.CONTRACT_AMENDMENT_API_ENABLED = True
        assert api.get(workflow_url).data["amendment_mode"] == "versioned"
        invalid_request = {
            "request": {"reason": "Invalid candidate", "changed_rental_type": "logistics"},
            "lines": [],
        }
        assert api.post(prepare_amend_url, invalid_request, format="json").status_code == 400
        assert draft.amendment_requests.count() == 1
        operation = str(uuid4())
        new_request = {
            "operation_id": operation,
            "request": {
                "reason": "Impossible amount",
                "changed_space_rental_amount": "0.00",
                "changed_service_notes": "",
            },
            "lines": [],
        }
        assert api.post(prepare_amend_url, new_request, format="json").status_code == 409
        assert draft.amendment_requests.count() == 1
        request_body["operation_id"] = operation
        existing_request_id = request.pk
        if origin == "new":
            request_body = {
                "operation_id": operation,
                "request": {
                    "reason": "Changement de salle et tarif négocié",
                    "changed_venue_name": "Salle annexe",
                    "changed_space_rental_amount": "150.00",
                },
                "lines": [],
            }
        prepared = prepare_concurrently(prepare_amend_url, request_body)
        assert prepared.status_code == 201
        if origin == "new":
            assert draft.amendment_requests.count() == 2
            request = draft.amendment_requests.exclude(pk=existing_request_id).get()
        before = (draft.document_instances.count(), draft.amendment_requests.count())
        replay = api.post(prepare_amend_url, request_body, format="json")
        assert replay.status_code == 201
        assert replay.data == prepared.data
        other_operator = APIClient()
        other_operator.force_authenticate(user=reviewer)
        assert (
            other_operator.post(prepare_amend_url, request_body, format="json").status_code == 409
        )
        assert (draft.document_instances.count(), draft.amendment_requests.count()) == before
        conflict = api.post(prepare_amend_url, {**request_body, "corrective": True}, format="json")
        assert conflict.status_code == 409
        amendment = ContractRevisionProposal.objects.get(pk=prepared.data["proposal_id"])
        draft.refresh_from_db()
        request.refresh_from_db()
        assert draft.total_amount == Decimal("100.00")
        assert draft.venue_name != "Salle annexe"
        assert request.status == "draft"
        projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
        pending = next(
            row for row in projection.values() if row["proposal_id"] == str(amendment.pk)
        )
        assert pending["state"] == "proposed"
        assert pending["request_id"] == str(request.pk)
        assert draft.document_instances.filter(template_key=f"{scope}.proforma.v1").count() == 1
        reviewed = approve_amendment(amendment, "hahitantsoa-amendment.pdf")
        amend_args = {
            "dossier_id": draft.pk,
            "proposal_id": amendment.pk,
            "review_id": reviewed.pk,
            "operation_id": uuid4(),
            "actor": actor,
        }
        request.changed_space_rental_amount = Decimal("175.00")
        request.save(update_fields=["changed_space_rental_amount"])
        with pytest.raises(ValueError, match="request or its base"):
            apply_hahitantsoa_approved_amendment(**amend_args)
        request.changed_space_rental_amount = Decimal("150.00")
        request.save(update_fields=["changed_space_rental_amount"])
        conflict = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name="Conflict",
            venue_name="Salle annexe",
            start_at=draft.start_at,
            end_at=draft.end_at,
            status="confirmed",
            confirmed_at=timezone.now(),
            confirmed_by=actor,
        )
        with pytest.raises(ValueError, match="venue is unavailable"):
            apply_hahitantsoa_approved_amendment(**amend_args)
        conflict.delete()
        with monkeypatch.context() as patch:
            patch.setattr(AuditEvent.objects, "create", fail_application_audit)
            with pytest.raises(RuntimeError, match="fixture rollback"):
                apply_hahitantsoa_approved_amendment(**amend_args)
        draft.refresh_from_db()
        request.refresh_from_db()
        assert draft.total_amount == Decimal("100.00")
        assert request.status == "draft"
        apply_url = (
            f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{amendment.pk}/apply-amendment/"
        )
        applied = api.post(
            apply_url,
            {"review_id": str(reviewed.pk), "operation_id": str(amend_args["operation_id"])},
            format="json",
        )
        assert applied.status_code == 200
        amended = ContractRevisionApplication.objects.get(pk=applied.data["receipt_id"])
        draft.refresh_from_db()
        request.refresh_from_db()
        assert amended.predecessor_application_id == receipt.pk
        assert draft.venue_name == "Salle annexe"
        assert draft.total_amount == Decimal("150.00")
        assert draft.required_deposit_amount == Decimal("25.00")
        assert draft.status == "confirmed"
        assert request.status == "applied"
        assert request.document_instance_id is not None
        projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
        assert projection[str(document.pk)]["state"] == "superseded"
        assert projection[str(request.document_instance_id)]["state"] == "effective"
        assert api.get(workflow_url).data["effective_revision"] == 2
        assert Payment.objects.count() == 1
        assert InventoryAvailability.objects.filter(is_deleted=False).count() == 0
        assert apply_hahitantsoa_approved_amendment(**amend_args).pk == amended.pk
        v2_document_id = request.document_instance_id
        v2_proforma = assert_revised_proforma(v2_document_id)
        v3_request = create_hahitantsoa_event_draft_amendment_request(
            event_draft=draft,
            actor=actor,
            reason="Réduction du tarif",
            changed_space_rental_amount=Decimal("125.00"),
        ).amendment_request
        v3_body = {"request_id": str(v3_request.pk)}
        previous_receipt = amended
        expected_total = Decimal("125.00")
        expected_deposit = Decimal("25.00")
        apply_again = apply_hahitantsoa_approved_amendment
    else:
        initial_block_id = None
        if confirmed_titan:
            recorded = record_confirmed_deposit(
                actor=actor,
                reservation_draft=draft,
                payment_method=PaymentMethod.CASH,
                amount=Decimal("25.00"),
                idempotency_key="fixture-titan-deposit",
            )
            draft.refresh_from_db()
            assert draft.status == "confirmed"
            assert recorded.payment.amount == Decimal("25.00")
            initial_block_id = draft.inventory_availability_blocks.get(is_deleted=False).pk
            added_item = InventoryItem.objects.create(
                name="Second fixture item",
                kind="material",
                rental_price=Decimal("100.00"),
                reported_inventory_quantity=100,
            )
        request = {
            "reason": "Deux articles au lieu d'un",
            "notes": "",
            "lines": [{"inventory_item_id": str(item.pk), "quantity": 2, "notes": ""}],
        }
        if confirmed_titan:
            request["lines"] = [
                {"inventory_item_id": str(item.pk), "quantity": 1, "notes": ""},
                {"inventory_item_id": str(added_item.pk), "quantity": 1, "notes": ""},
            ]
        with pytest.raises(ValueError, match="versionné"):
            create_reservation_draft_amendment(
                reservation_draft=draft, actor=actor, reason="Bypass"
            )
        prepare_amend_url = (
            f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/prepare-amendment/"
        )
        assert api.post(prepare_amend_url, request, format="json").status_code == 404
        settings.CONTRACT_AMENDMENT_API_ENABLED = True
        assert api.get(workflow_url).data["amendment_mode"] == "versioned"
        request_body = {**request, "operation_id": str(uuid4())}
        prepared = prepare_concurrently(prepare_amend_url, request_body)
        assert prepared.status_code == 201
        before = draft.document_instances.count()
        replay = api.post(prepare_amend_url, request_body, format="json")
        assert replay.status_code == 201
        assert replay.data == prepared.data
        assert draft.document_instances.count() == before
        conflict = api.post(
            prepare_amend_url, {**request_body, "reason": "Conflict"}, format="json"
        )
        assert conflict.status_code == 409
        amendment = ContractRevisionProposal.objects.get(pk=prepared.data["proposal_id"])
        alternative = prepare_titan_signed_amendment(
            dossier_id=draft.pk,
            request={**request, "reason": "Alternative"},
            actor=actor,
        )
        assert amendment.pk != alternative.pk
        assert amendment.revision_number == 2
        assert amendment.predecessor_id == proposal.pk
        draft.refresh_from_db()
        assert draft.total_amount == Decimal("100.00")
        assert draft.lines.get(is_deleted=False).quantity == 1
        assert draft.amendments.count() == 0
        assert draft.document_instances.filter(template_key=f"{scope}.proforma.v1").count() == 1
        assert InventoryAvailability.objects.count() == int(confirmed_titan)

        reviewed = approve_amendment(amendment, "amendment.pdf")
        other_review = approve_amendment(alternative, "alternative.pdf")
        amend_args = {
            "dossier_id": draft.pk,
            "proposal_id": amendment.pk,
            "review_id": reviewed.pk,
            "operation_id": uuid4(),
            "actor": actor,
        }
        conflict = InventoryAvailability.objects.create(
            inventory_item=item,
            status="reserved",
            start_at=draft.start_at,
            end_at=draft.end_at,
        )
        with pytest.raises(ValueError, match="unavailable"):
            apply_titan_approved_amendment(**amend_args)
        conflict.delete()
        if confirmed_titan:
            with pytest.raises(ValueError, match="Increased deposit"):
                apply_titan_approved_amendment(**amend_args)
            draft.refresh_from_db()
            assert draft.total_amount == Decimal("100.00")
            assert draft.inventory_availability_blocks.get(is_deleted=False).pk == initial_block_id
            assert Payment.objects.count() == 1
            # Record an actual second payment through the existing payment service.
            topup = record_confirmed_deposit(
                actor=actor,
                reservation_draft=draft,
                payment_method=PaymentMethod.CASH,
                amount=Decimal("25.00"),
                idempotency_key="fixture-titan-topup",
            )
            assert topup.payment.amount == Decimal("25.00")
        with monkeypatch.context() as patch:
            patch.setattr(AuditEvent.objects, "create", fail_application_audit)
            with pytest.raises(RuntimeError, match="fixture rollback"):
                apply_titan_approved_amendment(**amend_args)
        draft.refresh_from_db()
        assert draft.total_amount == Decimal("100.00")
        assert draft.amendments.count() == 0
        if confirmed_titan:
            assert draft.inventory_availability_blocks.get(is_deleted=False).pk == initial_block_id

        apply_url = (
            f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{amendment.pk}/apply-amendment/"
        )
        applied = api.post(
            apply_url,
            {"review_id": str(reviewed.pk), "operation_id": str(amend_args["operation_id"])},
            format="json",
        )
        assert applied.status_code == 200
        amended_receipt = ContractRevisionApplication.objects.get(pk=applied.data["receipt_id"])
        draft.refresh_from_db()
        assert amended_receipt.predecessor_application_id == receipt.pk
        assert draft.total_amount == Decimal("200.00")
        assert draft.required_deposit_amount == Decimal("50.00")
        if confirmed_titan:
            assert draft.lines.filter(is_deleted=False).count() == 2
            assert set(
                draft.inventory_availability_blocks.filter(is_deleted=False).values_list(
                    "inventory_item_id", flat=True
                )
            ) == {item.pk, added_item.pk}
            assert InventoryAvailability.objects.get(pk=initial_block_id).is_deleted
        else:
            assert draft.lines.get(is_deleted=False).quantity == 2
        assert draft.amendments.get().document_instance_id is not None
        projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
        states = {row["proposal_id"]: row["state"] for row in projection.values()}
        assert states == {
            str(proposal.pk): "superseded",
            str(amendment.pk): "effective",
            str(alternative.pk): "obsolete",
        }
        assert api.get(workflow_url).data["effective_revision"] == 2
        assert draft.status == ("confirmed" if confirmed_titan else "draft")
        assert Payment.objects.count() == (2 if confirmed_titan else 0)
        assert InventoryAvailability.objects.filter(is_deleted=False).count() == (
            2 if confirmed_titan else 0
        )
        assert apply_titan_approved_amendment(**amend_args).pk == amended_receipt.pk
        with pytest.raises(ValueError, match="predecessor"):
            apply_titan_approved_amendment(
                **{
                    **amend_args,
                    "proposal_id": alternative.pk,
                    "review_id": other_review.pk,
                    "operation_id": uuid4(),
                }
            )
        v2_document_id = draft.amendments.get().document_instance_id
        v2_proforma = assert_revised_proforma(v2_document_id)
        v3_body = {
            **request,
            "reason": "Retour à un article",
            "lines": [{"inventory_item_id": str(item.pk), "quantity": 1, "notes": ""}],
        }
        previous_receipt = amended_receipt
        expected_total = Decimal("100.00")
        expected_deposit = Decimal("25.00")
        apply_again = apply_titan_approved_amendment

    # Exercise a second effective amendment, not merely an unsigned proposal chain.
    v2_digest = DocumentInstance.objects.get(pk=v2_document_id).pdf_content_checksum
    v2_proforma_digest = v2_proforma.pdf_content_checksum
    payments_before = list(
        draft.payments.order_by("pk").values_list("pk", "amount", "payment_status")
    )
    old_total = draft.total_amount
    active_blocks_before = list(
        InventoryAvailability.objects.filter(**owner, is_deleted=False)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    prepared_v3 = api.post(prepare_amend_url, v3_body, format="json")
    assert prepared_v3.status_code == 201
    v3 = ContractRevisionProposal.objects.get(pk=prepared_v3.data["proposal_id"])
    assert v3.revision_number == 3
    assert v3.predecessor_id == amendment.pk
    draft.refresh_from_db()
    assert draft.total_amount == old_total
    assert api.get(workflow_url).data["effective_revision"] == 2
    assert draft.document_instances.filter(template_key=f"{scope}.proforma.v1").count() == 2
    assert (
        list(
            InventoryAvailability.objects.filter(**owner, is_deleted=False)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        == active_blocks_before
    )

    v3_review = approve_amendment(v3, "amendment-v3.pdf")
    comparison = api.get(
        f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{v3.pk}/{v3_review.attachment_id}/"
    )
    assert comparison.status_code == 200
    projection = comparison.data["financial_projection"]
    assert Decimal(projection["effective_contract_total"]) == old_total
    assert Decimal(projection["proposed_total"]) == expected_total
    assert projection["requires_review"] is False
    assert Decimal(projection["commercial_received"]) == sum(
        (amount for _, amount, _ in payments_before), Decimal("0.00")
    )
    v3_args = {
        "dossier_id": draft.pk,
        "proposal_id": v3.pk,
        "review_id": v3_review.pk,
        "operation_id": uuid4(),
        "actor": actor,
    }
    with monkeypatch.context() as patch:
        patch.setattr(AuditEvent.objects, "create", fail_application_audit)
        with pytest.raises(RuntimeError, match="fixture rollback"):
            apply_again(**v3_args)
    draft.refresh_from_db()
    assert draft.total_amount == old_total
    assert api.get(workflow_url).data["effective_revision"] == 2
    assert draft.document_instances.filter(template_key=f"{scope}.proforma.v1").count() == 2
    v3_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{v3.pk}/apply-amendment/"
    v3_payload = {
        "review_id": str(v3_review.pk),
        "operation_id": str(v3_args["operation_id"]),
    }
    applied_v3 = api.post(v3_url, v3_payload, format="json")
    assert applied_v3.status_code == 200
    final_receipt = ContractRevisionApplication.objects.get(pk=applied_v3.data["receipt_id"])
    assert final_receipt.predecessor_application_id == previous_receipt.pk
    assert final_receipt.revision_number == 3
    assert apply_again(**v3_args).pk == final_receipt.pk
    draft.refresh_from_db()
    assert draft.total_amount == expected_total
    assert draft.required_deposit_amount == expected_deposit
    assert draft.start_at == start
    assert draft.end_at == fields["end_at"]
    payments_after = list(
        draft.payments.order_by("pk").values_list("pk", "amount", "payment_status")
    )
    assert payments_after == payments_before
    assert ContractRevisionApplication.objects.count() == 3
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    states = {row["proposal_id"]: row["state"] for row in projection.values()}
    assert states[str(proposal.pk)] == "superseded"
    assert states[str(amendment.pk)] == "superseded"
    assert states[str(v3.pk)] == "effective"
    with pytest.raises(ValueError, match="expired or no longer current"):
        approve_amendment(amendment, "obsolete-v2-scan.pdf")
    assert api.get(workflow_url).data["effective_revision"] == 3
    v3_document_id = next(
        document_id for document_id, row in projection.items() if row["proposal_id"] == str(v3.pk)
    )
    assert_revised_proforma(v3_document_id, sequence=2)
    assert draft.document_instances.filter(template_key=f"{scope}.proforma.v1").count() == 3
    assert DocumentInstance.objects.get(pk=v2_document_id).pdf_content_checksum == v2_digest
    v2_proforma.refresh_from_db()
    assert v2_proforma.pdf_content_checksum == v2_proforma_digest
    document.refresh_from_db()
    assert document.pdf_content_checksum == original_digest
    if scope == "titan":
        assert draft.lines.get(is_deleted=False).quantity == 1
        assert states[str(alternative.pk)] == "obsolete"
        if confirmed_titan:
            assert draft.status == "confirmed"
            assert draft.inventory_availability_blocks.get(is_deleted=False).inventory_item_id == (
                item.pk
            )
            assert (
                draft.inventory_availability_blocks.filter(
                    pk__in=active_blocks_before, is_deleted=True
                ).count()
                == 2
            )
    assert InventoryStockMovement.objects.count() == 0

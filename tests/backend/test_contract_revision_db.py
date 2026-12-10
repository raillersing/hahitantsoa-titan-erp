import json
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.contract_revision_application import inspect_application_candidate
from apps.documents.contract_revision_binding import (
    generate_amendment_render_bound_proposal,
    generate_initial_render_bound_proposal,
    get_bound_signature_target,
    prepare_initial_contract_proposal,
    verify_bound_proposal_chain,
    verify_initial_bound_proposal,
)
from apps.documents.contract_revision_content import verify_contract_revision_chain
from apps.documents.contract_revision_render import verify_contract_artifact_bytes
from apps.documents.contract_revision_snapshot import freeze_new_dossier_revision
from apps.documents.contract_scan_review import (
    resolve_approved_paper_scan,
    review_paper_contract_scan,
)
from apps.documents.contract_workflow import project_contract_documents
from apps.documents.legacy_contract_evidence import inspect_legacy_contract_documents
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    ContractScanReview,
    DocumentInstance,
    UploadedAttachment,
)
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import generate_document_instance_pdf
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryItem
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_contract_revision_helpers_use_real_models_without_writes(scope, django_assert_num_queries):
    customer = Customer.objects.create(display_name="Revision test customer")
    item = InventoryItem.objects.create(name="Revision test item", kind="material")
    start = timezone.now() + timedelta(days=10)
    kwargs = {
        "customer": customer,
        "start_at": start,
        "end_at": start + timedelta(hours=8),
        "total_amount": Decimal("100.00"),
        "required_deposit_amount": Decimal("25.00"),
    }
    if scope == "titan":
        draft = ReservationDraft.objects.create(subtotal_amount=Decimal("100.00"), **kwargs)
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=2, unit_rental_price=50
        )
        owner = {"reservation_draft": draft}
        key, kind = "titan.material_contract.v1", "material_contract"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            event_name="Revision test", logistics_amount=Decimal("100.00"), **kwargs
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=2, unit_rental_price=50
        )
        owner = {"hahitantsoa_event_draft": draft}
        key, kind = "hahitantsoa.contract.v1", "contract"
    doc = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="v1",
        template_label="Revision test",
        business_scope=scope,
        document_type=kind,
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        customer_display_name=customer.display_name,
        status="generated",
        pdf_storage_path="synthetic-test.pdf",
        pdf_generated_at=start,
        pdf_content_checksum="a" * 64,
    )
    draft.refresh_from_db()
    lines = list(draft.lines.select_related("inventory_item").filter(is_deleted=False))
    docs = list(draft.document_instances.all())
    before = draft.updated_at
    with django_assert_num_queries(0):
        snapshot = freeze_new_dossier_revision(
            scope=scope,
            draft=draft,
            lines=lines,
            terms={"caution_amount": "20.00"},
            revision=1,
            predecessor_sha256=None,
        )
        chain = verify_contract_revision_chain(
            scope=scope, dossier_id=draft.pk, revisions=[snapshot]
        )
        legacy = inspect_legacy_contract_documents(scope=scope, draft=draft, documents=docs)
    assert chain[0] == json.loads(snapshot[0])
    assert chain[0]["content"]["lines"][0]["unit_rental_price"] == "50.00"
    assert legacy["documents"][0]["document_id"] == str(doc.pk)
    assert legacy["evidence_status"] == "legacy_unverified"
    assert legacy["signature_marker"] == "missing"
    draft.refresh_from_db()
    assert draft.updated_at == before
    assert draft.lines.count() == 1
    assert draft.document_instances.count() == 1
    assert draft.contract_signed_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_new_revision_captures_prepared_document_identity(scope, django_assert_num_queries):
    customer = Customer.objects.create(display_name="Original customer")
    start = timezone.now() + timedelta(days=10)
    fields = {"customer": customer, "start_at": start, "end_at": start + timedelta(hours=8)}
    if scope == "titan":
        draft = ReservationDraft.objects.create(**fields)
        owner = {"reservation_draft": draft}
        key, kind = "titan.material_contract.v1", "material_contract"
    else:
        draft = HahitantsoaEventDraft.objects.create(event_name="Fixture", **fields)
        owner = {"hahitantsoa_event_draft": draft}
        key, kind = "hahitantsoa.contract.v1", "contract"
    document = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="v1",
        template_label="Fixture",
        business_scope=scope,
        document_type=kind,
        document_reference="TEST-CONTRACT",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        customer_display_name="Stored customer name",
        customer_contact_points_snapshot=[{"kind": "email", "value": "fixture@example.test"}],
        status="prepared",
        bank_name="Fixture bank",
    )
    draft.refresh_from_db()

    def capture():
        return freeze_new_dossier_revision(
            scope=scope,
            draft=draft,
            lines=[],
            terms={"caution_amount": "0.00"},
            revision=1,
            predecessor_sha256=None,
            prepared_document=document,
        )

    with django_assert_num_queries(0):
        frozen, digest = capture()
    document.customer_display_name = "Changed name"
    document.customer_contact_points_snapshot[0]["value"] = "changed@example.test"
    stored = json.loads(frozen)["content"]["prepared_document"]
    assert stored["document_id"] == str(document.pk)
    assert stored["customer"]["display_name"] == "Stored customer name"
    assert stored["customer"]["contact_points"][0]["value"] == "fixture@example.test"
    assert stored["bank"]["name"] == "Fixture bank"
    assert capture()[1] != digest

    document.status = "generated"
    with pytest.raises(ValueError):
        capture()
    document.status = "prepared"
    document.pdf_content_checksum = "a" * 64
    with pytest.raises(ValueError):
        capture()
    document.pdf_content_checksum = None
    document.business_scope = "hahitantsoa" if scope == "titan" else "titan"
    with pytest.raises(ValueError):
        capture()


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_runtime_capture_uses_actual_renderer_input(scope, tmp_path, monkeypatch, settings):
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    customer = Customer.objects.create(display_name="Fixture customer")
    start = timezone.now() + timedelta(days=10)
    fields = {
        "customer": customer,
        "start_at": start,
        "end_at": start + timedelta(hours=8),
        "total_amount": Decimal("100.00"),
    }
    item = InventoryItem.objects.create(name="Fixture chair", kind="material")
    if scope == "titan":
        draft = ReservationDraft.objects.create(subtotal_amount=Decimal("100.00"), **fields)
        owner = {"reservation_draft": draft}
        key, kind = "titan.material_contract.v1", "material_contract"
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=2, unit_rental_price=50
        )
    else:
        draft = HahitantsoaEventDraft.objects.create(
            event_name="Fixture", logistics_amount=Decimal("100.00"), **fields
        )
        owner = {"hahitantsoa_event_draft": draft}
        key, kind = "hahitantsoa.contract.v1", "contract"
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=2, unit_rental_price=50
        )
    document = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="v1",
        template_label="Fixture",
        business_scope=scope,
        document_type=kind,
        document_reference="TEST-RENDER",
        valid_until=timezone.now() + timedelta(days=15),
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        customer_display_name="Stored customer name",
    )
    result = generate_document_instance_html(
        document_instance=document, capture_contract_revision=True
    )
    capture = result.contract_render_capture
    assert capture["identity"]["dossier_id"] == str(draft.pk)
    assert capture["identity"]["document_id"] == str(document.pk)
    assert capture["html"]["sha256"] == result.content_checksum
    assert capture["html"]["size_bytes"] == len(result.html_content.encode())
    with storage.open(document.storage_path, "rb") as artifact:
        assert artifact.read() == result.html_content.encode()
    assert "Stored customer name" in result.html_content
    context = capture["context"]["context"]
    if scope == "hahitantsoa":
        assert context["event_draft"]["invoice_amount_decimal"] == "100.00"
        assert context["event_draft"]["access_schedule"] in {"day_before", "same_day"}
        assert context["event_draft"]["article_3_access_text"]
    else:
        assert context["reservation_draft"]["customer"]["display_name"] == "Stored customer name"
        assert context["reservation_draft"]["lines"][0]["inventory_item_name"] == "Fixture chair"
    with pytest.raises(ValueError):
        generate_document_instance_html(
            document_instance=document, force=True, capture_contract_revision=True
        )

    original_validity = document.valid_until
    original_html = result.html_content.encode()
    storage.delete(document.storage_path)
    storage.save(document.storage_path, ContentFile(original_html + b"changed"))
    with pytest.raises(ValueError, match="HTML integrity mismatch"):
        generate_document_instance_pdf(document_instance=document, contract_render_capture=capture)
    document.refresh_from_db()
    assert document.pdf_generated_at is None
    storage.delete(document.storage_path)
    storage.save(document.storage_path, ContentFile(original_html))
    issued = generate_document_instance_pdf(
        document_instance=document, contract_render_capture=capture
    )
    with storage.open(issued.pdf_storage_path, "rb") as artifact:
        pdf = artifact.read()
    evidence = verify_contract_artifact_bytes(
        document=issued, render_capture=capture, html_bytes=original_html, pdf_bytes=pdf
    )
    assert evidence["pdf"]["sha256"] == issued.pdf_content_checksum
    assert issued.valid_until == original_validity
    with pytest.raises(ValueError, match="regenerated"):
        generate_document_instance_pdf(document_instance=issued, contract_render_capture=capture)


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_initial_contract_binding_persists_immutable_evidence(
    scope, tmp_path, monkeypatch, settings, django_user_model
):
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    actor = django_user_model.objects.create_user(username="binding-staff", is_staff=True)
    customer = Customer.objects.create(display_name="Private fixture identity")
    start = timezone.now() + timedelta(days=10)
    fields = {"customer": customer, "start_at": start, "end_at": start + timedelta(hours=8)}
    if scope == "titan":
        draft = ReservationDraft.objects.create(**fields)
        owner = {"reservation_draft": draft}
        key, kind = "titan.material_contract.v1", "material_contract"
    else:
        draft = HahitantsoaEventDraft.objects.create(event_name="Fixture", **fields)
        owner = {"hahitantsoa_event_draft": draft}
        key, kind = "hahitantsoa.contract.v1", "contract"
    document = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="v1",
        template_label="Fixture",
        business_scope=scope,
        document_type=kind,
        document_reference="TEST-BINDING",
        valid_until=timezone.now() + timedelta(days=15),
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        customer_display_name=customer.display_name,
    )
    kwargs = {"scope": scope, "dossier_id": draft.pk, "document_id": document.pk}
    with pytest.raises(PermissionError):
        generate_initial_render_bound_proposal(**kwargs, actor=None)
    proposal = generate_initial_render_bound_proposal(**kwargs, actor=actor)
    document.refresh_from_db()
    draft.refresh_from_db()
    assert proposal.revision_number == 1
    assert draft.contract_signed_at is None
    assert draft.status == "draft"
    content = json.loads(bytes(proposal.canonical_content))["content"]
    assert content["artifacts"]["pdf"]["sha256"] == document.pdf_content_checksum
    snapshot = content["business_snapshot"]
    assert snapshot["customer_id"] == str(customer.pk)
    assert snapshot["terms"]["render_html_sha256"] == document.content_checksum
    assert snapshot["total_amount"] == "0.00"
    verify_kwargs = {
        "scope": scope,
        "dossier_id": draft.pk,
        "proposal_id": proposal.pk,
        "actor": actor,
    }
    assert verify_initial_bound_proposal(**verify_kwargs) == content["artifacts"]
    event = AuditEvent.objects.get(action="contract_revision_proposal.created")
    assert "Private fixture identity" not in json.dumps(event.metadata)
    with pytest.raises(ValueError):
        generate_initial_render_bound_proposal(**kwargs, actor=actor)
    assert ContractRevisionProposal.objects.count() == 1

    amendment_key, amendment_kind = (
        ("titan.material_amendment.v1", "material_amendment")
        if scope == "titan"
        else ("hahitantsoa.contract_amendment.v1", "contract_amendment")
    )

    def prepare_amendment(sequence, source):
        return DocumentInstance.objects.create(
            **owner,
            customer=customer,
            template_key=amendment_key,
            template_version="v1",
            template_label="Fixture amendment",
            business_scope=scope,
            document_type=amendment_kind,
            document_reference=f"TEST-AV-{sequence}",
            amendment_sequence=sequence,
            amendment_source_document_id=source,
            reservation_public_reference=draft.public_reference,
            reservation_status=draft.status,
            customer_display_name=customer.display_name,
        )

    def bind_amendment(amendment, predecessor):
        return generate_amendment_render_bound_proposal(
            scope=scope,
            dossier_id=draft.pk,
            document_id=amendment.pk,
            predecessor_id=predecessor.pk,
            actor=actor,
        )

    wrong = prepare_amendment(2, document.pk)
    with pytest.raises(ValueError, match="next sequence"):
        bind_amendment(wrong, proposal)
    foreign_source = prepare_amendment(1, wrong.pk)
    with pytest.raises(ValueError, match="root contract"):
        bind_amendment(foreign_source, proposal)
    second_document = prepare_amendment(1, document.pk)
    original_end = draft.end_at
    draft.end_at += timedelta(hours=1)
    draft.save(update_fields=["end_at"])
    with pytest.raises(ValueError, match="cannot change"):
        bind_amendment(second_document, proposal)
    draft.end_at = original_end
    draft.save(update_fields=["end_at"])
    second = bind_amendment(second_document, proposal)
    third_document = prepare_amendment(2, document.pk)
    third = bind_amendment(third_document, second)
    assert [second.revision_number, third.revision_number] == [2, 3]
    chain_kwargs = {
        "scope": scope,
        "dossier_id": draft.pk,
        "proposal_id": third.pk,
        "actor": actor,
    }
    chain = verify_bound_proposal_chain(**chain_kwargs)
    target = get_bound_signature_target(**chain_kwargs)
    assert target["content_sha256"] == third.content_sha256
    assert target["predecessor_sha256"] == second.content_sha256
    assert target["revision"] == 3
    assert target["document_id"] == str(third_document.pk)
    assert target["unsigned_pdf_sha256"] == chain[-1]["pdf"]["sha256"]
    with pytest.raises(PermissionError):
        get_bound_signature_target(**{**chain_kwargs, "actor": None})
    assert [row["identity"]["document_id"] for row in chain] == [
        str(document.pk),
        str(second_document.pk),
        str(third_document.pk),
    ]
    # Synthetic trusted-verifier fixtures qualify ERP checks, not real signatures.
    signed = b"%PDF-1.7\nfixture only\n%%EOF"
    digest = sha256(signed).hexdigest()

    def application_args(revision):
        scoped = {**chain_kwargs, "proposal_id": revision.pk}
        return {
            **scoped,
            "operation_id": uuid4(),
            "signed_pdf_bytes": signed,
            "verified_claims": {
                **get_bound_signature_target(**scoped),
                "provider": "synthetic-verifier",
                "proof_id": str(uuid4()),
                "signed_pdf_sha256": digest,
            },
        }

    def record_fixture(revision, args, predecessor=None):
        return ContractRevisionApplication.objects.create(
            **owner,
            proposal=revision,
            revision_number=revision.revision_number,
            predecessor_application=predecessor,
            operation_id=args["operation_id"],
            provider=args["verified_claims"]["provider"],
            proof_id=args["verified_claims"]["proof_id"],
            signed_pdf_sha256=digest,
            applied_by=actor,
        )

    reviewer = django_user_model.objects.create_user(username="paper-reviewer", is_staff=True)

    def upload_scan(content):
        attachment = UploadedAttachment(
            **owner,
            customer=customer,
            category="other",
            original_name="scan.pdf",
            content_type="application/pdf",
            size_bytes=len(content),
            sha256=sha256(content).hexdigest(),
            created_by=actor,
            updated_by=actor,
        )
        attachment.file.save("scan.pdf", ContentFile(content), save=False)
        attachment.save()
        return attachment

    scan = upload_scan(signed)
    scan_args = {
        "scope": scope,
        "dossier_id": draft.pk,
        "proposal_id": proposal.pk,
        "attachment_id": scan.pk,
        "expected_scan_sha256": scan.sha256,
        "expected_proposal_sha256": proposal.content_sha256,
        "approved": True,
        "compared_all_pages": True,
        "signer_identity_checked": True,
        "review_note": "Synthetic test review, not a real signature.",
        "actor": reviewer,
    }
    with pytest.raises(PermissionError, match="uploader"):
        review_paper_contract_scan(**{**scan_args, "actor": actor})
    with pytest.raises(ValueError, match="page comparison"):
        review_paper_contract_scan(**{**scan_args, "compared_all_pages": False})
    with pytest.raises(ValueError, match="displayed version"):
        review_paper_contract_scan(**{**scan_args, "expected_scan_sha256": "a" * 64})
    with storage.open(document.pdf_storage_path, "rb") as original:
        unsigned = upload_scan(original.read())
    with pytest.raises(ValueError, match="unsigned original"):
        review_paper_contract_scan(**{**scan_args, "attachment_id": unsigned.pk})
    rejected_scan = upload_scan(signed)
    rejected = review_paper_contract_scan(
        **{**scan_args, "attachment_id": rejected_scan.pk, "approved": False}
    )
    resolve_args = {
        "scope": scope,
        "dossier_id": draft.pk,
        "proposal_id": proposal.pk,
        "actor": reviewer,
    }
    with pytest.raises(ValueError, match="not approved"):
        resolve_approved_paper_scan(**resolve_args, review_id=rejected.pk)
    api = APIClient()
    url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{proposal.pk}/{scan.pk}/"
    api.force_authenticate(user=reviewer)
    assert api.get(url).status_code == 404
    targets_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/targets/"
    assert api.get(targets_url).status_code == 404
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True
    targets = api.get(targets_url)
    assert targets.status_code == 200
    assert targets["Cache-Control"] == "private, no-store"
    assert [row["proposal_id"] for row in targets.data] == [
        str(third.pk),
        str(second.pk),
        str(proposal.pk),
    ]
    api.force_authenticate(user=None)
    assert api.get(url).status_code in (401, 403)
    api.force_authenticate(user=actor)
    assert api.get(url).data["can_review"] is False
    api.force_authenticate(user=reviewer)
    preview = api.get(url)
    assert preview.status_code == 200
    assert preview["Cache-Control"] == "private, no-store"
    assert preview.data["scan_sha256"] == digest
    assert preview.data["proposal_sha256"] == proposal.content_sha256
    assert preview.data["review_status"] == "pending"
    assert preview.data["can_review"] is True
    body = {
        key: value
        for key, value in scan_args.items()
        if key not in {"scope", "dossier_id", "proposal_id", "attachment_id", "actor"}
    }
    stale = api.post(url, {**body, "expected_scan_sha256": "a" * 64}, format="json")
    assert stale.status_code == 409
    # Advancing the clock must not mutate the immutable document validity.
    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.documents.contract_scan_review.timezone.now",
            lambda: document.valid_until + timedelta(seconds=1),
        )
        expired = api.get(url)
        assert expired.status_code == 200
        assert expired.data["can_review"] is False
        projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
        assert projection[str(document.pk)]["state"] == "obsolete"
        assert expired.data["can_apply_initial"] is False
        assert api.post(url, body, format="json").status_code == 409
        assert not ContractScanReview.objects.filter(attachment=scan).exists()
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    assert projection[str(document.pk)]["state"] == "proposed"
    response = api.post(url, body, format="json")
    assert response.status_code == 201
    assert response.data["review_status"] == "approved"
    review = ContractScanReview.objects.get(pk=response.data["review_id"])
    assert api.delete(f"/api/v1/documents/attachments/{scan.pk}/").status_code == 409
    with pytest.raises(IntegrityError), transaction.atomic():
        UploadedAttachment.objects.filter(pk=scan.pk).update(is_deleted=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        UploadedAttachment.objects.filter(pk=scan.pk).update(sha256="b" * 64)
    scan.refresh_from_db()
    assert not scan.is_deleted
    assert scan.sha256 == digest
    with pytest.raises(ValueError, match="already been reviewed"):
        review_paper_contract_scan(**scan_args)
    duplicate_scan = upload_scan(signed)
    with pytest.raises(ValueError, match="already been approved"):
        review_paper_contract_scan(**{**scan_args, "attachment_id": duplicate_scan.pk})
    claims, scan_bytes = resolve_approved_paper_scan(**resolve_args, review_id=review.pk)
    assert claims["provider"] == "manual_paper_scan"
    assert claims["signed_pdf_sha256"] == digest
    assert scan_bytes == signed
    manual_args = {
        **resolve_args,
        "operation_id": uuid4(),
        "verified_claims": claims,
        "signed_pdf_bytes": scan_bytes,
    }
    assert (
        inspect_application_candidate(**manual_args)["disposition"]
        == "requires_transactional_application"
    )
    assert ContractRevisionApplication.objects.count() == 0
    assert ContractScanReview.objects.count() == 2
    scan.file.storage.delete(scan.file.name)
    scan.file.storage.save(scan.file.name, ContentFile(signed + b"\nchanged"))
    with pytest.raises(ValueError):
        inspect_application_candidate(**manual_args)

    first_args = application_args(proposal)
    third_args = application_args(third)
    with pytest.raises(ValueError, match="predecessor"):
        inspect_application_candidate(**third_args)
    assert (
        inspect_application_candidate(**first_args)["disposition"]
        == "requires_transactional_application"
    )
    assert ContractRevisionApplication.objects.count() == 0
    first_receipt = record_fixture(proposal, first_args)
    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.documents.contract_workflow.timezone.now",
            lambda: document.valid_until + timedelta(seconds=1),
        )
        projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
        assert projection[str(document.pk)]["state"] == "effective"
    replay = inspect_application_candidate(**first_args)
    assert replay["disposition"] == "recorded_replay"
    assert replay["receipt_id"] == str(first_receipt.pk)
    with pytest.raises(ValueError, match="Replay"):
        inspect_application_candidate(**{**first_args, "operation_id": uuid4()})
    second_args = application_args(second)
    with pytest.raises(ValueError, match="already recorded"):
        inspect_application_candidate(**{**second_args, "operation_id": first_args["operation_id"]})
    second_receipt = record_fixture(second, second_args, first_receipt)
    assert (
        inspect_application_candidate(**third_args)["disposition"]
        == "requires_transactional_application"
    )
    assert ContractRevisionApplication.objects.count() == 2
    assert second_receipt.predecessor_application_id == first_receipt.pk
    with pytest.raises(ValueError, match="predecessor"):
        inspect_application_candidate(**first_args)
    draft.refresh_from_db()
    assert draft.contract_signed_at is None
    assert draft.status == "draft"
    storage.delete(document.pdf_storage_path)
    storage.save(document.pdf_storage_path, ContentFile(b"%PDF-1.7 changed\n%%EOF"))
    with pytest.raises(ValueError, match="PDF integrity mismatch"):
        verify_initial_bound_proposal(**verify_kwargs)
    with pytest.raises(ValueError, match="PDF integrity mismatch"):
        verify_bound_proposal_chain(**chain_kwargs)
    with pytest.raises(ValueError, match="PDF integrity mismatch"):
        get_bound_signature_target(**chain_kwargs)


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("approved_old", [False, True])
@pytest.mark.parametrize("expired", [False, True])
def test_replace_unsigned_initial_proposal(
    scope, approved_old, expired, tmp_path, monkeypatch, settings, django_user_model
):
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True
    settings.CONTRACT_INITIAL_APPLICATION_API_ENABLED = True
    actor = django_user_model.objects.create_user(username="replacement-staff", is_staff=True)
    customer = Customer.objects.create(display_name="Replacement fixture")
    start = timezone.now() + timedelta(days=20)
    fields = {
        "customer": customer,
        "start_at": start,
        "end_at": start + timedelta(hours=8),
        "total_amount": Decimal("100.00"),
        "required_deposit_amount": Decimal("25.00"),
    }
    if scope == "titan":
        draft = ReservationDraft.objects.create(subtotal_amount=Decimal("100.00"), **fields)
        item = InventoryItem.objects.create(name="Replacement material", kind="material")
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

    def prepared(reference, validity):
        return DocumentInstance.objects.create(
            **owner,
            customer=customer,
            template_key=key,
            template_version="v1",
            template_label="Fixture",
            business_scope=scope,
            document_type=kind,
            document_reference=reference,
            valid_until=validity,
            reservation_public_reference=draft.public_reference,
            reservation_status=draft.status,
            customer_display_name=customer.display_name,
        )

    document = prepared("TEST-OLD", timezone.now() + timedelta(days=1))
    args = {"scope": scope, "dossier_id": draft.pk, "actor": actor}
    original = prepare_initial_contract_proposal(**args, document_id=document.pk)
    document.refresh_from_db()
    old_digest = document.pdf_content_checksum
    old_content = bytes(original.canonical_content)
    with storage.open(document.pdf_storage_path, "rb") as source:
        old_pdf = source.read()
    replacement = prepared("TEST-NEW", timezone.now() + timedelta(days=15))
    body = {
        "replace_proposal_id": str(original.pk),
        "replacement_reason": "Voluntary replacement of unsigned proposal",
        "document_id": str(replacement.pk),
    }
    api = APIClient()
    api.force_authenticate(user=actor)
    url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/prepare-initial/"
    reviewer = django_user_model.objects.create_user(username="replacement-reviewer", is_staff=True)

    def approve(proposal, label):
        signed = f"%PDF-1.7\nSynthetic replacement {label}\n%%EOF".encode()
        attachment = UploadedAttachment(
            **owner,
            customer=customer,
            category="other",
            original_name=f"{label}.pdf",
            content_type="application/pdf",
            size_bytes=len(signed),
            sha256=sha256(signed).hexdigest(),
            created_by=actor,
            updated_by=actor,
        )
        attachment.file.save(attachment.original_name, ContentFile(signed), save=False)
        attachment.save()
        return review_paper_contract_scan(
            **{**args, "actor": reviewer},
            proposal_id=proposal.pk,
            attachment_id=attachment.pk,
            expected_scan_sha256=attachment.sha256,
            expected_proposal_sha256=proposal.content_sha256,
            approved=True,
            compared_all_pages=True,
            signer_identity_checked=True,
            review_note="Synthetic fixture",
        )

    if approved_old:
        approve(original, "old")
    if expired:
        frozen_now = document.valid_until + timedelta(seconds=1)
        monkeypatch.setattr("django.utils.timezone.now", lambda: frozen_now)
    unchanged = api.post(url, {}, format="json")
    if expired:
        assert unchanged.status_code == 409
    else:
        assert unchanged.status_code == 201
        assert unchanged.data["proposal_id"] == str(original.pk)
    if approved_old:
        assert api.post(url, body, format="json").status_code == 409
        targets = api.get(f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/targets/")
        assert all("can_request_initial_replacement" not in row for row in targets.data)
        document.refresh_from_db()
        assert document.status in ("generated", "issued")
        assert ContractRevisionProposal.objects.count() == 1
        assert ContractRevisionApplication.objects.count() == 0
        return
    with monkeypatch.context() as patch:
        original_audit = AuditEvent.objects.create

        def fail_replacement_audit(**kwargs):
            if kwargs.get("action") == "contract_revision_proposal.replaced":
                raise RuntimeError("fixture replacement rollback")
            return original_audit(**kwargs)

        patch.setattr(AuditEvent.objects, "create", fail_replacement_audit)
        with pytest.raises(RuntimeError, match="fixture replacement rollback"):
            prepare_initial_contract_proposal(
                **args,
                replace_proposal_id=original.pk,
                replacement_reason=body["replacement_reason"],
                document_id=replacement.pk,
            )
    document.refresh_from_db()
    replacement.refresh_from_db()
    assert document.status in ("generated", "issued")
    assert replacement.status == "prepared"
    assert ContractRevisionProposal.objects.count() == 1
    response = api.post(url, body, format="json")
    assert response.status_code == 201, response.data
    new = ContractRevisionProposal.objects.get(pk=response.data["proposal_id"])
    assert new.revision_number == 1
    assert new.predecessor_id is None
    assert new.pk != original.pk
    assert api.post(url, body, format="json").data == response.data
    assert api.post(url, {}, format="json").data == response.data
    changed_retry = api.post(url, {**body, "replacement_reason": "Different"}, format="json")
    assert changed_retry.status_code == 409
    document.refresh_from_db()
    replacement.refresh_from_db()
    original.refresh_from_db()
    assert document.status == "voided"
    assert document.pdf_content_checksum == old_digest
    assert bytes(original.canonical_content) == old_content
    with storage.open(document.pdf_storage_path, "rb") as source:
        assert source.read() == old_pdf
    assert replacement.document_reference != document.document_reference
    assert replacement.pdf_content_checksum != old_digest
    with pytest.raises(ValueError):
        get_bound_signature_target(**args, proposal_id=original.pk)
    target = get_bound_signature_target(**args, proposal_id=new.pk)
    assert target["document_id"] == str(replacement.pk)
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    assert projection[str(document.pk)]["state"] == "obsolete"
    assert projection[str(replacement.pk)]["state"] == "proposed"
    targets = api.get(f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/targets/")
    assert [row["proposal_id"] for row in targets.data] == [str(new.pk)]
    assert ContractRevisionProposal.objects.count() == 2
    assert ContractRevisionApplication.objects.count() == 0
    assert not draft.payments.exists()
    pdf_url = f"/api/v1/documents/instances/{document.pk}/pdf/"
    assert api.get(pdf_url).status_code == 404
    historical = api.get(pdf_url, {"history": "1"})
    assert historical.status_code == 200
    assert b"".join(historical.streaming_content) == old_pdf
    assert historical["Cache-Control"] == "private, no-store, no-transform"
    assert historical["Content-Disposition"].startswith("attachment;")
    third_body = {
        "replace_proposal_id": str(new.pk),
        "replacement_reason": "Second voluntary replacement",
    }
    third = prepare_initial_contract_proposal(
        **args, replace_proposal_id=new.pk, replacement_reason=third_body["replacement_reason"]
    )
    third_response = api.post(url, third_body, format="json")
    assert third_response.status_code == 201, third_response.data
    assert third_response.data["proposal_id"] == str(third.pk)
    assert api.post(url, body, format="json").status_code == 409
    third_document_id = get_bound_signature_target(**args, proposal_id=third.pk)["document_id"]
    replacement.refresh_from_db()
    assert replacement.status == "voided"
    assert [
        row["proposal_id"]
        for row in api.get(f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/targets/").data
    ] == [str(third.pk)]
    assert ContractRevisionProposal.objects.count() == 3
    review = approve(third, "third")
    apply_url = f"/api/v1/documents/contract-scans/{scope}/{draft.pk}/{third.pk}/apply-initial/"
    applied = api.post(
        apply_url,
        {"review_id": str(review.pk), "operation_id": str(uuid4())},
        format="json",
    )
    assert applied.status_code == 200, applied.data
    receipt = ContractRevisionApplication.objects.get(pk=applied.data["receipt_id"])
    assert receipt.proposal_id == third.pk
    draft.refresh_from_db()
    assert draft.contract_signed_at is not None
    assert not draft.payments.exists()
    projection = project_contract_documents(scope=scope, dossier_id=draft.pk)
    assert projection[str(document.pk)]["state"] == "obsolete"
    assert projection[str(replacement.pk)]["state"] == "obsolete"
    assert projection[third_document_id]["state"] == "effective"
    api.force_authenticate(user=None)
    assert api.get(pdf_url, {"history": "1"}).status_code in (401, 403)
    api.force_authenticate(user=actor)
    storage.delete(document.pdf_storage_path)
    storage.save(document.pdf_storage_path, ContentFile(b"%PDF-1.7 tampered\n%%EOF"))
    assert api.get(pdf_url, {"history": "1"}).status_code == 404

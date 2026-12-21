from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, PreconfirmationContractRevision
from apps.documents.preconfirmation_revision import (
    abandon_preconfirmation_revision,
    propose_preconfirmation_revision,
)
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("use_api", [False, True])
def test_revision_proposal_preserves_signed_terms_and_refuses_duplicate(
    scope, django_user_model, settings, tmp_path, use_api
):
    actor = django_user_model.objects.create_user(username="revision-operator", is_staff=True)
    customer = Customer.objects.create(display_name="Synthetic revision")
    now = timezone.now()
    start, end = now + timedelta(days=1), now + timedelta(days=2)
    common = dict(
        customer=customer,
        start_at=start,
        end_at=end,
        contract_signed_at=now,
        contract_signed_by=actor,
    )
    item = InventoryItem.objects.create(
        name="Synthetic settings", kind="article", reported_inventory_quantity=300
    )
    if scope == "titan":
        draft = ReservationDraft.objects.create(**common)
        line = ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"reservation_draft": draft}
        key = "titan.material_contract.v1"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            **common,
            event_name="Synthetic event",
            rental_type="logistics",
            required_deposit_amount=3500,
        )
        line = HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"hahitantsoa_event_draft": draft}
        key = "hahitantsoa.contract.v1"
    settings.MEDIA_ROOT = tmp_path
    pdf = b"%PDF-1.7\nsynthetic\n%%EOF"
    path = tmp_path / "synthetic-contract.pdf"
    path.write_bytes(pdf)
    contract = DocumentInstance.objects.create(
        **owner,
        template_key=key,
        status="generated",
        pdf_generated_at=now - timedelta(minutes=1),
        pdf_content_checksum=sha256(pdf).hexdigest(),
        pdf_storage_path="synthetic-contract.pdf",
    )
    request = {
        "scope": scope,
        "dossier_id": draft.pk,
        "previous_document_id": contract.pk,
        "operation_id": uuid4(),
        "reason": "Capacité révisée",
        "quantities": {item.pk: 300},
        "actor": actor,
    }

    if use_api:
        settings.PRECONFIRMATION_REVISION_ENABLED = False
        client = APIClient()
        url = f"/api/v1/documents/preconfirmation/{scope}/{draft.pk}/"
        client.force_authenticate(actor)
        assert client.get(url).status_code == 404
        settings.PRECONFIRMATION_REVISION_ENABLED = True
        client.force_authenticate(django_user_model.objects.create_user(username="unauthorized"))
        assert client.get(url).status_code == 403
        client.force_authenticate(actor)
        direct_url = (
            f"/api/v1/reservations/drafts/{draft.pk}/"
            if scope == "titan"
            else f"/api/v1/hahitantsoa/event-drafts/{draft.pk}/"
        )
        denied = client.patch(
            direct_url,
            {"lines": [{"inventory_item_id": str(item.pk), "quantity": 300}]},
            format="json",
        )
        assert denied.status_code == 400, denied.content
        message = denied.content.decode().lower()
        assert "amendment" in message if scope == "titan" else "avenant" in message
        line.refresh_from_db()
        assert line.quantity == 301

        empty = client.get(url)
        assert empty.status_code == 200
        assert empty.json()["eligible"] is True
        assert empty.json()["lines"][0]["quantity"] == 301

        payload = {
            "operation_id": str(request["operation_id"]),
            "previous_document_id": str(contract.pk),
            "reason": request["reason"],
            "lines": [{"item_id": str(item.pk), "quantity": 301}],
        }
        assert client.post(url, payload, format="json").status_code == 409
        payload["lines"][0]["quantity"] = 300
        created = client.post(url, payload, format="json")
        assert created.status_code == 200, created.content
        first = created.json()
        assert first["state"] == "active"
        assert first["has_preview"]
        assert first["proposed_terms"]["total_amount"] == "3000.00"
        expected_deposit = "750.00" if scope == "titan" else "3000.00"
        assert first["proposed_terms"]["required_deposit_amount"] == expected_deposit
        if connection.vendor == "postgresql":
            settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
            document = client.get(f"{url}{first['id']}/preview.pdf")
            assert document.status_code == 200, document.content
            assert document.content.startswith(b"%PDF-")
            assert document.content.rstrip().endswith(b"%%EOF")
            assert len(document.content) > 1000
        assert client.get(url).json()["proposals"] == [first]
        from apps.payments.services import PaymentLifecycleError, create_payment

        settings.PRECONFIRMATION_REVISION_ENABLED = False
        assert client.get(url).json()["eligible"] is False
        assert client.post(url, payload, format="json").status_code == 404
        with pytest.raises(PaymentLifecycleError, match="révision du contrat est en cours"):
            create_payment(
                **owner,
                actor=actor,
                payment_kind="deposit",
                payment_method="cash",
                amount=100,
            )
        assert (
            client.post(
                f"/api/v1/documents/preconfirmation/{scope}/{uuid4()}/{first['id']}/abandon/",
                {"reason": "Cross dossier"},
                format="json",
            ).status_code
            == 404
        )
        settings.PRECONFIRMATION_REVISION_ENABLED = True
        replacement = client.post(
            url,
            payload
            | {
                "operation_id": str(uuid4()),
                "replaces_id": first["id"],
                "reason": "Remplacement",
            },
            format="json",
        )
        assert replacement.status_code == 200, replacement.content
        assert client.post(url, payload, format="json").json()["state"] == "replaced"
        newer = DocumentInstance.objects.create(**owner, template_key=key, status="generated")
        assert client.get(url).json()["previous_document_id"] == str(newer.pk)
        settings.PRECONFIRMATION_REVISION_ENABLED = False
        target = f"{url}{replacement.json()['id']}/abandon/"
        assert (
            client.post(target, {"reason": "Abandon"}, format="json").json()["state"] == "abandoned"
        )
        assert client.get(url).status_code == 404
        settings.PRECONFIRMATION_REVISION_ENABLED = True
        assert len(client.get(url).json()["proposals"]) == 2
        assert client.post(url, payload, format="json").json()["state"] == "replaced"
        line.refresh_from_db()
        assert line.quantity == 301
        assert not draft.payments.exists()
        return

    with pytest.raises(ValueError, match="Stock insuffisant"):
        propose_preconfirmation_revision(**(request | {"quantities": {item.pk: 301}}))
    assert not PreconfirmationContractRevision.objects.exists()

    with pytest.raises(PermissionError):
        propose_preconfirmation_revision(**(request | {"actor": None}))
    with pytest.raises(ValueError, match="contrat de référence"):
        propose_preconfirmation_revision(**(request | {"previous_document_id": uuid4()}))

    path.write_bytes(pdf.replace(b"synthetic", b"altered"))
    with pytest.raises(ValueError, match="empreinte"):
        propose_preconfirmation_revision(**request)
    path.write_bytes(pdf)
    proposal = propose_preconfirmation_revision(**request)
    if connection.vendor == "postgresql":
        with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
            PreconfirmationContractRevision.objects.filter(pk=proposal.pk).update(reason="Changed")
        proposal.refresh_from_db()
        assert proposal.reason == request["reason"]
    assert propose_preconfirmation_revision(**request).pk == proposal.pk
    with pytest.raises(ValueError, match="existe déjà"):
        propose_preconfirmation_revision(**(request | {"operation_id": uuid4()}))

    replacing = request | {
        "operation_id": uuid4(),
        "replaces_id": proposal.pk,
        "quantities": {item.pk: 299},
    }
    replacement = propose_preconfirmation_revision(**replacing)
    assert proposal.closure.replacement_id == replacement.pk
    assert propose_preconfirmation_revision(**request).pk == proposal.pk
    assert propose_preconfirmation_revision(**replacing).pk == replacement.pk
    abandon = dict(
        scope=scope, dossier_id=draft.pk, proposal_id=replacement.pk, reason="Abandon", actor=actor
    )
    closure = abandon_preconfirmation_revision(**abandon)
    assert abandon_preconfirmation_revision(**abandon).pk == closure.pk
    successor = propose_preconfirmation_revision(**(request | {"operation_id": uuid4()}))
    assert successor.pk not in {proposal.pk, replacement.pk}
    assert PreconfirmationContractRevision.objects.filter(closure__isnull=True).get() == successor

    draft.refresh_from_db()
    line.refresh_from_db()
    contract.refresh_from_db()
    assert proposal.predecessor_document_id == contract.pk
    assert proposal.previous_terms["lines"][0]["quantity"] == line.quantity == 301
    assert proposal.requested_lines == {str(item.pk): 300}
    assert draft.contract_signed_at == now
    assert contract.pdf_content_checksum == sha256(pdf).hexdigest()
    assert not draft.payments.exists()
    assert not InventoryAvailability.objects.exists()
    assert not InventoryStockMovement.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_full_preconfirmation_revision_lifecycle_issue_verify_apply_pay_confirm(
    scope, django_user_model, settings, tmp_path
):
    from apps.documents.models import (
        PreconfirmationRevisionApplication,
        PreconfirmationRevisionIssuance,
    )
    from apps.documents.preconfirmation_revision import (
        apply_preconfirmation_revision,
        has_active_preconfirmation_revision,
        issue_preconfirmation_revision,
    )
    from apps.hahitantsoa.services import confirm_hahitantsoa_event_draft
    from apps.payments.services import PaymentLifecycleError, record_confirmed_deposit
    from apps.reservations.confirmation import confirm_reservation_draft

    settings.MEDIA_ROOT = tmp_path
    settings.PRECONFIRMATION_REVISION_ENABLED = True
    settings.DOCUMENT_PDF_GENERATOR_CLASS = (
        "apps.documents.pdf.WeasyPrintPDFGenerator"
        if connection.vendor == "postgresql"
        else "apps.documents.pdf.MockPDFGenerator"
    )
    actor = django_user_model.objects.create_user(username="rev-lifecycle-op", is_staff=True)
    customer = Customer.objects.create(display_name="Lifecycle Client", email="client@example.test")
    now = timezone.now()
    start, end = now + timedelta(days=2), now + timedelta(days=3)
    common = dict(
        customer=customer,
        start_at=start,
        end_at=end,
        contract_signed_at=now,
        contract_signed_by=actor,
    )
    item = InventoryItem.objects.create(
        name="Chaises Chiavari", kind="article", reported_inventory_quantity=300
    )
    if scope == "titan":
        draft = ReservationDraft.objects.create(
            **common,
            subtotal_amount=3010,
            total_amount=3010,
            required_deposit_amount=752.50,
        )
        line = ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"reservation_draft": draft}
        key = "titan.material_contract.v1"
        expected_total = "3000.00"
        expected_deposit = "750.00"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            **common,
            event_name="Gala 300",
            rental_type="logistics",
            logistics_amount=3010,
            total_amount=3010,
            required_deposit_amount=3500,
        )
        line = HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
        )
        owner = {"hahitantsoa_event_draft": draft}
        key = "hahitantsoa.contract.v1"
        expected_total = "3000.00"
        expected_deposit = "3000.00"

    orig_pdf = b"%PDF-1.7\noriginal-signed-contract\n%%EOF"
    orig_path = tmp_path / "orig-contract.pdf"
    orig_path.write_bytes(orig_pdf)
    contract = DocumentInstance.objects.create(
        **owner,
        customer=customer,
        template_key=key,
        template_version="1.0.0",
        document_type="material_contract" if scope == "titan" else "contract",
        business_scope=scope,
        reservation_public_reference=draft.public_reference,
        document_reference=f"CT-{scope.upper()}-001",
        status="generated",
        pdf_generated_at=now - timedelta(minutes=1),
        pdf_content_checksum=sha256(orig_pdf).hexdigest(),
        pdf_storage_path="orig-contract.pdf",
        valid_until=now + timedelta(days=7),
    )

    # 1. Propose revision (301 -> 300)
    proposal = propose_preconfirmation_revision(
        scope=scope,
        dossier_id=draft.pk,
        previous_document_id=contract.pk,
        operation_id=uuid4(),
        reason="Régularisation stock disponible 300",
        quantities={item.pk: 300},
        actor=actor,
    )
    assert has_active_preconfirmation_revision(scope=scope, dossier_id=draft.pk) is True
    assert proposal.proposed_terms["total_amount"] == expected_total
    assert proposal.proposed_terms["required_deposit_amount"] == expected_deposit

    # 2. Issue definitive contract PDF (no draft banner, previous untouched, dossier unchanged)
    issuance = issue_preconfirmation_revision(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
    )
    assert (
        issue_preconfirmation_revision(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
        ).pk
        == issuance.pk
    )
    issued_doc = issuance.issued_document
    assert issued_doc.pk != contract.pk
    assert issued_doc.amendment_source_document_id == contract.pk
    issued_pdf_bytes = (tmp_path / issued_doc.pdf_storage_path).read_bytes()
    assert sha256(issued_pdf_bytes).hexdigest() == issuance.pdf_sha256
    assert issued_pdf_bytes.startswith(b"%PDF-") and issued_pdf_bytes.rstrip().endswith(b"%%EOF")
    html_bytes = (tmp_path / issued_doc.storage_path).read_bytes()
    assert b"Projet de r" not in html_bytes

    # Draft remains untouched while issued-but-unsigned
    line.refresh_from_db()
    draft.refresh_from_db()
    assert line.quantity == 301
    assert str(draft.total_amount) == "3010.00"
    assert not draft.payments.exists()
    assert not InventoryAvailability.objects.exists()
    assert not InventoryStockMovement.objects.exists()

    # Payment still blocked while revision is pending signature/application
    with pytest.raises(PaymentLifecycleError, match="révision du contrat est en cours"):
        record_confirmed_deposit(
            actor=actor,
            payment_method="cash",
            amount=Decimal(expected_deposit),
            idempotency_key=f"blocked-{scope}",
            **owner,
        )

    # 3. Verify fail-closed application checks
    signed_pdf_bytes = issued_pdf_bytes.replace(b"%%EOF", b"\n%signed-proof\n%%EOF")
    signed_sha = sha256(signed_pdf_bytes).hexdigest()
    good_claims = {
        "scope": scope,
        "dossier_id": str(draft.pk),
        "document_id": str(issued_doc.pk),
        "unsigned_pdf_sha256": issuance.pdf_sha256,
        "provider": "titansign_native_visual",
        "proof_id": f"proof-{scope}-001",
        "signed_pdf_sha256": signed_sha,
    }
    op_id = uuid4()

    # Reject unsigned PDF bytes
    with pytest.raises(ValueError, match="non signé"):
        apply_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            operation_id=uuid4(),
            verified_claims=good_claims | {"signed_pdf_sha256": issuance.pdf_sha256},
            signed_pdf_bytes=issued_pdf_bytes,
            actor=actor,
        )

    # Reject stock drop between issuance and application
    item.reported_inventory_quantity = 299
    item.save(update_fields=["reported_inventory_quantity"])
    with pytest.raises(ValueError, match="Stock insuffisant"):
        apply_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            operation_id=uuid4(),
            verified_claims=good_claims,
            signed_pdf_bytes=signed_pdf_bytes,
            actor=actor,
        )
    item.reported_inventory_quantity = 300
    item.save(update_fields=["reported_inventory_quantity"])

    # Reject cross-document claim
    with pytest.raises(ValueError, match="autre document"):
        apply_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            operation_id=uuid4(),
            verified_claims=good_claims | {"document_id": str(contract.pk)},
            signed_pdf_bytes=signed_pdf_bytes,
            actor=actor,
        )

    # 4. Apply verified signed revision atomically
    application = apply_preconfirmation_revision(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        operation_id=op_id,
        verified_claims=good_claims,
        signed_pdf_bytes=signed_pdf_bytes,
        actor=actor,
    )
    assert has_active_preconfirmation_revision(scope=scope, dossier_id=draft.pk) is False

    # Idempotent replay returns exact same application
    assert (
        apply_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            operation_id=op_id,
            verified_claims=good_claims,
            signed_pdf_bytes=signed_pdf_bytes,
            actor=actor,
        ).pk
        == application.pk
    )
    # Conflicting replay rejected
    with pytest.raises(ValueError, match="preuve différente"):
        apply_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            operation_id=uuid4(),
            verified_claims=good_claims,
            signed_pdf_bytes=signed_pdf_bytes,
            actor=actor,
        )

    # Cannot abandon an already applied proposal
    with pytest.raises(ValueError, match="déjà été appliquée"):
        abandon_preconfirmation_revision(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal.pk,
            reason="Late abandon",
            actor=actor,
        )

    # Append-only DB triggers on PG
    if connection.vendor == "postgresql":
        with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
            PreconfirmationRevisionIssuance.objects.filter(pk=issuance.pk).update(pdf_size_bytes=1)
        with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
            PreconfirmationRevisionApplication.objects.filter(pk=application.pk).update(
                provider="tampered"
            )

    # Previous contract preserved untouched, live dossier updated, zero payment/stock side-effect
    contract.refresh_from_db()
    assert contract.pdf_content_checksum == sha256(orig_pdf).hexdigest()
    assert contract.status == "generated"
    line.refresh_from_db()
    draft.refresh_from_db()
    assert line.quantity == 300
    assert str(draft.total_amount) == expected_total
    assert str(draft.required_deposit_amount) == expected_deposit
    assert not draft.payments.exists()
    assert not InventoryAvailability.objects.exists()
    assert not InventoryStockMovement.objects.exists()

    # 5. Payment and confirmation REOPEN cleanly (record_confirmed_deposit auto-confirms)
    deposit_result = record_confirmed_deposit(
        actor=actor,
        payment_method="cash",
        amount=Decimal(expected_deposit),
        idempotency_key=f"reopened-{scope}",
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
                reservation_draft=confirmed, actor=actor
            ).reservation_draft
        else:
            confirmed = confirm_hahitantsoa_event_draft(
                event_draft=confirmed, actor=actor
            ).event_draft
    assert confirmed.status == "confirmed"
    assert InventoryAvailability.objects.filter(inventory_item=item).exists()


@pytest.mark.django_db
def test_preconfirmation_titansign_request_endpoint_fail_closed_when_disabled(
    django_user_model, settings, tmp_path
):
    actor = django_user_model.objects.create_user(username="ts-off-op", is_staff=True)
    customer = Customer.objects.create(display_name="TS Off Client")
    now = timezone.now()
    item = InventoryItem.objects.create(
        name="Tables", kind="article", reported_inventory_quantity=300
    )
    draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=now + timedelta(days=2),
        end_at=now + timedelta(days=3),
        contract_signed_at=now,
        contract_signed_by=actor,
    )
    ReservationDraftLine.objects.create(
        reservation_draft=draft, inventory_item=item, quantity=301, unit_rental_price=10
    )
    settings.MEDIA_ROOT = tmp_path
    settings.PRECONFIRMATION_REVISION_ENABLED = True
    settings.TITANSIGN_ENABLED = False
    settings.DOCUMENT_PDF_GENERATOR_CLASS = (
        "apps.documents.pdf.WeasyPrintPDFGenerator"
        if connection.vendor == "postgresql"
        else "apps.documents.pdf.MockPDFGenerator"
    )
    pdf = b"%PDF-1.7\norig\n%%EOF"
    (tmp_path / "c.pdf").write_bytes(pdf)
    contract = DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=customer,
        template_key="titan.material_contract.v1",
        template_version="1.0.0",
        document_type="material_contract",
        business_scope="titan",
        reservation_public_reference=draft.public_reference,
        document_reference="CT-TSOFF-001",
        status="generated",
        pdf_generated_at=now - timedelta(minutes=1),
        pdf_content_checksum=sha256(pdf).hexdigest(),
        pdf_storage_path="c.pdf",
    )
    client = APIClient()
    client.force_authenticate(actor)
    base = f"/api/v1/documents/preconfirmation/titan/{draft.pk}/"
    created = client.post(
        base,
        {
            "operation_id": str(uuid4()),
            "previous_document_id": str(contract.pk),
            "reason": "Test TS off",
            "lines": [{"item_id": str(item.pk), "quantity": 300}],
        },
        format="json",
    )
    assert created.status_code == 200
    pid = created.json()["id"]
    issued = client.post(f"{base}{pid}/issue/", {}, format="json")
    assert issued.status_code == 200
    assert issued.json()["state"] == "issued"
    assert issued.json()["issuance"]["pdf_sha256"]
    dl = client.get(f"{base}{pid}/issued.pdf")
    assert dl.status_code == 200
    assert dl["X-Document-SHA256"] == issued.json()["issuance"]["pdf_sha256"]
    ts_req = client.post(f"{base}{pid}/titansign-request/", {}, format="json")
    assert ts_req.status_code == 503

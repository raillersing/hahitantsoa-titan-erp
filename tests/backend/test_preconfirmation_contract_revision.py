from datetime import timedelta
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

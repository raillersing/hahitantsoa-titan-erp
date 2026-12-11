import sys
from datetime import timedelta

import django.core.files.storage as storage_module
import pytest
from django.core.files.storage import FileSystemStorage
from django.test import Client
from django.utils import timezone
from document_gate_fixtures import prepare_paid_dossier

import apps.documents.runtime as runtime_module
from apps.customers.models import Customer
from apps.documents.models import DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryItem

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_document_storage(tmp_path, monkeypatch):
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr(runtime_module, "default_storage", storage)
    monkeypatch.setattr(storage_module, "default_storage", storage)
    monkeypatch.setattr(sys.modules[__name__], "FileSystemStorage", FileSystemStorage)
    return storage


@pytest.fixture
def authenticated_client(django_user_model):
    client = Client()
    user = django_user_model.objects.create_user(
        username="hahitantsoa-docs-api-user",
        password="test-password",
    )
    client.force_login(user)
    client.test_user = user
    return client


def _customer() -> Customer:
    return Customer.objects.create(display_name="Hahitantsoa docs customer")


def _item() -> InventoryItem:
    return InventoryItem.objects.create(name="Shared speaker", kind="article")


def _event_draft(*, user) -> HahitantsoaEventDraft:
    start_at = timezone.now().replace(microsecond=0) + timedelta(days=1)
    end_at = start_at + timedelta(hours=4)
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Corporate launch",
        venue_name="Grand hall",
        location_details="Level 2",
        service_notes="Sound and lighting",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
        updated_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(),
        quantity=2,
        notes="Main audio line",
        created_by=user,
        updated_by=user,
    )
    return draft


def _documents_url(event_draft_id) -> str:
    return f"/api/v1/hahitantsoa/event-drafts/{event_draft_id}/documents/"


def _document_preview_url(event_draft_id, template_key: str) -> str:
    return (
        f"/api/v1/hahitantsoa/event-drafts/{event_draft_id}/documents/preview/"
        f"?template_key={template_key}"
    )


def _document_detail_url(event_draft_id, document_id) -> str:
    return f"/api/v1/hahitantsoa/event-drafts/{event_draft_id}/documents/{document_id}/"


def _document_generate_url(event_draft_id, document_id) -> str:
    return f"/api/v1/hahitantsoa/event-drafts/{event_draft_id}/documents/{document_id}/generate/"


def _document_generate_pdf_url(event_draft_id, document_id) -> str:
    return (
        f"/api/v1/hahitantsoa/event-drafts/{event_draft_id}/documents/{document_id}/generate-pdf/"
    )


def test_hahitantsoa_event_draft_document_list_create_and_generate(authenticated_client) -> None:
    draft = _event_draft(user=authenticated_client.test_user)

    create_response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.contract.v1", "notes": "Prepared contract"},
        content_type="application/json",
    )

    assert create_response.status_code == 201
    created_payload = create_response.json()
    assert created_payload["hahitantsoa_event_draft"] == str(draft.id)
    assert created_payload["reservation_draft"] is None
    assert created_payload["template_key"] == "hahitantsoa.contract.v1"
    assert created_payload["status"] == DocumentInstanceStatus.PREPARED

    list_response = authenticated_client.get(_documents_url(draft.id))
    assert list_response.status_code == 200
    assert len(list_response.json()) == 1

    detail_response = authenticated_client.get(
        _document_detail_url(draft.id, created_payload["id"])
    )
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == created_payload["id"]

    generate_response = authenticated_client.post(
        _document_generate_url(draft.id, created_payload["id"])
    )
    assert generate_response.status_code == 200
    generated_payload = generate_response.json()
    assert generated_payload["status"] == DocumentInstanceStatus.GENERATED
    assert generated_payload["storage_path"].endswith(".html")


@pytest.mark.parametrize("template_key", ["hahitantsoa.invoice.v1", "hahitantsoa.delivery_note.v1"])
def test_final_document_preview_rejects_unconfirmed_dossier(authenticated_client, template_key):
    draft = _event_draft(user=authenticated_client.test_user)
    response = authenticated_client.get(_document_preview_url(draft.id, template_key))
    assert response.status_code == 400
    assert response.json()["code"] == "document_requires_confirmed_reservation"
    assert not draft.document_instances.exists()


@pytest.mark.parametrize(
    ("state", "expected_code"),
    [
        ("draft", "document_requires_confirmed_reservation"),
        ("unpaid", "document_requires_full_payment"),
        ("paid", None),
    ],
)
def test_hahitantsoa_final_invoice_create_api_respects_payment_gate(
    authenticated_client, state, expected_code
):
    from decimal import Decimal

    from django.contrib.auth.models import Group

    from apps.payments.models import Payment
    from apps.payments.services import confirm_payment

    actor = authenticated_client.test_user
    group, _ = Group.objects.get_or_create(name="reservation_sensitive_operator")
    actor.groups.add(group)
    draft = _event_draft(user=actor)
    if state != "draft":
        now = timezone.now()
        HahitantsoaEventDraft.objects.filter(pk=draft.pk).update(
            status="confirmed",
            contract_signed_at=now,
            contract_signed_by=actor,
            required_deposit_received_at=now,
            required_deposit_received_by=actor,
            confirmed_at=now,
            confirmed_by=actor,
        )
    draft.total_amount = Decimal("100.00")
    draft.space_rental_amount = Decimal("100.00")
    draft.save(update_fields=["total_amount", "space_rental_amount"])
    draft.refresh_from_db()
    if state == "paid":
        payment = Payment.objects.create(
            hahitantsoa_event_draft=draft,
            payment_kind="balance",
            payment_method="cash",
            payment_status="pending",
            amount=draft.total_amount,
        )
        confirmed = confirm_payment(payment=payment, actor=actor).payment
        assert confirmed.receipt_document_id is not None
        assert confirmed.payment_status == "confirmed"

    response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.invoice.v1"},
        content_type="application/json",
    )
    if expected_code:
        assert response.status_code == 400
        assert response.json()["code"] == expected_code
        assert not draft.document_instances.exists()
        return

    assert response.status_code == 201, response.json()
    payload = response.json()
    assert payload["template_key"] == "hahitantsoa.invoice.v1"
    assert payload["hahitantsoa_event_draft"] == str(draft.id)
    assert payload["reservation_draft"] is None
    html_response = authenticated_client.post(_document_generate_url(draft.id, payload["id"]))
    assert html_response.status_code == 200
    pdf = authenticated_client.post(_document_generate_pdf_url(draft.id, payload["id"]))
    assert pdf.status_code == 200, pdf.json()
    detail = authenticated_client.get(_document_detail_url(draft.id, payload["id"]))
    assert detail.status_code == 200
    assert detail.json()["pdf_generated_at"]
    assert detail.json()["pdf_storage_path"]
    assert detail.json()["pdf_content_checksum"]
    assert draft.payments.count() == 1


def test_hahitantsoa_document_preview_uses_live_draft_data_without_creating_instance(
    authenticated_client,
) -> None:
    draft = _event_draft(user=authenticated_client.test_user)

    response = authenticated_client.get(_document_preview_url(draft.id, "hahitantsoa.proforma.v1"))

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert response["Cache-Control"] == "private, no-store, no-transform"
    rendered_html = response.content.decode()
    assert "Hahitantsoa docs customer" in rendered_html
    assert "Shared speaker" in rendered_html
    assert draft.public_reference + "-PF" in rendered_html
    assert "Zéro Ariary" in rendered_html
    assert draft.document_instances.count() == 0


def test_hahitantsoa_liability_release_can_be_prepared(authenticated_client) -> None:
    draft = _event_draft(user=authenticated_client.test_user)

    response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.liability_release.v1"},
        content_type="application/json",
    )

    assert response.status_code == 201
    assert response.json()["template_key"] == "hahitantsoa.liability_release.v1"
    assert response.json()["document_reference"] == draft.public_reference + "-DR"


def test_hahitantsoa_document_preview_allows_peer_user(
    authenticated_client, django_user_model
) -> None:
    draft = _event_draft(user=authenticated_client.test_user)
    other_client = Client()
    other_user = django_user_model.objects.create_user(
        username="hahitantsoa-preview-other",
        password="test-password",
    )
    other_client.force_login(other_user)

    response = other_client.get(_document_preview_url(draft.id, "hahitantsoa.contract.v1"))
    assert response.status_code == 200

    unauthenticated_client = Client()
    unauthenticated_response = unauthenticated_client.get(
        _document_preview_url(draft.id, "hahitantsoa.contract.v1")
    )
    assert unauthenticated_response.status_code in (401, 403, 404)


def test_hahitantsoa_document_preview_rejects_another_domain_template(authenticated_client) -> None:
    draft = _event_draft(user=authenticated_client.test_user)

    response = authenticated_client.get(_document_preview_url(draft.id, "titan.proforma.v1"))

    assert response.status_code == 400
    assert response.json()["code"] == "hahitantsoa_document_preview_template_not_supported"
    assert draft.document_instances.count() == 0


def test_hahitantsoa_delivery_pdf_emits_checklist_once(authenticated_client) -> None:
    from django.contrib.auth.models import Group

    # PDF issuance is a sensitive action, unlike consultation of shared drafts.
    group, _ = Group.objects.get_or_create(name="reservation_sensitive_operator")
    authenticated_client.test_user.groups.add(group)
    draft = _event_draft(user=authenticated_client.test_user)
    prepare_paid_dossier(draft, actor=authenticated_client.test_user, invoice=True)
    create_response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.delivery_note.v1"},
        content_type="application/json",
    )

    assert create_response.status_code == 201
    delivery_id = create_response.json()["id"]
    html_response = authenticated_client.post(_document_generate_url(draft.id, delivery_id))
    assert html_response.status_code == 200

    pdf_response = authenticated_client.post(_document_generate_pdf_url(draft.id, delivery_id))
    assert pdf_response.status_code == 200

    documents = authenticated_client.get(_documents_url(draft.id)).json()
    checklists = [
        document
        for document in documents
        if document["template_key"] == "hahitantsoa.preparation_sheet.v1"
    ]
    assert len(checklists) == 1
    assert checklists[0]["status"] == DocumentInstanceStatus.GENERATED


def test_hahitantsoa_proforma_uses_configured_validity_from_first_pdf_issuance(
    authenticated_client,
) -> None:
    from django.contrib.auth.models import Group

    # PDF issuance is a sensitive action, unlike consultation of shared drafts.
    group, _ = Group.objects.get_or_create(name="reservation_sensitive_operator")
    authenticated_client.test_user.groups.add(group)
    draft = _event_draft(user=authenticated_client.test_user)

    create_response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.proforma.v1", "proforma_validity_days": 30},
        content_type="application/json",
    )

    assert create_response.status_code == 201
    created_payload = create_response.json()
    assert created_payload["template_key"] == "hahitantsoa.proforma.v1"
    assert created_payload["proforma_validity_days"] == 30
    assert created_payload["issued_at"] is None
    assert created_payload["valid_until"] is None

    html_response = authenticated_client.post(
        _document_generate_url(draft.id, created_payload["id"])
    )
    assert html_response.status_code == 200

    pdf_response = authenticated_client.post(
        _document_generate_pdf_url(draft.id, created_payload["id"])
    )
    assert pdf_response.status_code == 200
    assert pdf_response.json()["status"] == DocumentInstanceStatus.ISSUED

    detail_response = authenticated_client.get(
        _document_detail_url(draft.id, created_payload["id"])
    )
    assert detail_response.status_code == 200
    issued_payload = detail_response.json()
    assert issued_payload["proforma_validity_days"] == 30
    assert issued_payload["issued_at"] is not None
    assert issued_payload["valid_until"] is not None


def test_hahitantsoa_proforma_defaults_to_fifteen_days_before_issuance(
    authenticated_client,
) -> None:
    draft = _event_draft(user=authenticated_client.test_user)

    response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.proforma.v1"},
        content_type="application/json",
    )

    assert response.status_code == 201
    assert response.json()["proforma_validity_days"] == 15
    assert response.json()["issued_at"] is None
    assert response.json()["valid_until"] is None


def test_hahitantsoa_proforma_pdf_rejects_missing_generated_html(
    authenticated_client,
) -> None:
    from django.contrib.auth.models import Group

    # PDF issuance is a sensitive action, unlike consultation of shared drafts.
    group, _ = Group.objects.get_or_create(name="reservation_sensitive_operator")
    authenticated_client.test_user.groups.add(group)
    draft = _event_draft(user=authenticated_client.test_user)
    create_response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.proforma.v1"},
        content_type="application/json",
    )

    response = authenticated_client.post(
        _document_generate_pdf_url(draft.id, create_response.json()["id"])
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_document_status_for_pdf_generation"
    assert "status" in response.json()["detail"]


def test_hahitantsoa_event_draft_document_access_allows_peer_user(
    authenticated_client,
    django_user_model,
) -> None:
    draft = _event_draft(user=authenticated_client.test_user)
    create_response = authenticated_client.post(
        _documents_url(draft.id),
        data={"template_key": "hahitantsoa.contract.v1"},
        content_type="application/json",
    )
    document_id = create_response.json()["id"]

    other_client = Client()
    other_user = django_user_model.objects.create_user(
        username="hahitantsoa-docs-api-other",
        password="test-password",
    )
    other_client.force_login(other_user)

    response = other_client.get(_document_detail_url(draft.id, document_id))
    assert response.status_code == 200

    unauthenticated_client = Client()
    unauthenticated_response = unauthenticated_client.get(
        _document_detail_url(draft.id, document_id)
    )
    assert unauthenticated_response.status_code in (401, 403, 404)

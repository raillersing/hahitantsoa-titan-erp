from datetime import timedelta

import pytest
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.documents.serializers import DocumentInstanceListSerializer
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.hahitantsoa.serializers import HahitantsoaEventDraftSerializer
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["titan", "hahitantsoa"])
def request_dossier(request):
    customer = Customer.objects.create(display_name="Proforma request test")
    now = timezone.now()
    period = {"start_at": now + timedelta(days=2), "end_at": now + timedelta(days=3)}
    if request.param == "titan":
        draft = ReservationDraft.objects.create(customer=customer, **period)
        prefix = "/api/v1/reservations/drafts/"
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer, event_name="Proforma request test", **period
        )
        prefix = "/api/v1/hahitantsoa/event-drafts/"
    return draft, f"{prefix}{draft.pk}/proforma-request/", request.param


def test_request_is_explicit_and_idempotent(client, django_user_model, request_dossier):
    draft, url, _ = request_dossier
    assert draft.proforma_requested_at is None
    assert client.post(url).status_code in (401, 403)
    actor = django_user_model.objects.create_user(username="proforma-operator")
    client.force_login(actor)
    response = client.post(url)
    assert response.status_code == 200, response.data
    assert response.json()["commercial_status"] == "proforma_requested"
    timestamp = response.json()["proforma_requested_at"]
    assert timestamp
    assert client.post(url).json()["proforma_requested_at"] == timestamp
    draft.refresh_from_db()
    assert draft.status == "draft"
    assert draft.confirmed_at is None
    assert draft.proforma_requested_at is not None
    assert not draft.document_instances.exists()


def test_request_cannot_be_backdated_after_issuance(client, django_user_model, request_dossier):
    draft, url, domain = request_dossier
    if domain == "titan":
        scope = {"reservation_draft": draft}
    else:
        scope = {"hahitantsoa_event_draft": draft}
    now = timezone.now()
    DocumentInstance.objects.create(
        **scope,
        customer=draft.customer,
        template_key=f"{domain}.proforma.v1",
        document_type="proforma",
        business_scope=domain,
        status="issued",
        issued_at=now,
        valid_until=now + timedelta(days=7),
    )
    client.force_login(django_user_model.objects.create_user(username="proforma-late"))
    assert client.post(url).status_code == 400
    draft.refresh_from_db()
    assert draft.proforma_requested_at is None


def test_calendar_proforma_expiration_is_exposed_read_only(request_dossier):
    draft, _, domain = request_dossier
    scope = (
        {"reservation_draft": draft}
        if domain == "titan"
        else {"hahitantsoa_event_draft": draft}
    )
    now = timezone.now()
    document = DocumentInstance.objects.create(
        **scope,
        customer=draft.customer,
        template_key=f"{domain}.proforma.v1",
        document_type="proforma",
        business_scope=domain,
        status="issued",
        issued_at=now,
        valid_until=now + timedelta(days=7),
    )
    serializer = DocumentInstanceListSerializer(document)
    assert serializer.fields["valid_until"].read_only
    assert serializer.data["valid_until"] == serializer.fields["valid_until"].to_representation(
        document.valid_until
    )


def test_calendar_hahitantsoa_markers_are_exposed_read_only(django_user_model):
    now = timezone.now()
    actor = django_user_model.objects.create_user(username="calendar-marker-actor")
    draft = HahitantsoaEventDraft.objects.create(
        customer=Customer.objects.create(display_name="Calendar markers"),
        event_name="Calendar markers",
        start_at=now + timedelta(days=2),
        end_at=now + timedelta(days=3),
    )
    serializer = HahitantsoaEventDraftSerializer(draft)
    for field in ("contract_signed_at", "confirmed_at"):
        assert serializer.fields[field].read_only
        assert serializer.data[field] is None
    HahitantsoaEventDraft.objects.filter(pk=draft.pk).update(
        status="confirmed",
        contract_signed_at=now,
        contract_signed_by=actor,
        required_deposit_received_at=now,
        required_deposit_received_by=actor,
        confirmed_at=now,
        confirmed_by=actor,
    )
    draft.refresh_from_db()
    serializer = HahitantsoaEventDraftSerializer(draft)
    for field in ("contract_signed_at", "confirmed_at"):
        assert serializer.data[field] == serializer.fields[field].to_representation(now)

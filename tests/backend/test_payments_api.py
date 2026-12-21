from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from tests.backend.test_payments_refund import _pending_refund_obligation

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.finance.models import FinancialJournalEntry
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.payments.models import Payment, PaymentStatus
from apps.reservations.models import ReservationDraft, ReservationDraftLine

pytestmark = pytest.mark.django_db

PAYMENT_LIST_URL = "/api/v1/payments/"
PAYMENT_REFUND_CREATE_URL = "/api/v1/payments/refund/"
PAYMENT_DEPOSIT_RECORD_URL = "/api/v1/payments/deposits/record/"


@pytest.fixture
def authenticated_user(django_user_model):
    return django_user_model.objects.create_user(
        username="payment-api-user",
        password="test-pass",
    )


@pytest.fixture
def authenticated_client(client, authenticated_user):
    client.force_login(authenticated_user)
    return client


@pytest.fixture
def sensitive_user(django_user_model):
    return django_user_model.objects.create_user(
        username="payment-api-sensitive-user",
        password="test-pass",
        is_staff=True,
    )


@pytest.fixture
def sensitive_client(sensitive_user):
    from django.test import Client

    client = Client()
    client.force_login(sensitive_user)
    return client


def _hahitantsoa_event_draft(*, user, contract_signed: bool = True) -> HahitantsoaEventDraft:
    start_at = timezone.now().replace(microsecond=0)
    end_at = start_at + timedelta(hours=4)
    customer = Customer.objects.create(display_name="Payments Hahitantsoa Customer")
    draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Payments linked event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
        updated_by=user,
    )
    if contract_signed:
        draft.contract_signed_at = timezone.now()
        draft.contract_signed_by = user
        draft.save(update_fields=["contract_signed_at", "contract_signed_by"])
    return draft


def test_payment_list_requires_authentication(client) -> None:
    response = client.get(PAYMENT_LIST_URL)

    assert response.status_code in {401, 403}


def test_deposit_recording_requires_authentication(client) -> None:
    response = client.post(
        PAYMENT_DEPOSIT_RECORD_URL,
        data={},
        content_type="application/json",
    )

    assert response.status_code in {401, 403}


def test_deposit_recording_requires_sensitive_access(authenticated_client) -> None:
    response = authenticated_client.post(
        PAYMENT_DEPOSIT_RECORD_URL,
        data={},
        content_type="application/json",
    )

    assert response.status_code == 403


def test_sensitive_user_can_record_and_replay_titan_deposit_atomically(
    sensitive_client, sensitive_user
) -> None:
    customer = Customer.objects.create(display_name="Deposit recording API customer")
    start_at = timezone.now().replace(microsecond=0)
    draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=start_at,
        end_at=start_at + timedelta(hours=4),
        contract_signed_at=timezone.now(),
        contract_signed_by=sensitive_user,
    )
    payload = {
        "reservation_draft": str(draft.id),
        "payment_method": "cash",
        "amount": "125000.00",
        "idempotency_key": "deposit-api-titan-001",
    }

    first_response = sensitive_client.post(
        PAYMENT_DEPOSIT_RECORD_URL,
        data=payload,
        content_type="application/json",
    )
    replay_response = sensitive_client.post(
        PAYMENT_DEPOSIT_RECORD_URL,
        data=payload,
        content_type="application/json",
    )

    assert first_response.status_code == 200
    assert replay_response.status_code == 200
    assert first_response.json()["replayed"] is False
    assert replay_response.json()["replayed"] is True
    assert replay_response.json()["payment"]["id"] == first_response.json()["payment"]["id"]
    assert Payment.objects.filter(reservation_draft=draft, payment_kind="deposit").count() == 1


@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("endpoint", [PAYMENT_DEPOSIT_RECORD_URL, PAYMENT_LIST_URL])
def test_deposit_recording_rejects_unsigned_contract(
    sensitive_client, sensitive_user, domain, endpoint
) -> None:
    if domain == "titan":
        customer = Customer.objects.create(display_name="Unsigned draft customer")
        start_at = timezone.now().replace(microsecond=0)
        draft = ReservationDraft.objects.create(
            customer=customer,
            start_at=start_at,
            end_at=start_at + timedelta(hours=4),
        )
        draft_field = "reservation_draft"
    else:
        draft = _hahitantsoa_event_draft(user=sensitive_user, contract_signed=False)
        draft_field = "hahitantsoa_event_draft"

    payload = {
        draft_field: str(draft.id),
        "payment_method": "cash",
        "amount": "125000.00",
    }
    if endpoint == PAYMENT_DEPOSIT_RECORD_URL:
        payload["idempotency_key"] = f"unsigned-{domain}-001"
    else:
        payload["payment_kind"] = "deposit"
        payload["payment_status"] = "pending"

    response = sensitive_client.post(
        endpoint,
        data=payload,
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "contract_signature_required_before_payment"
    assert not Payment.objects.filter(**{draft_field: draft}).exists()
    draft.refresh_from_db()
    assert draft.contract_signed_at is None
    assert draft.required_deposit_received_at is None
    assert draft.status == "draft"


@pytest.fixture
def dated_signed_dossier(request, sensitive_user):
    domain = request.param
    now = timezone.now()
    if domain == "titan":
        draft = ReservationDraft.objects.create(
            customer=Customer.objects.create(display_name="Dated contract customer"),
            start_at=now + timedelta(days=10),
            end_at=now + timedelta(days=10, hours=4),
        )
        draft_field = "reservation_draft"
        template_key = "titan.material_contract.v1"
    else:
        draft = _hahitantsoa_event_draft(user=sensitive_user, contract_signed=False)
        draft_field = "hahitantsoa_event_draft"
        template_key = "hahitantsoa.contract.v1"

    draft.contract_signed_at = now - timedelta(days=2)
    draft.contract_signed_by = sensitive_user
    draft.save(update_fields=["contract_signed_at", "contract_signed_by"])
    contract = DocumentInstance.objects.create(
        **{draft_field: draft},
        customer=draft.customer,
        template_key=template_key,
        status=DocumentInstanceStatus.GENERATED,
        prepared_at=now - timedelta(days=3),
        valid_until=now - timedelta(days=1),
    )
    return draft, draft_field, contract


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
@pytest.mark.parametrize("payment_kind", ["deposit", "date_reservation"])
@pytest.mark.parametrize("endpoint", [PAYMENT_LIST_URL, PAYMENT_DEPOSIT_RECORD_URL])
def test_expired_signed_contract_rejects_new_reservation_payment(
    sensitive_client, dated_signed_dossier, payment_kind, endpoint
) -> None:
    draft, draft_field, contract = dated_signed_dossier
    documents_before = DocumentInstance.objects.count()
    journal_before = FinancialJournalEntry.objects.count()
    payload = {
        draft_field: str(draft.id),
        "payment_kind": payment_kind,
        "payment_method": "cash",
        "amount": "125000.00",
    }
    if endpoint == PAYMENT_DEPOSIT_RECORD_URL:
        payload["idempotency_key"] = "expired-contract-payment"
    else:
        payload["payment_status"] = "pending"

    response = sensitive_client.post(endpoint, data=payload, content_type="application/json")

    assert response.status_code == 400
    assert response.json()["code"] == "contract_expired"
    assert not Payment.objects.filter(**{draft_field: draft}).exists()
    assert DocumentInstance.objects.count() == documents_before
    assert FinancialJournalEntry.objects.count() == journal_before
    draft.refresh_from_db()
    assert draft.contract_signed_at < contract.valid_until
    assert draft.required_deposit_received_at is None
    assert draft.status == "draft"


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
@pytest.mark.parametrize("payment_kind", ["deposit", "date_reservation"])
def test_valid_signed_contract_allows_pending_reservation_payment(
    sensitive_client, dated_signed_dossier, payment_kind
) -> None:
    draft, draft_field, contract = dated_signed_dossier
    contract.valid_until = timezone.now() + timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            draft_field: str(draft.id),
            "payment_kind": payment_kind,
            "payment_method": "cash",
            "payment_status": "pending",
            "amount": "125000.00",
        },
        content_type="application/json",
    )

    assert response.status_code == 201
    assert Payment.objects.filter(**{draft_field: draft}, payment_status="pending").count() == 1


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
@pytest.mark.parametrize("payment_kind", ["deposit", "date_reservation"])
@pytest.mark.parametrize("entrypoint", ["confirm", "dedicated_retry"])
def test_pending_reservation_payment_cannot_be_confirmed_after_contract_expires(
    sensitive_client, dated_signed_dossier, payment_kind, entrypoint
) -> None:
    draft, draft_field, contract = dated_signed_dossier
    contract.valid_until = timezone.now() + timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    payload = {
        draft_field: str(draft.id),
        "payment_kind": payment_kind,
        "payment_method": "cash",
        "amount": "125000.00",
    }
    created = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={**payload, "payment_status": "pending"},
        content_type="application/json",
    )
    assert created.status_code == 201
    payment = Payment.objects.get(pk=created.json()["id"])
    if entrypoint == "dedicated_retry":
        payment.deposit_recording_idempotency_key = "pending-expiry-retry"
        payment.save(update_fields=["deposit_recording_idempotency_key"])

    contract.valid_until = timezone.now() - timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    documents_before = DocumentInstance.objects.count()
    journal_before = FinancialJournalEntry.objects.count()

    if entrypoint == "confirm":
        response = sensitive_client.post(
            f"{PAYMENT_LIST_URL}{payment.id}/confirm/",
            data={},
            content_type="application/json",
        )
    else:
        response = sensitive_client.post(
            PAYMENT_DEPOSIT_RECORD_URL,
            data={**payload, "idempotency_key": "pending-expiry-retry"},
            content_type="application/json",
        )

    assert response.status_code == 400
    assert response.json()["code"] == "contract_expired"
    payment.refresh_from_db()
    assert payment.payment_status == PaymentStatus.PENDING
    assert payment.receipt_document_id is None
    assert payment.paid_at is None
    assert Payment.objects.filter(**{draft_field: draft}).count() == 1
    assert DocumentInstance.objects.count() == documents_before
    assert FinancialJournalEntry.objects.count() == journal_before
    draft.refresh_from_db()
    assert draft.required_deposit_received_at is None
    assert draft.status == "draft"


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
@pytest.mark.parametrize("expired", [False, True])
def test_required_deposit_marker_rechecks_contract_without_reversing_payment(
    sensitive_client, sensitive_user, dated_signed_dossier, expired
) -> None:
    from apps.hahitantsoa.services import mark_hahitantsoa_event_draft_required_deposit_received
    from apps.reservations.confirmation import (
        ReservationLifecyclePrerequisiteError,
        mark_reservation_draft_required_deposit_received,
    )

    draft, draft_field, contract = dated_signed_dossier
    contract.valid_until = timezone.now() + timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    created = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            draft_field: str(draft.id),
            "payment_kind": "deposit",
            "payment_method": "cash",
            "payment_status": "pending",
            "amount": str(max(draft.required_deposit_amount, Decimal("500000.00"))),
        },
        content_type="application/json",
    )
    assert created.status_code == 201
    payment = Payment.objects.get(pk=created.json()["id"])
    confirmed = sensitive_client.post(
        f"{PAYMENT_LIST_URL}{payment.id}/confirm/",
        data={},
        content_type="application/json",
    )
    assert confirmed.status_code == 200
    payment.refresh_from_db()
    receipt_id = payment.receipt_document_id
    assert receipt_id is not None
    journal_before = FinancialJournalEntry.objects.count()
    documents_before = DocumentInstance.objects.count()

    def mark_deposit():
        if draft_field == "reservation_draft":
            return mark_reservation_draft_required_deposit_received(
                reservation_draft=draft, actor=sensitive_user
            )
        return mark_hahitantsoa_event_draft_required_deposit_received(
            event_draft=draft, actor=sensitive_user
        )

    if expired:
        contract.valid_until = timezone.now() - timedelta(days=1)
        contract.save(update_fields=["valid_until"])
        with pytest.raises(ReservationLifecyclePrerequisiteError) as error:
            mark_deposit()
        assert error.value.code == "contract_expired"
    else:
        marked = mark_deposit()
        assert marked.required_deposit_received_at is not None

    draft.refresh_from_db()
    assert (draft.required_deposit_received_at is None) == expired
    assert draft.status == "draft"
    payment.refresh_from_db()
    assert payment.payment_status == PaymentStatus.CONFIRMED
    assert payment.receipt_document_id == receipt_id
    assert Payment.objects.filter(**{draft_field: draft}).count() == 1
    assert DocumentInstance.objects.count() == documents_before
    assert FinancialJournalEntry.objects.count() == journal_before


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
def test_reconciliation_preserves_confirmed_funds_after_contract_expiration(
    sensitive_client, sensitive_user, dated_signed_dossier
) -> None:
    from apps.finance.models import FinanceAccount, FinanceAccountKind
    from apps.payments.services import commit_reconciliation_import, stage_reconciliation_csv

    draft, draft_field, contract = dated_signed_dossier
    contract.valid_until = timezone.now() + timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    created = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            draft_field: str(draft.id),
            "payment_kind": "deposit",
            "payment_method": "mobile_money",
            "payment_status": "pending",
            "amount": "125000.00",
            "external_reference": "DEC009-SETTLED",
        },
        content_type="application/json",
    )
    assert created.status_code == 201
    payment = Payment.objects.get(pk=created.json()["id"])
    confirmed = sensitive_client.post(
        f"{PAYMENT_LIST_URL}{payment.id}/confirm/",
        data={},
        content_type="application/json",
    )
    assert confirmed.status_code == 200
    payment.refresh_from_db()
    receipt_id = payment.receipt_document_id
    assert receipt_id is not None
    paid_at = payment.paid_at
    draft.refresh_from_db()
    marker_before = draft.required_deposit_received_at
    status_before = draft.status

    contract.valid_until = timezone.now() - timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    account = FinanceAccount.objects.create(
        business_scope="titan" if draft_field == "reservation_draft" else "hahitantsoa",
        code="DEC009-RECON",
        label="Synthetic mobile money reconciliation",
        kind=FinanceAccountKind.MOBILE_MONEY,
        created_by=sensitive_user,
        updated_by=sensitive_user,
    )
    statement = stage_reconciliation_csv(
        account=account,
        actor=sensitive_user,
        csv_content=(
            "transaction_date,amount,reference,description\n"
            f"{timezone.localdate().isoformat()},125000.00,DEC009-SETTLED,Confirmed deposit\n"
        ),
    )
    line = statement.lines.get()
    allocations = [{"line_id": line.id, "payment_id": payment.id, "amount": "125000.00"}]
    journal_before = FinancialJournalEntry.objects.count()
    documents_before = DocumentInstance.objects.count()
    for _ in range(2):
        result = commit_reconciliation_import(
            reconciliation_import=statement,
            actor=sensitive_user,
            idempotency_key="dec009-expired-reconciliation",
            allocations=allocations,
        )
        assert result.status == "committed"

    payment.refresh_from_db()
    draft.refresh_from_db()
    line.refresh_from_db()
    assert payment.payment_status == PaymentStatus.RECONCILED
    assert payment.receipt_document_id == receipt_id
    assert payment.paid_at == paid_at
    assert line.allocations.count() == 1
    assert draft.required_deposit_received_at == marker_before
    assert draft.status == status_before
    assert DocumentInstance.objects.count() == documents_before
    assert FinancialJournalEntry.objects.count() == journal_before


def test_sensitive_user_can_create_confirm_and_authenticated_user_can_list_payment(
    sensitive_client,
    authenticated_client,
) -> None:
    create_response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            "payment_kind": "date_reservation",
            "payment_method": "mobile_money",
            "payment_status": "pending",
            "amount": "250000.00",
            "source_label": "Date reservation payment",
            "external_reference": "MVOLA-001",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    create_payload = create_response.json()
    assert create_payload["payment_status"] == PaymentStatus.PENDING
    assert create_payload["receipt_document"] is None

    assert authenticated_client.get(PAYMENT_LIST_URL).status_code == 403
    list_response = sensitive_client.get(PAYMENT_LIST_URL)
    assert list_response.status_code == 200
    assert len(list_response.json()) == 1

    confirm_response = sensitive_client.post(
        f"{PAYMENT_LIST_URL}{create_payload['id']}/confirm/",
        data={"external_reference": "MVOLA-001-CONFIRMED"},
        content_type="application/json",
    )

    assert confirm_response.status_code == 200
    confirm_payload = confirm_response.json()
    assert confirm_payload["payment_status"] == PaymentStatus.CONFIRMED
    assert Decimal(confirm_payload["amount"]) == Decimal("250000.00")
    assert confirm_payload["receipt_document"]["template_key"] == "titan.payment_receipt.v1"
    assert confirm_payload["receipt_document"]["status"] == DocumentInstanceStatus.GENERATED


def test_payment_create_requires_authentication(client) -> None:
    response = client.post(
        PAYMENT_LIST_URL,
        data={
            "payment_kind": "date_reservation",
            "payment_method": "mobile_money",
            "payment_status": "pending",
            "amount": "250000.00",
            "source_label": "Anon attempt",
        },
        content_type="application/json",
    )

    assert response.status_code in {401, 403}


def test_payment_create_requires_sensitive_access(authenticated_client) -> None:
    response = authenticated_client.post(
        PAYMENT_LIST_URL,
        data={
            "payment_kind": "date_reservation",
            "payment_method": "mobile_money",
            "payment_status": "pending",
            "amount": "250000.00",
            "source_label": "Non-sensitive attempt",
        },
        content_type="application/json",
    )

    assert response.status_code == 403


def test_payment_confirm_requires_sensitive_access(
    sensitive_client,
    authenticated_client,
) -> None:
    create_response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            "payment_kind": "date_reservation",
            "payment_method": "mobile_money",
            "payment_status": "pending",
            "amount": "250000.00",
            "source_label": "Confirm split payment",
        },
        content_type="application/json",
    )
    payment_id = create_response.json()["id"]

    response = authenticated_client.post(
        f"{PAYMENT_LIST_URL}{payment_id}/confirm/",
        data={"external_reference": "NON-SENSITIVE-CONFIRM"},
        content_type="application/json",
    )

    assert response.status_code == 403


def test_payment_create_rejects_confirmed_status(sensitive_client) -> None:
    response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            "payment_kind": "deposit",
            "payment_method": "bank_transfer",
            "payment_status": "confirmed",
            "amount": "500000.00",
            "source_label": "Client deposit",
        },
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "payment_status" in response.json()


def test_payment_confirm_returns_404_for_unknown_payment(sensitive_client) -> None:
    response = sensitive_client.post(
        "/api/v1/payments/00000000-0000-0000-0000-000000000000/confirm/",
        data={},
        content_type="application/json",
    )

    assert response.status_code == 404


def test_sensitive_user_can_create_and_filter_hahitantsoa_event_draft_payment(
    sensitive_client,
    sensitive_user,
    authenticated_client,
) -> None:
    event_draft = _hahitantsoa_event_draft(user=sensitive_user)

    create_response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            "hahitantsoa_event_draft": str(event_draft.id),
            "payment_kind": "deposit",
            "payment_method": "cash",
            "payment_status": "pending",
            "amount": "300000.00",
            "notes": "Event deposit",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    payload = create_response.json()
    assert payload["reservation_draft"] is None
    assert payload["hahitantsoa_event_draft"] == str(event_draft.id)

    assert (
        authenticated_client.get(
            f"{PAYMENT_LIST_URL}?hahitantsoa_event_draft_id={event_draft.id}"
        ).status_code
        == 403
    )
    list_response = sensitive_client.get(
        f"{PAYMENT_LIST_URL}?hahitantsoa_event_draft_id={event_draft.id}"
    )
    assert list_response.status_code == 200
    assert len(list_response.json()) == 1
    assert list_response.json()[0]["id"] == payload["id"]


def test_payment_create_rejects_both_reservation_and_hahitantsoa_draft_links(
    sensitive_client,
    sensitive_user,
) -> None:
    event_draft = _hahitantsoa_event_draft(user=sensitive_user)
    reservation_draft = ReservationDraft.objects.create(
        customer=event_draft.customer,
        start_at=event_draft.start_at,
        end_at=event_draft.end_at,
    )

    response = sensitive_client.post(
        PAYMENT_LIST_URL,
        data={
            "reservation_draft": str(reservation_draft.id),
            "hahitantsoa_event_draft": str(event_draft.id),
            "payment_kind": "deposit",
            "payment_method": "cash",
            "payment_status": "pending",
            "amount": "300000.00",
        },
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "hahitantsoa_event_draft" in response.json()


def test_sensitive_user_can_create_and_confirm_refund_payment(
    sensitive_client,
    django_user_model,
) -> None:
    _, obligation, _ = _pending_refund_obligation(django_user_model)

    create_response = sensitive_client.post(
        PAYMENT_REFUND_CREATE_URL,
        data={
            "refund_obligation_id": str(obligation.id),
            "notes": "Customer caution refund",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    create_payload = create_response.json()
    assert create_payload["payment_kind"] == "refund"
    assert create_payload["payment_status"] == PaymentStatus.PENDING
    assert Decimal(create_payload["amount"]) == obligation.amount
    assert create_payload["refund_obligation"] == str(obligation.id)
    assert create_payload["receipt_document"] is None

    confirm_response = sensitive_client.post(
        f"{PAYMENT_LIST_URL}{create_payload['id']}/refund-confirm/",
        data={"notes": "Refund issued"},
        content_type="application/json",
    )

    assert confirm_response.status_code == 200
    confirm_payload = confirm_response.json()
    assert confirm_payload["payment_kind"] == "refund"
    assert confirm_payload["payment_status"] == PaymentStatus.CONFIRMED
    assert Decimal(confirm_payload["amount"]) == obligation.amount
    assert confirm_payload["receipt_document"]["template_key"] == "shared.payment_refund_receipt.v1"
    assert confirm_payload["receipt_document"]["status"] == DocumentInstanceStatus.GENERATED


def test_refund_payment_create_rejects_unknown_obligation(sensitive_client) -> None:
    response = sensitive_client.post(
        PAYMENT_REFUND_CREATE_URL,
        data={"refund_obligation_id": "00000000-0000-0000-0000-000000000000"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "refund_obligation_id" in response.json()


def test_refund_payment_confirm_returns_404_for_unknown_payment(sensitive_client) -> None:
    response = sensitive_client.post(
        "/api/v1/payments/00000000-0000-0000-0000-000000000000/refund-confirm/",
        data={},
        content_type="application/json",
    )

    assert response.status_code == 404


@pytest.mark.parametrize("dated_signed_dossier", ["titan", "hahitantsoa"], indirect=True)
def test_deposit_reports_availability_conflict_and_rolls_back(
    sensitive_client, dated_signed_dossier, settings
):
    settings.INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED = True
    draft, draft_field, contract = dated_signed_dossier
    contract.valid_until = timezone.now() + timedelta(days=1)
    contract.save(update_fields=["valid_until"])
    draft.required_deposit_amount = Decimal("125000.00")
    if draft_field == "hahitantsoa_event_draft":
        draft.rental_type = "logistics"
    draft.save()
    item = InventoryItem.objects.create(
        name="Shared stock", kind="article", reported_inventory_quantity=500
    )
    if draft_field == "reservation_draft":
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=301
        )
    else:
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft, inventory_item=item, quantity=301
        )
    InventoryAvailability.objects.create(
        inventory_item=item, start_at=draft.start_at, end_at=draft.end_at, status="blocked"
    )
    documents_before = DocumentInstance.objects.filter(**{draft_field: draft}).count()

    response = sensitive_client.post(
        PAYMENT_DEPOSIT_RECORD_URL,
        data={
            draft_field: str(draft.id),
            "amount": "125000.00",
            "payment_method": "cash",
            "idempotency_key": "availability-deposit-rollback",
        },
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["blockers"] == ["active_availability_conflict"]
    assert "Conflit de disponibilité" in response.json()["detail"]
    draft.refresh_from_db()
    assert draft.status == "draft"
    assert draft.required_deposit_received_at is None
    assert not Payment.objects.filter(**{draft_field: draft}).exists()
    assert not InventoryAvailability.objects.filter(**{draft_field: draft}).exists()
    assert not InventoryStockMovement.objects.filter(**{draft_field: draft}).exists()
    assert DocumentInstance.objects.filter(**{draft_field: draft}).count() == documents_before

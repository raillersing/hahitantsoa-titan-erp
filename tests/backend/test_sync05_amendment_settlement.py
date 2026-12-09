"""SYNC-05 / SYNC-06 / SYNC-08 tests for amendment partial refunds and invoice corrections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import close_old_connections, connections
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.billing.amendment_projection import project_amendment_finance
from apps.billing.amendment_settlement import (
    AMENDMENT_CORRECTION_NOT_NEEDED,
    AMENDMENT_CREDIT_NOTE_NOT_NEEDED,
    AMENDMENT_FINANCE_REQUIRES_REVIEW,
    DOSSIER_ALREADY_CLOSED,
    INVALID_AMENDMENT_APPLICATION,
    NO_AMENDMENT_OVERPAYMENT,
    UNAUTHORIZED_AMENDMENT_BILLING,
    create_amendment_refund_obligation,
    issue_amendment_credit_note,
    issue_amendment_invoice_correction,
    sync_amendment_refund_obligation,
)
from apps.billing.models import (
    BillingCreditNote,
    BillingCreditNoteStatus,
    BillingInvoice,
    BillingInvoiceSettlement,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
    BillingRefundObligation,
    BillingRefundObligationStatus,
)
from apps.billing.services import (
    REFUND_OBLIGATION_SUPERSEDED,
    BillingLifecycleError,
    cancel_billing_invoice,
    cancel_credit_note,
    compute_hahitantsoa_financial_closeout_summary,
    compute_reservation_financial_closeout_summary,
    execute_billing_refund_obligation,
)
from apps.customers.models import Customer
from apps.documents.contract_revision_proposals import persist_contract_revision_proposal
from apps.documents.models import ContractRevisionApplication, DocumentInstance
from apps.hahitantsoa.models import HahitantsoaEventCloseout, HahitantsoaEventDraft
from apps.payments.models import Payment, PaymentKind, PaymentStatus
from apps.reservations.models import ReservationCloseout, ReservationDraft

pytestmark = pytest.mark.django_db


def _make_user(django_user_model, username: str, *, is_staff: bool = True):
    return django_user_model.objects.create_user(
        username=f"{username}-{uuid4().hex[:6]}",
        password="test-password-123",
        is_staff=is_staff,
    )


def _auth_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _make_dossier(scope: str, *, total_amount: Decimal, actor):
    customer = Customer.objects.create(
        display_name=f"SYNC-05 client {scope}",
        email="sync05@example.test",
        created_by=actor,
    )
    start = timezone.now() + timedelta(days=12)
    end = start + timedelta(hours=8)
    if scope == "titan":
        draft = ReservationDraft.objects.create(
            customer=customer,
            start_at=start,
            end_at=end,
            subtotal_amount=total_amount,
            total_amount=total_amount,
            status="confirmed",
            confirmed_at=timezone.now(),
            confirmed_by=actor,
            created_by=actor,
        )
        owner = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name="SYNC-05 event",
            start_at=start,
            end_at=end,
            total_amount=total_amount,
            status="confirmed",
            confirmed_at=timezone.now(),
            confirmed_by=actor,
            created_by=actor,
        )
        owner = {"hahitantsoa_event_draft": draft}
    return draft, owner


def _make_payment(
    owner: dict,
    *,
    kind: str,
    amount: Decimal,
    status: str = PaymentStatus.CONFIRMED,
):
    receipt = None
    paid_at = None
    if status in {PaymentStatus.CONFIRMED, PaymentStatus.RECONCILED}:
        receipt = DocumentInstance.objects.create(**owner)
        paid_at = timezone.now()
    return Payment.objects.create(
        **owner,
        payment_kind=kind,
        payment_method="bank_transfer",
        payment_status=status,
        amount=amount,
        receipt_document=receipt,
        paid_at=paid_at,
    )


def _apply_synthetic_revisions(
    scope: str,
    draft,
    owner: dict,
    actor,
    amounts: list[Decimal],
) -> list[ContractRevisionApplication]:
    """Create a valid revision chain (rev 1 initial contract, rev 2+ signed amendments)."""
    applications: list[ContractRevisionApplication] = []
    predecessor_proposal = None
    predecessor_application = None
    for amount in amounts:
        proposal = persist_contract_revision_proposal(
            scope=scope,
            dossier_id=draft.pk,
            predecessor_id=predecessor_proposal.pk if predecessor_proposal else None,
            content={"total_amount": str(amount)},
            actor=actor,
        )
        application = ContractRevisionApplication.objects.create(
            **owner,
            proposal=proposal,
            revision_number=proposal.revision_number,
            predecessor_application=predecessor_application,
            operation_id=uuid4(),
            provider="synthetic-sync05",
            proof_id=str(uuid4()),
            signed_pdf_sha256="b" * 64,
            applied_by=actor,
        )
        predecessor_proposal = proposal
        predecessor_application = application
        applications.append(application)
    draft.total_amount = amounts[-1]
    update_fields = ["total_amount", "updated_at"]
    if scope == "titan":
        draft.subtotal_amount = amounts[-1]
        update_fields.append("subtotal_amount")
    draft.save(update_fields=update_fields)
    return applications


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_partial_refund_obligation_lifecycle_projection_and_execution(
    scope, django_user_model, django_assert_num_queries
):
    actor = _make_user(django_user_model, f"fin-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.DEPOSIT, amount=Decimal("800000.00"))
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("600000.00")]
    )
    amendment = apps[-1]

    obligation = sync_amendment_refund_obligation(
        scope=scope, draft=draft, application=amendment, actor=actor
    )
    assert obligation is not None
    assert obligation.status == BillingRefundObligationStatus.PENDING
    assert obligation.refund_amount == Decimal("200000.00")
    assert obligation.invoice_id is None
    assert obligation.contract_revision_application_id == amendment.pk

    # Replay is strictly idempotent
    replayed = sync_amendment_refund_obligation(
        scope=scope, draft=draft, application=amendment, actor=actor
    )
    assert replayed.pk == obligation.pk
    assert (
        BillingRefundObligation.objects.filter(contract_revision_application=amendment).count() == 1
    )

    # Financial projection stays strictly 1 SQL query and includes pending amendment obligation
    with django_assert_num_queries(1):
        before_exec = project_amendment_finance(draft=draft, proposed_total=Decimal("600000.00"))
    assert before_exec["commercial_net"] == Decimal("800000.00")
    assert before_exec["pending_billing_refunds"] == Decimal("200000.00")
    assert before_exec["projected_overpayment"] == Decimal("200000.00")

    # Execute via REST API (handles invoice=None cleanly for both scopes)
    client = _auth_client(actor)
    exec_resp = client.post(
        f"/api/v1/billing/refund-obligations/{obligation.pk}/execute/",
        {"notes": "Virement remboursement avenant"},
        format="json",
    )
    assert exec_resp.status_code == 200, exec_resp.data
    assert exec_resp.data["status"] == BillingRefundObligationStatus.EXECUTED
    assert str(exec_resp.data["contract_revision_application"]) == str(amendment.pk)
    assert exec_resp.data["document_instance"] is not None

    # Replay execution is idempotent (no second refund payment)
    replay_exec = execute_billing_refund_obligation(obligation=obligation, actor=actor)
    assert replay_exec.obligation.pk == obligation.pk
    assert Payment.objects.filter(billing_refund_obligation=obligation).count() == 1

    with django_assert_num_queries(1):
        after_exec = project_amendment_finance(draft=draft, proposed_total=Decimal("600000.00"))
    assert after_exec["executed_commercial_refunds"] == Decimal("200000.00")
    assert after_exec["pending_billing_refunds"] == Decimal("0.00")
    assert after_exec["commercial_net"] == Decimal("600000.00")
    assert after_exec["projected_overpayment"] == Decimal("0.00")
    assert after_exec["projected_remaining_due"] == Decimal("0.00")


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_amendment_refund_obligation_api_rbac_and_guards(scope, django_user_model):
    finance_user = _make_user(django_user_model, f"fin-api-{scope}", is_staff=True)
    plain_user = _make_user(django_user_model, f"plain-{scope}", is_staff=False)
    draft, owner = _make_dossier(scope, total_amount=Decimal("500000.00"), actor=finance_user)
    _make_payment(owner, kind=PaymentKind.DEPOSIT, amount=Decimal("400000.00"))
    apps = _apply_synthetic_revisions(
        scope,
        draft,
        owner,
        finance_user,
        [Decimal("500000.00"), Decimal("450000.00"), Decimal("300000.00")],
    )
    stale_amendment = apps[1]
    effective_amendment = apps[2]

    # Non-finance actor rejected with 403 at API and service layer
    plain_client = _auth_client(plain_user)
    forbidden = plain_client.post(
        "/api/v1/billing/amendment-refund-obligations/",
        {
            "scope": scope,
            "dossier_id": str(draft.pk),
            "application_id": str(effective_amendment.pk),
        },
        format="json",
    )
    assert forbidden.status_code == 403

    with pytest.raises(BillingLifecycleError) as exc_auth:
        create_amendment_refund_obligation(
            scope=scope,
            dossier_id=draft.pk,
            application_id=effective_amendment.pk,
            actor=plain_user,
        )
    assert exc_auth.value.code == UNAUTHORIZED_AMENDMENT_BILLING

    fin_client = _auth_client(finance_user)

    # Stale amendment rejected
    stale_resp = fin_client.post(
        "/api/v1/billing/amendment-refund-obligations/",
        {
            "scope": scope,
            "dossier_id": str(draft.pk),
            "application_id": str(stale_amendment.pk),
        },
        format="json",
    )
    assert stale_resp.status_code == 400
    assert stale_resp.data["code"] == INVALID_AMENDMENT_APPLICATION

    # Effective amendment creates 100 000 Ar obligation (400k paid - 300k revised total)
    ok_resp = fin_client.post(
        "/api/v1/billing/amendment-refund-obligations/",
        {
            "scope": scope,
            "dossier_id": str(draft.pk),
            "application_id": str(effective_amendment.pk),
            "notes": "Trop-perçu avenant #3",
        },
        format="json",
    )
    assert ok_resp.status_code == 201, ok_resp.data
    assert Decimal(ok_resp.data["refund_amount"]) == Decimal("100000.00")

    # Replay returns identical obligation
    replay_resp = fin_client.post(
        "/api/v1/billing/amendment-refund-obligations/",
        {
            "scope": scope,
            "dossier_id": str(draft.pk),
            "application_id": str(effective_amendment.pk),
        },
        format="json",
    )
    assert replay_resp.status_code == 201
    assert replay_resp.data["id"] == ok_resp.data["id"]


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_amendment_refund_rejects_no_overpayment_review_required_and_closed(
    scope, django_user_model
):
    actor = _make_user(django_user_model, f"guard-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("500000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.DEPOSIT, amount=Decimal("200000.00"))
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("500000.00"), Decimal("400000.00")]
    )
    amendment = apps[-1]

    # Paid 200k < 400k => no overpayment
    with pytest.raises(BillingLifecycleError) as exc_no_over:
        create_amendment_refund_obligation(
            scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
        )
    assert exc_no_over.value.code == NO_AMENDMENT_OVERPAYMENT

    # Unclassified payment triggers requires_review
    _make_payment(owner, kind=PaymentKind.OTHER, amount=Decimal("300000.00"))
    with pytest.raises(BillingLifecycleError) as exc_review:
        create_amendment_refund_obligation(
            scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
        )
    assert exc_review.value.code == AMENDMENT_FINANCE_REQUIRES_REVIEW

    # Closed dossier rejected
    if scope == "titan":
        ReservationCloseout.objects.create(
            reservation_draft=draft,
            closed_at=timezone.now(),
            closed_by=actor,
        )
    else:
        HahitantsoaEventCloseout.objects.create(
            event_draft=draft,
            closed_at=timezone.now(),
            closed_by=actor,
        )
    with pytest.raises(BillingLifecycleError) as exc_closed:
        create_amendment_refund_obligation(
            scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
        )
    assert exc_closed.value.code == DOSSIER_ALREADY_CLOSED


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
@pytest.mark.parametrize(
    "invoice_status",
    [BillingInvoiceStatus.OPEN, BillingInvoiceStatus.SETTLED],
)
def test_amendment_credit_note_and_downward_correction_preserve_invoice_immutability(
    scope, invoice_status, django_user_model
):
    actor = _make_user(django_user_model, f"cn-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.BALANCE, amount=Decimal("1000000.00"))
    now = timezone.now()
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=invoice_status,
        amount=Decimal("1000000.00"),
        issued_at=now,
        settled_at=now if invoice_status == BillingInvoiceStatus.SETTLED else None,
        settled_by=actor if invoice_status == BillingInvoiceStatus.SETTLED else None,
        created_by=actor,
        updated_by=actor,
    )
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("750000.00")]
    )
    amendment = apps[-1]

    client = _auth_client(actor)
    resp = client.post(
        f"/api/v1/billing/invoices/{invoice.pk}/amendment-correction/",
        {
            "application_id": str(amendment.pk),
            "reason": "Réduction quantité avenant signé",
        },
        format="json",
    )
    assert resp.status_code == 200, resp.data
    assert resp.data["direction"] == "downward"
    assert Decimal(resp.data["credit_note"]["amount"]) == Decimal("250000.00")
    assert resp.data["credit_note"]["status"] == BillingCreditNoteStatus.ISSUED
    assert resp.data["refund_obligation"] is not None
    assert Decimal(resp.data["refund_obligation"]["refund_amount"]) == Decimal("250000.00")
    assert resp.data["correction_invoice"] is None

    # Original invoice amount is NEVER mutated (fiscal immutability)
    invoice.refresh_from_db()
    assert invoice.amount == Decimal("1000000.00")
    assert invoice.invoice_status == invoice_status

    # Replay is idempotent and does not duplicate records
    replay = client.post(
        f"/api/v1/billing/invoices/{invoice.pk}/amendment-correction/",
        {"application_id": str(amendment.pk)},
        format="json",
    )
    assert replay.status_code == 200
    assert replay.data["credit_note"]["id"] == resp.data["credit_note"]["id"]
    assert replay.data["refund_obligation"]["id"] == resp.data["refund_obligation"]["id"]
    assert BillingCreditNote.objects.filter(invoice=invoice).count() == 1
    assert (
        BillingRefundObligation.objects.filter(contract_revision_application=amendment).count() == 1
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_amendment_upward_correction_and_chained_revisions(scope, django_user_model):
    actor = _make_user(django_user_model, f"up-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    now = timezone.now()
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        amount=Decimal("1000000.00"),
        issued_at=now,
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    # Rev 1: 1M -> Rev 2: 800k (downward) -> apply credit note 200k
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("800000.00")]
    )
    rev2 = apps[-1]
    credit_note = issue_amendment_credit_note(
        invoice_id=invoice.pk, application_id=rev2.pk, actor=actor
    )
    assert credit_note.amount == Decimal("200000.00")

    # Rev 3: 1 150 000 Ar (upward from effective invoiced 800k -> supplementary invoice 350k)
    prop3 = persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=rev2.proposal_id,
        content={"total_amount": "1150000.00"},
        actor=actor,
    )
    rev3 = ContractRevisionApplication.objects.create(
        **owner,
        proposal=prop3,
        revision_number=prop3.revision_number,
        predecessor_application=rev2,
        operation_id=uuid4(),
        provider="synthetic-sync05",
        proof_id=str(uuid4()),
        signed_pdf_sha256="c" * 64,
        applied_by=actor,
    )
    draft.total_amount = Decimal("1150000.00")
    draft.save(update_fields=["total_amount", "updated_at"])

    # Direct credit note on upward amendment is rejected
    with pytest.raises(BillingLifecycleError) as exc_cn:
        issue_amendment_credit_note(invoice_id=invoice.pk, application_id=rev3.pk, actor=actor)
    assert exc_cn.value.code == AMENDMENT_CREDIT_NOTE_NOT_NEEDED

    client = _auth_client(actor)
    resp = client.post(
        f"/api/v1/billing/invoices/{invoice.pk}/amendment-correction/",
        {
            "application_id": str(rev3.pk),
            "reason": "Ajout matériel avenant #3",
        },
        format="json",
    )
    assert resp.status_code == 200, resp.data
    assert resp.data["direction"] == "upward"
    assert resp.data["credit_note"] is None
    assert resp.data["refund_obligation"] is None
    supp = resp.data["correction_invoice"]
    assert supp is not None
    assert Decimal(supp["amount"]) == Decimal("350000.00")
    assert supp["invoice_status"] == BillingInvoiceStatus.OPEN
    assert str(supp["corrected_invoice"]) == str(invoice.pk)
    assert str(supp["contract_revision_application"]) == str(rev3.pk)

    # Original invoice remains untouched
    invoice.refresh_from_db()
    assert invoice.amount == Decimal("1000000.00")

    # Replay returns same supplementary invoice
    replay = issue_amendment_invoice_correction(
        invoice_id=invoice.pk, application_id=rev3.pk, actor=actor
    )
    assert replay.direction == "upward"
    assert str(replay.correction_invoice.pk) == supp["id"]
    assert BillingInvoice.objects.filter(corrected_invoice=invoice).count() == 1

    # Rev 4 with same total 1 150 000 Ar needs no correction
    prop4 = persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=rev3.proposal_id,
        content={"total_amount": "1150000.00"},
        actor=actor,
    )
    rev4 = ContractRevisionApplication.objects.create(
        **owner,
        proposal=prop4,
        revision_number=prop4.revision_number,
        predecessor_application=rev3,
        operation_id=uuid4(),
        provider="synthetic-sync05",
        proof_id=str(uuid4()),
        signed_pdf_sha256="d" * 64,
        applied_by=actor,
    )
    with pytest.raises(BillingLifecycleError) as exc_noop:
        issue_amendment_invoice_correction(
            invoice_id=invoice.pk, application_id=rev4.pk, actor=actor
        )
    assert exc_noop.value.code == AMENDMENT_CORRECTION_NOT_NEEDED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_concurrent_sync05_refund_and_invoice_correction_are_idempotent_and_audited(
    scope, django_user_model
):
    actor = _make_user(django_user_model, f"conc-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("900000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.BALANCE, amount=Decimal("900000.00"))
    now = timezone.now()
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        amount=Decimal("900000.00"),
        issued_at=now,
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("900000.00"), Decimal("650000.00")]
    )
    amendment = apps[-1]

    barrier = Barrier(2)

    def worker():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return issue_amendment_invoice_correction(
                invoice_id=invoice.pk,
                application_id=amendment.pk,
                actor=actor,
                reason="Concurrent downward correction",
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in (pool.submit(worker), pool.submit(worker))]

    assert results[0].direction == "downward"
    assert results[1].direction == "downward"
    assert results[0].credit_note.pk == results[1].credit_note.pk
    assert results[0].refund_obligation.pk == results[1].refund_obligation.pk
    assert BillingCreditNote.objects.filter(invoice=invoice).count() == 1
    assert (
        BillingRefundObligation.objects.filter(contract_revision_application=amendment).count() == 1
    )
    assert (
        AuditEvent.objects.filter(
            action="billing.amendment_credit_note_issued",
            target_id=str(results[0].credit_note.pk),
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            action="billing.amendment_refund_obligation_created",
            target_id=str(results[0].refund_obligation.pk),
        ).count()
        == 1
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_settled_invoice_downward_refund_keeps_projection_coherent_and_unblocked(
    scope, django_user_model, django_assert_num_queries
):
    """Finding 1: Real BillingInvoiceSettlement + credit note + executed refund stays coherent."""
    actor = _make_user(django_user_model, f"settled-proj-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    payment = _make_payment(owner, kind=PaymentKind.BALANCE, amount=Decimal("1000000.00"))
    now = timezone.now()
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        amount=Decimal("1000000.00"),
        issued_at=now,
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    BillingInvoiceSettlement.objects.create(
        invoice=invoice,
        payment=payment,
        amount=Decimal("1000000.00"),
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("750000.00")]
    )
    amendment = apps[-1]

    correction = issue_amendment_invoice_correction(
        invoice_id=invoice.pk, application_id=amendment.pk, actor=actor
    )
    assert correction.credit_note is not None
    assert correction.credit_note.amount == Decimal("250000.00")
    assert correction.refund_obligation is not None
    execute_billing_refund_obligation(obligation=correction.refund_obligation, actor=actor)

    # Single-query projection must NOT be bricked by allocated > net!
    with django_assert_num_queries(1):
        proj = project_amendment_finance(draft=draft, proposed_total=Decimal("750000.00"))
    assert proj["requires_review"] is False
    assert proj["commercial_net"] == Decimal("750000.00")
    assert proj["projected_overpayment"] == Decimal("0.00")
    assert proj["projected_remaining_due"] == Decimal("0.00")


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_cancel_and_reissue_credit_note_or_supplementary_invoice_and_large_credit(
    scope, django_user_model
):
    """Findings 2 & 3: Cancel+reissue works cleanly; large credit is never silently clamped."""
    actor = _make_user(django_user_model, f"reissue-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    now = timezone.now()
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        amount=Decimal("1000000.00"),
        issued_at=now,
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    # Rev 2 upward to 2.5M => supplementary invoice 1.5M (numbered!)
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("2500000.00")]
    )
    rev2 = apps[-1]
    up_res = issue_amendment_invoice_correction(
        invoice_id=invoice.pk, application_id=rev2.pk, actor=actor
    )
    assert up_res.correction_invoice is not None
    assert up_res.correction_invoice.amount == Decimal("1500000.00")
    assert up_res.correction_invoice.number

    # Cancel supplementary invoice and re-issue cleanly for same rev2
    cancel_billing_invoice(invoice=up_res.correction_invoice, actor=actor, notes="Erreur libellé")
    up_reissued = issue_amendment_invoice_correction(
        invoice_id=invoice.pk, application_id=rev2.pk, actor=actor
    )
    assert up_reissued.correction_invoice is not None
    assert up_reissued.correction_invoice.pk != up_res.correction_invoice.pk
    assert up_reissued.correction_invoice.amount == Decimal("1500000.00")

    # Rev 3 large downward to 800k (effective invoiced = 2.5M -> exact credit 1.7M > original 1.0M!)
    prop3 = persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=rev2.proposal_id,
        content={"total_amount": "800000.00"},
        actor=actor,
    )
    rev3 = ContractRevisionApplication.objects.create(
        **owner,
        proposal=prop3,
        revision_number=prop3.revision_number,
        predecessor_application=rev2,
        operation_id=uuid4(),
        provider="synthetic-sync05",
        proof_id=str(uuid4()),
        signed_pdf_sha256="f" * 64,
        applied_by=actor,
    )
    draft.total_amount = Decimal("800000.00")
    draft.save(update_fields=["total_amount", "updated_at"])

    cn = issue_amendment_credit_note(invoice_id=invoice.pk, application_id=rev3.pk, actor=actor)
    assert cn.amount == Decimal("1700000.00")

    # Cancel credit note and re-issue cleanly for same rev3
    cancel_credit_note(credit_note=cn, actor=actor, notes="Correction libellé")
    cn_reissued = issue_amendment_credit_note(
        invoice_id=invoice.pk, application_id=rev3.pk, actor=actor
    )
    assert cn_reissued.pk != cn.pk
    assert cn_reissued.amount == Decimal("1700000.00")


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_sync05_missing_dossier_returns_404_and_closeout_reflects_amendment_refund(
    scope, django_user_model
):
    """Findings 4 & 5: Missing dossier -> 404; pending blocks closeout; executed counted."""
    actor = _make_user(django_user_model, f"closeout-fin-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("600000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.DEPOSIT, amount=Decimal("500000.00"))
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("600000.00"), Decimal("300000.00")]
    )
    amendment = apps[-1]

    client = _auth_client(actor)
    opposite = "hahitantsoa" if scope == "titan" else "titan"
    not_found = client.post(
        "/api/v1/billing/amendment-refund-obligations/",
        {
            "scope": opposite,
            "dossier_id": str(draft.pk),
            "application_id": str(amendment.pk),
        },
        format="json",
    )
    assert not_found.status_code == 404

    obligation = create_amendment_refund_obligation(
        scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
    )
    if scope == "titan":
        from apps.reservations.closeout import validate_reservation_closeable

        blockers = validate_reservation_closeable(reservation_draft=draft)
    else:
        from apps.hahitantsoa.closeout import validate_hahitantsoa_event_closeable

        blockers = validate_hahitantsoa_event_closeable(event_draft=draft)
    assert "pending_amendment_refund_obligation:1" in blockers

    execute_billing_refund_obligation(obligation=obligation, actor=actor)
    if scope == "titan":
        summary = compute_reservation_financial_closeout_summary(draft)
    else:
        summary = compute_hahitantsoa_financial_closeout_summary(draft)
    assert summary.total_refunded == Decimal("200000.00")
    assert summary.coherence_status == "coherent"


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_f02_obsolete_pending_refund_is_superseded_and_adjusted_across_v2_v3(
    scope, django_user_model
):
    """F02: V1 1M -> V2 800k (200k pending) -> V3 900k supersedes V2 & emits exact 100k for V3."""
    actor = _make_user(django_user_model, f"f02-adj-{scope}")
    draft, owner = _make_dossier(scope, total_amount=Decimal("1000000.00"), actor=actor)
    _make_payment(owner, kind=PaymentKind.BALANCE, amount=Decimal("1000000.00"))
    apps = _apply_synthetic_revisions(
        scope, draft, owner, actor, [Decimal("1000000.00"), Decimal("800000.00")]
    )
    v2 = apps[-1]
    v2_ob = sync_amendment_refund_obligation(scope=scope, draft=draft, application=v2, actor=actor)
    assert v2_ob is not None
    assert v2_ob.refund_amount == Decimal("200000.00")

    # Apply V3 with total 900,000 Ar before V2 refund is executed
    prop3 = persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=v2.proposal_id,
        content={"total_amount": "900000.00"},
        actor=actor,
    )
    v3 = ContractRevisionApplication.objects.create(
        **owner,
        proposal=prop3,
        revision_number=prop3.revision_number,
        predecessor_application=v2,
        operation_id=uuid4(),
        provider="synthetic-sync05",
        proof_id=str(uuid4()),
        signed_pdf_sha256="9" * 64,
        applied_by=actor,
    )
    draft.total_amount = Decimal("900000.00")
    draft.save(update_fields=["total_amount", "updated_at"])

    v3_ob = sync_amendment_refund_obligation(scope=scope, draft=draft, application=v3, actor=actor)
    v2_ob.refresh_from_db()
    assert v2_ob.status == BillingRefundObligationStatus.SUPERSEDED
    assert v2_ob.superseded_by_application_id == v3.pk
    assert v3_ob is not None
    assert v3_ob.status == BillingRefundObligationStatus.PENDING
    assert v3_ob.refund_amount == Decimal("100000.00")

    # V2 cannot be executed
    with pytest.raises(BillingLifecycleError) as exc_sup:
        execute_billing_refund_obligation(obligation=v2_ob, actor=actor)
    assert exc_sup.value.code == REFUND_OBLIGATION_SUPERSEDED

    # V3 executes cleanly for exact 100,000 Ar
    exec_res = execute_billing_refund_obligation(obligation=v3_ob, actor=actor)
    assert exec_res.payment.amount == Decimal("100000.00")
    proj = project_amendment_finance(draft=draft, proposed_total=Decimal("900000.00"))
    assert proj["requires_review"] is False
    assert proj["commercial_net"] == Decimal("900000.00")
    assert proj["projected_overpayment"] == Decimal("0.00")

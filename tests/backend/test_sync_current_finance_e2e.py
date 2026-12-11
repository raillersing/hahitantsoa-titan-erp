"""Native API regressions using the existing real SYNC lifecycle setup."""

from decimal import Decimal
from uuid import uuid4

import pytest
from django.db import transaction
from rest_framework.test import APIClient
from tests.backend.test_sync_integrated_lifecycle_e2e import (
    _prepare_hahitantsoa_request,
    _setup_v1_paid_invoiced_dispatched,
    _upload_and_approve_scan,
)

from apps.billing.amendment_settlement import issue_amendment_invoice_correction
from apps.billing.models import BillingCreditNote, BillingInvoice, BillingRefundObligation
from apps.documents.contract_hahitantsoa_amendment import (
    apply_hahitantsoa_approved_amendment,
    prepare_hahitantsoa_corrective_amendment,
)
from apps.documents.contract_titan_amendment import (
    apply_titan_approved_amendment,
    prepare_titan_corrective_amendment,
)
from apps.documents.models import ContractRevisionApplication, DocumentInstance
from apps.payments.models import Payment


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_current_finance_api_real_v1_v2(scope, tmp_path, monkeypatch, settings, django_user_model):
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True
    actor = django_user_model.objects.create_user(username=f"finance-{uuid4().hex}", is_staff=True)
    reviewer = django_user_model.objects.create_user(
        username=f"review-{uuid4().hex}", is_staff=True
    )
    outsider = django_user_model.objects.create_user(username=f"outsider-{uuid4().hex}")
    ctx = _setup_v1_paid_invoiced_dispatched(
        scope=scope,
        actor=actor,
        reviewer=reviewer,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        settings=settings,
    )
    draft = ctx["draft"]
    owner = ctx["owner"]
    url = f"/api/v1/billing/contract-finance/{scope}/{draft.pk}/"
    client = APIClient()
    assert client.get(url).status_code in {401, 403}
    client.force_authenticate(user=outsider)
    assert client.get(url).status_code == 403
    client.force_authenticate(user=actor)
    opposite = "hahitantsoa" if scope == "titan" else "titan"
    assert client.get(f"/api/v1/billing/contract-finance/{opposite}/{draft.pk}/").status_code == 404
    with transaction.atomic():
        assert client.get(url).status_code == 503
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = False
    assert client.get(url).status_code == 404
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True

    def read_position():
        response = client.get(url)
        assert response.status_code == 200, response.data
        assert response["Cache-Control"] == "private, no-store"
        assert response.data["scope"] == scope
        assert response.data["dossier_id"] == str(draft.pk)
        assert response.data["state"] == "available"
        return response.data

    def counts():
        return tuple(
            model.objects.count()
            for model in (
                Payment,
                BillingInvoice,
                BillingCreditNote,
                BillingRefundObligation,
                DocumentInstance,
                ContractRevisionApplication,
            )
        )

    before = counts()
    v1 = read_position()
    assert read_position() == v1
    assert counts() == before
    assert v1["application_id"] == str(ctx["v1_receipt"].pk)
    assert v1["revision"] == 1
    assert Decimal(v1["effective_contract_total"]) == Decimal("1000000.00")
    assert Decimal(v1["commercial_net"]) == Decimal("1000000.00")
    assert Decimal(v1["remaining_due"]) == Decimal("0.00")
    assert Decimal(v1["overpayment"]) == Decimal("0.00")
    assert len(v1["accounting_ledger"]["invoices"]) == 1
    assert v1["accounting_ledger"]["invoices"][0]["id"] == str(ctx["v1_invoice"].pk)
    assert v1["accounting_ledger"]["invoices"][0]["status"] == "settled"

    chairs = ctx["chairs"]
    quantity = ctx["initial_chairs"] - 4
    if scope == "titan":
        proposal = prepare_titan_corrective_amendment(
            dossier_id=draft.pk,
            actor=actor,
            request={
                "reason": "Réduction de quatre chaises",
                "notes": "SYNC API V2",
                "lines": [
                    {"inventory_item_id": str(chairs.pk), "quantity": quantity, "notes": ""},
                ],
            },
        )
        apply = apply_titan_approved_amendment
    else:
        req = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Réduction de quatre chaises",
            lines=[(chairs, quantity)],
            corrective=True,
        )
        proposal = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk,
            request_id=req.pk,
            actor=actor,
        )
        apply = apply_hahitantsoa_approved_amendment
    review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=proposal,
        actor=actor,
        reviewer=reviewer,
        label="finance-api-v2",
    )
    receipt = apply(
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        review_id=review.pk,
        operation_id=uuid4(),
        actor=actor,
    )
    correction = issue_amendment_invoice_correction(
        invoice_id=ctx["v1_invoice"].pk,
        application_id=receipt.pk,
        actor=actor,
    )
    assert correction.credit_note is not None
    before = counts()
    v2 = read_position()
    assert read_position() == v2
    assert counts() == before
    assert v2["application_id"] == str(receipt.pk)
    assert v2["revision"] == 2
    assert Decimal(v2["effective_contract_total"]) == Decimal("800000.00")
    assert Decimal(v2["commercial_net"]) == Decimal("1000000.00")
    assert Decimal(v2["pending_billing_refunds"]) == Decimal("200000.00")
    assert Decimal(v2["executed_commercial_refunds"]) == Decimal("0.00")
    assert Decimal(v2["overpayment"]) == Decimal("200000.00")
    assert Decimal(v2["remaining_due"]) == Decimal("0.00")
    invoices = v2["accounting_ledger"]["invoices"]
    assert len(invoices) == 1
    assert invoices[0]["id"] == str(ctx["v1_invoice"].pk)
    assert len(invoices[0]["credit_notes"]) == 1
    note = invoices[0]["credit_notes"][0]
    assert note["id"] == str(correction.credit_note.pk)
    assert note["status"] == "issued"
    assert note["application_id"] == str(receipt.pk)
    assert note["document_id"] == str(correction.credit_note.document_instance_id)
    assert Decimal(note["amount"]) == Decimal("200000.00")

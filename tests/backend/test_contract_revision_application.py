"""Database qualification only: synthetic receipts are not signature evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import IntegrityError, close_old_connections, connections, transaction
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.contract_revision_proposals import persist_contract_revision_proposal
from apps.documents.models import ContractRevisionApplication
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor(django_user_model):
    return django_user_model.objects.create_user(username="application-fixture", is_staff=True)


def make_dossier(scope):
    customer = Customer.objects.create(display_name="Application fixture")
    start = timezone.now() + timedelta(days=10)
    values = {"customer": customer, "start_at": start, "end_at": start + timedelta(hours=8)}
    if scope == "titan":
        return ReservationDraft.objects.create(**values)
    return HahitantsoaEventDraft.objects.create(event_name="Application fixture", **values)


def persist(scope, draft, actor, predecessor=None, amount="100.00"):
    return persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=predecessor.pk if predecessor else None,
        content={"total_amount": amount},
        actor=actor,
    )


def receipt(scope, draft, proposal, actor, predecessor=None, **overrides):
    owner = {"reservation_draft": draft} if scope == "titan" else {"hahitantsoa_event_draft": draft}
    values = {
        **owner,
        "proposal": proposal,
        "revision_number": proposal.revision_number,
        "predecessor_application": predecessor,
        "operation_id": uuid4(),
        "provider": "synthetic-fixture",
        "proof_id": str(uuid4()),
        "signed_pdf_sha256": "a" * 64,
        "applied_by": actor,
        **overrides,
    }
    return ContractRevisionApplication.objects.create(**values)


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_application_receipt_chain_cannot_fork_or_skip(scope, actor):
    draft = make_dossier(scope)
    first = persist(scope, draft, actor)
    second = persist(scope, draft, actor, first, "200.00")
    other_second = persist(scope, draft, actor, first, "300.00")
    third = persist(scope, draft, actor, second, "400.00")
    applied_first = receipt(scope, draft, first, actor)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt(scope, draft, third, actor, applied_first)
    applied_second = receipt(scope, draft, second, actor, applied_first)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt(scope, draft, other_second, actor, applied_first)
    applied_third = receipt(scope, draft, third, actor, applied_second)
    assert applied_third.predecessor_application_id == applied_second.pk
    assert ContractRevisionApplication.objects.count() == 3
    assert ContractRevisionApplication.objects.order_by("-revision_number").first() == applied_third


def test_application_receipts_reject_foreign_owner_and_duplicate_operations(actor):
    draft = make_dossier("titan")
    other = make_dossier("hahitantsoa")
    first = persist("titan", draft, actor)
    foreign = persist("hahitantsoa", other, actor)
    applied = receipt("titan", draft, first, actor)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt("hahitantsoa", other, first, actor)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt("hahitantsoa", other, foreign, actor, operation_id=applied.operation_id)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt("hahitantsoa", other, foreign, actor, proof_id=applied.proof_id)
    with pytest.raises(IntegrityError), transaction.atomic():
        receipt("hahitantsoa", other, foreign, actor, signed_pdf_sha256="invalid")
    assert ContractRevisionApplication.objects.count() == 1


def test_application_receipts_are_append_only(actor):
    draft = make_dossier("titan")
    first = persist("titan", draft, actor)
    applied = receipt("titan", draft, first, actor)
    with pytest.raises(IntegrityError), transaction.atomic():
        ContractRevisionApplication.objects.filter(pk=applied.pk).update(proof_id="changed")
    with pytest.raises(IntegrityError), transaction.atomic():
        ContractRevisionApplication.objects.filter(pk=applied.pk).delete()
    applied.refresh_from_db()
    assert applied.proof_id != "changed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_concurrent_competing_receipts_cannot_both_apply(scope, actor):
    draft = make_dossier(scope)
    first = persist(scope, draft, actor, amount="100.00")
    competing = persist(scope, draft, actor, amount="200.00")
    barrier = Barrier(2)

    def worker(proposal):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                with transaction.atomic():
                    receipt(scope, draft, proposal, actor)
            except IntegrityError:
                return "rejected"
            return "recorded"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(worker, proposal) for proposal in (first, competing)]
        outcomes = [future.result(timeout=30) for future in futures]
    assert sorted(outcomes) == ["recorded", "rejected"]
    assert ContractRevisionApplication.objects.count() == 1

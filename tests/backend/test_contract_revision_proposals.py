from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import IntegrityError, close_old_connections, connections, transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.contract_revision_proposals import (
    persist_contract_revision_proposal,
    read_proposal_chain,
)
from apps.documents.models import ContractRevisionProposal
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor(django_user_model):
    return django_user_model.objects.create_user(username="revision-actor", is_staff=True)


def make_dossier(scope):
    customer = Customer.objects.create(display_name="Revision fixture")
    start = timezone.now() + timedelta(days=10)
    fields = {"customer": customer, "start_at": start, "end_at": start + timedelta(hours=8)}
    if scope == "titan":
        return ReservationDraft.objects.create(**fields)
    return HahitantsoaEventDraft.objects.create(event_name="Revision fixture", **fields)


def persist(scope, draft, actor, predecessor=None, amount="100.00"):
    return persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=predecessor.pk if predecessor else None,
        content={"total_amount": amount},
        actor=actor,
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_proposals_are_idempotent_and_chainable(scope, actor):
    draft = make_dossier(scope)
    first = persist(scope, draft, actor)
    assert persist(scope, draft, actor).pk == first.pk
    second = persist(scope, draft, actor, first, "200.00")
    third = persist(scope, draft, actor, second, "300.00")
    competing = persist(scope, draft, actor, first, "250.00")
    assert second.pk != competing.pk
    repeated = persist_contract_revision_proposal(
        scope=scope,
        dossier_id=str(draft.pk),
        predecessor_id=str(first.pk),
        content={"total_amount": "200.00"},
        actor=actor,
    )
    assert repeated.pk == second.pk
    assert second.revision_number == competing.revision_number == 2
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=third)
    assert [row["revision"] for row in chain] == [1, 2, 3]
    assert ContractRevisionProposal.objects.count() == 4
    assert AuditEvent.objects.filter(action="contract_revision_proposal.created").count() == 4
    draft.refresh_from_db()
    assert draft.contract_signed_at is None
    assert draft.status == "draft"
    assert draft.document_instances.count() == 0


def test_wrong_owner_and_unauthorized_actor_are_rejected(actor):
    draft = make_dossier("titan")
    first = persist("titan", draft, actor)
    other = make_dossier("hahitantsoa")
    with pytest.raises(ValueError):
        persist("hahitantsoa", other, actor, first)
    with pytest.raises(PermissionError):
        persist("titan", draft, None)
    assert ContractRevisionProposal.objects.count() == 1


def test_database_rejects_updates_and_deletes(actor):
    draft = make_dossier("titan")
    proposal = persist("titan", draft, actor)
    with pytest.raises(IntegrityError), transaction.atomic():
        ContractRevisionProposal.objects.filter(pk=proposal.pk).update(revision_number=7)
    with pytest.raises(IntegrityError), transaction.atomic():
        ContractRevisionProposal.objects.filter(pk=proposal.pk).delete()
    proposal.refresh_from_db()
    assert proposal.revision_number == 1


def test_proposal_and_audit_roll_back_together(actor):
    draft = make_dossier("titan")
    with pytest.raises(RuntimeError), transaction.atomic():
        persist("titan", draft, actor)
        raise RuntimeError("abort")
    assert ContractRevisionProposal.objects.count() == 0
    assert AuditEvent.objects.filter(action="contract_revision_proposal.created").count() == 0


def test_database_rejects_missing_or_double_owner(actor):
    titan = make_dossier("titan")
    hahitantsoa = make_dossier("hahitantsoa")
    for owner in ({}, {"reservation_draft": titan, "hahitantsoa_event_draft": hahitantsoa}):
        with pytest.raises(IntegrityError), transaction.atomic():
            ContractRevisionProposal.objects.create(
                **owner,
                revision_number=1,
                canonical_content=b"fixture",
                content_sha256="a" * 64,
                created_by=actor,
            )


@pytest.mark.django_db(transaction=True)
def test_concurrent_identical_proposals_create_one_row_and_audit(django_user_model):
    actor = django_user_model.objects.create_user(username="concurrent-revision", is_staff=True)
    draft = make_dossier("titan")
    actor_id, draft_id = actor.pk, draft.pk
    barrier = Barrier(2)

    def worker():
        close_old_connections()
        try:
            worker_actor = django_user_model.objects.get(pk=actor_id)
            barrier.wait(timeout=10)
            return persist_contract_revision_proposal(
                scope="titan",
                dossier_id=draft_id,
                predecessor_id=None,
                content={"total_amount": "100.00"},
                actor=worker_actor,
            ).pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(worker) for _ in range(2)]
        ids = [future.result(timeout=30) for future in futures]
    assert ids[0] == ids[1]
    assert ContractRevisionProposal.objects.count() == 1
    assert AuditEvent.objects.filter(action="contract_revision_proposal.created").count() == 1


@pytest.mark.parametrize(
    "case", ["foreign_titan", "foreign_scope", "skipped_revision", "self_reference"]
)
def test_database_rejects_invalid_predecessor_even_without_service(actor, case):
    draft = make_dossier("titan")
    first = persist("titan", draft, actor)
    owner = {"reservation_draft": draft}
    number = 2
    predecessor_id = first.pk
    proposal_id = uuid4()
    if case == "foreign_titan":
        owner = {"reservation_draft": make_dossier("titan")}
    elif case == "foreign_scope":
        owner = {"hahitantsoa_event_draft": make_dossier("hahitantsoa")}
    elif case == "skipped_revision":
        number = 3
    elif case == "self_reference":
        predecessor_id = proposal_id
    with pytest.raises(IntegrityError), transaction.atomic():
        ContractRevisionProposal.objects.create(
            **owner,
            id=proposal_id,
            revision_number=number,
            predecessor_id=predecessor_id,
            canonical_content=b"invalid ancestry fixture",
            content_sha256="b" * 64,
            created_by=actor,
        )
    assert ContractRevisionProposal.objects.count() == 1

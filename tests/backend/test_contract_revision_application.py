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


@pytest.mark.parametrize(
    ("scope", "template_key"),
    [
        ("titan", "titan.invoice.v1"),
        ("titan", "shared.preparation_sheet.v1"),
        ("titan", "titan.delivery_note.v1"),
        ("hahitantsoa", "hahitantsoa.invoice.v1"),
        ("hahitantsoa", "hahitantsoa.preparation_sheet.v1"),
        ("hahitantsoa", "hahitantsoa.delivery_note.v1"),
    ],
)
def test_operational_document_keeps_its_initial_contract_application(
    scope, template_key, actor, monkeypatch, tmp_path
):
    from django.core.files.base import ContentFile
    from django.core.files.storage import FileSystemStorage

    from apps.documents.models import DocumentInstance
    from apps.documents.pdf import calculate_pdf_checksum
    from apps.documents.runtime import (
        DocumentRuntimeGenerationError,
        generate_document_instance_html,
    )
    from apps.documents.services import (
        create_document_instance_from_hahitantsoa_event_draft,
        create_document_instance_from_reservation_draft,
        generate_document_instance_pdf,
    )

    # Authorization of each document is exercised by the existing service tests.
    monkeypatch.setattr("apps.documents.services._require_document_action", lambda *_: None)
    draft = make_dossier(scope)
    if scope == "titan":
        create = create_document_instance_from_reservation_draft
        owner = {"reservation_draft": draft}
    else:
        create = create_document_instance_from_hahitantsoa_event_draft
        owner = {"event_draft": draft}
    legacy = create(**owner, template_key=template_key, actor=actor)
    assert legacy.effective_contract_application_id is None
    first = persist(scope, draft, actor)
    applied_first = receipt(scope, draft, first, actor)
    v1_document = create(**owner, template_key=template_key, actor=actor)
    assert v1_document.effective_contract_application_id == applied_first.pk

    storage = FileSystemStorage(location=tmp_path)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    pdf = b"%PDF-1.7\nsynthetic revision one\n%%EOF"
    pdf_path = storage.save("v1.pdf", ContentFile(pdf))
    DocumentInstance.objects.filter(pk=v1_document.pk).update(
        pdf_storage_path=pdf_path,
        pdf_content_checksum=calculate_pdf_checksum(pdf),
    )

    second = persist(scope, draft, actor, first, "125.00")
    pending = create(**owner, template_key=template_key, actor=actor)
    assert pending.effective_contract_application_id == applied_first.pk
    applied_second = receipt(scope, draft, second, actor, applied_first)

    class AbortPreparation(Exception):
        pass

    with pytest.raises(AbortPreparation), transaction.atomic():
        rolled_back = create(**owner, template_key=template_key, actor=actor)
        assert rolled_back.effective_contract_application_id == applied_second.pk
        raise AbortPreparation()
    assert not draft.document_instances.filter(pk=rolled_back.pk).exists()

    v2_document = create(**owner, template_key=template_key, actor=actor)
    assert v2_document.effective_contract_application_id == applied_second.pk
    legacy.refresh_from_db()
    v1_document.refresh_from_db()
    assert legacy.effective_contract_application_id is None
    assert v1_document.effective_contract_application_id == applied_first.pk
    with pytest.raises(DocumentRuntimeGenerationError) as stale:
        generate_document_instance_html(document_instance=v1_document, actor=actor, force=True)
    assert stale.value.code == "stale_operational_document_revision"
    replay = generate_document_instance_pdf(document_instance=v1_document, actor=actor)
    assert replay.pk == v1_document.pk
    with storage.open(replay.pdf_storage_path, "rb") as artifact:
        assert artifact.read() == pdf
    if "preparation_sheet" in template_key:
        from rest_framework.test import APIClient

        DocumentInstance.objects.filter(pk=v1_document.pk).update(
            status="voided", voided_at=timezone.now(), voided_by=actor, void_reason="Superseded"
        )
        client = APIClient()
        client.force_authenticate(user=actor)
        path = f"/api/v1/documents/instances/{v1_document.pk}/pdf/"
        assert client.get(path).status_code == 404
        history = client.get(path + "?history=1")
        assert history.status_code == 200
        assert b"".join(history.streaming_content) == pdf


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_operational_document_waits_for_effective_contract_commit(scope, actor, monkeypatch):
    from threading import Event

    from apps.documents.services import (
        create_document_instance_from_hahitantsoa_event_draft,
        create_document_instance_from_reservation_draft,
    )

    monkeypatch.setattr("apps.documents.services._require_document_action", lambda *_: None)
    draft = make_dossier(scope)
    first = persist(scope, draft, actor)
    applied_first = receipt(scope, draft, first, actor)
    second = persist(scope, draft, actor, first, "125.00")
    started = Event()

    def prepare():
        close_old_connections()
        try:
            started.set()
            if scope == "titan":
                document = create_document_instance_from_reservation_draft(
                    reservation_draft=draft, template_key="shared.preparation_sheet.v1", actor=actor
                )
            else:
                document = create_document_instance_from_hahitantsoa_event_draft(
                    event_draft=draft, template_key="hahitantsoa.preparation_sheet.v1", actor=actor
                )
            return document.effective_contract_application_id
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            type(draft).objects.select_for_update().get(pk=draft.pk)
            applied_second = receipt(scope, draft, second, actor, applied_first)
            result = worker.submit(prepare)
            assert started.wait(timeout=10)
        assert result.result(timeout=10) == applied_second.pk

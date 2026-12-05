"""Explicit persisted prerequisites for focused document and logistics tests."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.documents.models import DocumentInstance
from apps.payments.models import Payment


def prepare_paid_dossier(draft, *, actor=None, invoice=False):
    """Set up historical confirmed records without bypassing production authorization."""
    if actor is None:
        actor, _ = get_user_model().objects.get_or_create(username="document-fixture-actor")
    now = timezone.now()
    draft.status = "confirmed"
    draft.contract_signed_at = now
    draft.contract_signed_by = actor
    draft.required_deposit_received_at = now
    draft.required_deposit_received_by = actor
    draft.confirmed_at = now
    draft.confirmed_by = actor
    draft.save()
    domain = "titan" if draft._meta.model_name == "reservationdraft" else "hahitantsoa"
    scope = (
        {"reservation_draft": draft}
        if domain == "titan"
        else {"hahitantsoa_event_draft": draft}
    )
    amount = draft.total_amount or Decimal("0.00")
    if amount > 0:
        Payment.objects.create(
            **scope,
            amount=amount,
            payment_kind="balance",
            payment_method="cash",
            payment_status="confirmed",
            paid_at=now,
            confirmed_at=now,
            confirmed_by=actor,
        )
    if invoice:
        # These tests exercise subsequent document/stock operations, not PDF rendering.
        DocumentInstance.objects.create(
            **scope,
            customer=draft.customer,
            template_key=f"{domain}.invoice.v1",
            document_type="invoice",
            business_scope=domain,
            status="generated",
            document_reference="TEST-FA",
            reservation_public_reference=draft.public_reference,
            reservation_status=draft.status,
            pdf_storage_path="test-fixtures/issued-invoice.pdf",
            pdf_content_checksum="a" * 64,
            pdf_generated_at=now,
        )
    return draft

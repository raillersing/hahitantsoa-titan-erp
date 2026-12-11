"""Effective contract provenance for operational documents."""

from apps.documents.models import ContractRevisionApplication
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft

OPERATIONAL_CONTRACT_TEMPLATES = frozenset(
    {
        "titan.invoice.v1",
        "hahitantsoa.invoice.v1",
        "titan.delivery_note.v1",
        "hahitantsoa.delivery_note.v1",
        "shared.preparation_sheet.v1",
        "hahitantsoa.preparation_sheet.v1",
    }
)


def lock_operational_document_dossier(*, draft, template_key):
    if template_key not in OPERATIONAL_CONTRACT_TEMPLATES:
        return draft
    return type(draft).objects.select_for_update().get(pk=draft.pk)


def current_operational_application(*, draft, template_key):
    if template_key not in OPERATIONAL_CONTRACT_TEMPLATES:
        return None
    owner = (
        "reservation_draft_id"
        if isinstance(draft, ReservationDraft)
        else "hahitantsoa_event_draft_id"
    )
    return (
        ContractRevisionApplication.objects.filter(**{owner: draft.pk})
        .order_by("-revision_number")
        .first()
    )


def lock_operational_document_revision(instance):
    if instance.template_key not in OPERATIONAL_CONTRACT_TEMPLATES:
        return None
    if instance.reservation_draft_id:
        model, dossier_id = ReservationDraft, instance.reservation_draft_id
    elif instance.hahitantsoa_event_draft_id:
        model, dossier_id = HahitantsoaEventDraft, instance.hahitantsoa_event_draft_id
    else:
        return None
    draft = model.objects.select_for_update().get(pk=dossier_id)
    return current_operational_application(draft=draft, template_key=instance.template_key)

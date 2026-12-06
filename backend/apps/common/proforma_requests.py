"""Explicit first customer request for a proforma, independent of issuance."""

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.common.dossier_lifecycle import commercial_status


class ProformaRequestError(ValueError):
    pass


@transaction.atomic
def register_proforma_request(*, draft, actor):
    draft = type(draft).objects.select_for_update().get(pk=draft.pk)
    if draft.is_deleted:
        raise ProformaRequestError("Dossier supprimé.")
    if draft.proforma_requested_at is not None:
        return draft
    if commercial_status(draft) != "draft" or draft.status != "draft":
        raise ProformaRequestError(
            "La demande initiale doit être enregistrée avant l'émission du proforma."
        )
    issued = draft.document_instances.filter(document_type="proforma", issued_at__isnull=False)
    if issued.exists():
        raise ProformaRequestError("Une émission antérieure existe déjà pour ce dossier.")
    draft.proforma_requested_at = timezone.now()
    draft.save(update_fields=["proforma_requested_at", "updated_at"])
    record_audit_event_on_commit(
        actor=actor,
        action="commercial.proforma_requested",
        target_type=draft._meta.model_name,
        target_id=str(draft.pk),
        metadata={"requested_at": draft.proforma_requested_at.isoformat()},
    )
    return draft

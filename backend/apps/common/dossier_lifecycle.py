"""Read-only commercial lifecycle projection shared by Titan and Hahitantsoa."""

from django.utils import timezone


def commercial_status(draft, *, now=None):
    """Classify dossiers without modifying historical records or document validity."""
    now = now if now is not None else timezone.now()
    if draft.status in {"cancelled", "archived"}:
        return draft.status
    if draft.status == "confirmed":
        if (
            draft.contract_signed_at
            and draft.required_deposit_received_at
            and draft.confirmed_at
        ):
            return "confirmed"
        return "confirmation_incomplete"

    issued = [
        document
        for document in draft.document_instances.all()
        if document.status == "issued" and document.issued_at is not None
    ]
    contracts = [document for document in issued if document.document_type == "contract"]
    if contracts:
        contract = max(contracts, key=lambda document: (document.issued_at, str(document.pk)))
        if contract.valid_until is not None and contract.valid_until < now:
            return "contract_expired"
        if draft.contract_signed_at:
            if draft.required_deposit_received_at:
                return "confirmation_pending"
            return "contract_signed"
        return "contract_issued"
    if draft.contract_signed_at or draft.required_deposit_received_at:
        return "confirmation_incomplete"

    proformas = [document for document in issued if document.document_type == "proforma"]
    if proformas:
        proforma = max(proformas, key=lambda document: (document.issued_at, str(document.pk)))
        if proforma.valid_until is not None and proforma.valid_until < now:
            return "proforma_expired"
        return "proforma_issued"
    return "draft"

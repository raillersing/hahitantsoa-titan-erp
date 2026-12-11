from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.documents.authorization import DOCUMENT_BLOCKER_MESSAGES, document_action_blocker
from apps.documents.commercial import (
    CommercialDocumentContext,
    CommercialDocumentContextError,
    build_reservation_draft_commercial_document_context,
)
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.documents.operational_revision import (
    current_operational_application,
    lock_operational_document_dossier,
    lock_operational_document_revision,
)
from apps.documents.pdf import (
    DocumentPDFGenerationError,
    MockPDFGenerator,
    build_pdf_artifact_storage_path,
    calculate_pdf_checksum,
    get_pdf_generator,
)
from apps.documents.runtime import (
    DocumentRuntimeGenerationError,
    generate_document_instance_html,
)
from apps.documents.selectors import get_document_instance_by_id
from apps.finance.models import FinanceBankProfile
from apps.finance.services import get_default_finance_bank_profile
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft

TITAN_PROFORMA_TEMPLATE_KEY = "titan.proforma.v1"
HAHITANTSOA_PROFORMA_TEMPLATE_KEY = "hahitantsoa.proforma.v1"
DEFAULT_PROFORMA_VALIDITY_DAYS = 15
DOCUMENT_REFERENCE_SUFFIX_BY_TEMPLATE_KEY = {
    "titan.proforma.v1": "PF",
    "hahitantsoa.proforma.v1": "PF",
    "titan.material_contract.v1": "CT",
    "hahitantsoa.contract.v1": "CT",
    "shared.preparation_sheet.v1": "FP",
    "hahitantsoa.preparation_sheet.v1": "FP",
    "titan.delivery_note.v1": "BL",
    "hahitantsoa.delivery_note.v1": "BL",
    "shared.return_note.v1": "BR",
    "titan.invoice.v1": "FA",
    "hahitantsoa.invoice.v1": "FA",
    "titan.breakage_repair_invoice.v1": "FC",
    "hahitantsoa.breakage_repair_invoice.v1": "FC",
    "hahitantsoa.liability_release.v1": "DR",
}
TITAN_CONTRACT_TEMPLATE_KEYS = {
    "titan.material_contract.v1",
    "titan.material_amendment.v1",
}
HAHITANTSOA_CONTRACT_TEMPLATE_KEY = "hahitantsoa.contract.v1"
CONTRACT_TEMPLATE_KEY_BY_PROFORMA_SCOPE = {
    "hahitantsoa": HAHITANTSOA_CONTRACT_TEMPLATE_KEY,
    "titan": "titan.material_contract.v1",
}
SUPPORTED_RESERVATION_DRAFT_DOCUMENT_TEMPLATE_KEYS = (
    "titan.proforma.v1",
    "titan.delivery_note.v1",
    "titan.material_contract.v1",
    "titan.material_amendment.v1",
    "titan.invoice.v1",
    "titan.breakage_repair_invoice.v1",
    "shared.return_note.v1",
    "shared.preparation_sheet.v1",
    "shared.internal_release_note.v1",
    "shared.supplier_purchase_order.v1",
)
SUPPORTED_HAHITANTSOA_EVENT_DRAFT_DOCUMENT_TEMPLATE_KEYS = (
    HAHITANTSOA_PROFORMA_TEMPLATE_KEY,
    HAHITANTSOA_CONTRACT_TEMPLATE_KEY,
    "hahitantsoa.contract_amendment.v1",
    "hahitantsoa.invoice.v1",
    "hahitantsoa.liability_release.v1",
    "hahitantsoa.delivery_note.v1",
    "hahitantsoa.preparation_sheet.v1",
    "hahitantsoa.breakage_repair_invoice.v1",
    "shared.return_note.v1",
    "shared.preparation_sheet.v1",
    "shared.internal_release_note.v1",
    "shared.supplier_purchase_order.v1",
)
UNSUPPORTED_RESERVATION_DRAFT_DOCUMENT_TEMPLATE_KEY = (
    "unsupported_reservation_draft_document_template_key"
)


class ProformaActionError(ValueError):
    """Raised when a proforma cannot be converted or voided safely."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def get_titan_contract_validity_days() -> int:
    days = getattr(settings, "TITAN_CONTRACT_VALIDITY_DAYS", 15)
    if type(days) is not int or not 1 <= days <= 365:
        raise ImproperlyConfigured("TITAN_CONTRACT_VALIDITY_DAYS must be between 1 and 365.")
    return days


def build_document_reference(*, public_reference: str, template_key: str) -> str:
    """Apply the approved document suffix when the template has one."""
    suffix = DOCUMENT_REFERENCE_SUFFIX_BY_TEMPLATE_KEY.get(template_key)
    if not public_reference or suffix is None:
        return ""
    return f"{public_reference}-{suffix}"


def build_amendment_document_reference(*, public_reference: str, amendment_sequence: int) -> str:
    """Build the approved sequential reference for an amendment document."""
    return f"{public_reference}-AV-{amendment_sequence:02d}"


def _get_locked_document_instance(*, document_instance_id) -> DocumentInstance:
    # The draft links are nullable: select_related() would create outer joins that
    # PostgreSQL correctly refuses to lock. The source document row is the
    # idempotency boundary, so lock only that row and load its link lazily.
    instance = DocumentInstance.objects.select_for_update().filter(id=document_instance_id).first()
    if instance is None:
        raise DocumentInstance.DoesNotExist
    return instance


def _get_contract_template_key_for_proforma(*, instance: DocumentInstance) -> str:
    from apps.documents.registry import get_document_template_definition

    template = get_document_template_definition(instance.template_key)
    if (
        template is None
        or template.document_type != "proforma"
        or template.business_scope != instance.business_scope
        or instance.document_type != "proforma"
    ):
        raise ProformaActionError(
            "Only registered proforma documents can use this action.",
            code="invalid_proforma_document",
        )

    contract_template_key = CONTRACT_TEMPLATE_KEY_BY_PROFORMA_SCOPE.get(template.business_scope)
    if contract_template_key is None:
        raise ProformaActionError(
            "This proforma business scope has no contract template.",
            code="proforma_contract_template_missing",
        )
    return contract_template_key


def _validate_convertible_proforma(*, instance: DocumentInstance) -> str:
    contract_template_key = _get_contract_template_key_for_proforma(instance=instance)
    if instance.status == DocumentInstanceStatus.VOIDED:
        raise ProformaActionError(
            "Cannot convert a voided proforma to a contract.", code="proforma_voided"
        )
    if instance.issued_at is None or instance.valid_until is None:
        raise ProformaActionError(
            "A proforma must be issued as a final PDF before conversion.",
            code="proforma_not_issued",
        )
    if instance.valid_until is not None and instance.valid_until < timezone.now():
        raise ProformaActionError(
            "This proforma has expired and cannot be converted.", code="proforma_expired"
        )
    if instance.reservation_draft_id is None and instance.hahitantsoa_event_draft_id is None:
        raise ProformaActionError(
            "A proforma must be linked to a draft before conversion.",
            code="proforma_draft_missing",
        )
    return contract_template_key


def _converted_contract_for_proforma(
    *,
    instance: DocumentInstance,
    contract_template_key: str,
) -> DocumentInstance | None:
    conversion_note = f"Converted from proforma {instance.id}"
    source_filter = (
        Q(reservation_draft_id=instance.reservation_draft_id)
        if instance.reservation_draft_id is not None
        else Q(hahitantsoa_event_draft_id=instance.hahitantsoa_event_draft_id)
    )
    return (
        DocumentInstance.objects.filter(
            source_filter,
            template_key=contract_template_key,
            notes=conversion_note,
        )
        .order_by("created_at", "id")
        .first()
    )


@transaction.atomic
def prepare_contract_from_proforma(
    *,
    document_instance_id,
    actor: object | None,
) -> tuple[DocumentInstance, bool]:
    """Prepare the scope-correct contract for a proforma without confirmation."""

    instance = _get_locked_document_instance(document_instance_id=document_instance_id)
    contract_template_key = _validate_convertible_proforma(instance=instance)
    existing_contract = _converted_contract_for_proforma(
        instance=instance,
        contract_template_key=contract_template_key,
    )
    if existing_contract is not None:
        return existing_contract, False

    conversion_note = f"Converted from proforma {instance.id}"
    # ponytail: locking the source row serializes repeated conversions without a schema change.
    if instance.reservation_draft_id is not None:
        contract = create_document_instance_from_reservation_draft(
            reservation_draft=instance.reservation_draft,
            template_key=contract_template_key,
            actor=actor,
            notes=conversion_note,
        )
    else:
        contract = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=instance.hahitantsoa_event_draft,
            template_key=contract_template_key,
            actor=actor,
            notes=conversion_note,
        )

    record_audit_event_on_commit(
        actor=actor,
        action="document.proforma_converted_to_contract",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "source_instance_id": str(instance.id),
            "new_instance_id": str(contract.id),
            "contract_template_key": contract_template_key,
        },
    )
    return contract, True


@transaction.atomic
def void_proforma(
    *, document_instance_id, actor: object | None, reason: str = ""
) -> DocumentInstance:
    instance = _get_locked_document_instance(document_instance_id=document_instance_id)
    _get_contract_template_key_for_proforma(instance=instance)
    if instance.status == DocumentInstanceStatus.VOIDED:
        raise ProformaActionError(
            "This proforma is already voided.", code="proforma_already_voided"
        )

    instance.status = DocumentInstanceStatus.VOIDED
    instance.voided_at = timezone.now()
    instance.voided_by = actor
    instance.void_reason = reason
    instance.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
    record_audit_event_on_commit(
        actor=actor,
        action="document.proforma_voided",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={"template_key": instance.template_key, "reason": instance.void_reason},
    )
    return instance


def get_supported_reservation_draft_document_template_keys() -> tuple[str, ...]:
    return SUPPORTED_RESERVATION_DRAFT_DOCUMENT_TEMPLATE_KEYS


def validate_supported_reservation_draft_document_template_key(template_key: str) -> None:
    if template_key in SUPPORTED_RESERVATION_DRAFT_DOCUMENT_TEMPLATE_KEYS:
        return

    raise CommercialDocumentContextError(
        f"Unsupported reservation draft document template key: {template_key}",
        code=UNSUPPORTED_RESERVATION_DRAFT_DOCUMENT_TEMPLATE_KEY,
    )


def validate_supported_hahitantsoa_event_draft_document_template_key(template_key: str) -> None:
    if template_key in SUPPORTED_HAHITANTSOA_EVENT_DRAFT_DOCUMENT_TEMPLATE_KEYS:
        return

    raise CommercialDocumentContextError(
        f"Unsupported Hahitantsoa event draft document template key: {template_key}",
        code="unsupported_hahitantsoa_event_draft_document_template_key",
    )


def active_reservation_drafts_for_commercial_document_context():
    return (
        ReservationDraft.objects.filter(is_deleted=False)
        .select_related("customer")
        .prefetch_related("customer__contact_points", "lines__inventory_item")
        .order_by("-created_at", "public_reference")
    )


def get_reservation_draft_commercial_document_context_service(
    *,
    reservation_draft_id,
    template_key: str,
) -> CommercialDocumentContext:
    reservation_draft = (
        active_reservation_drafts_for_commercial_document_context()
        .filter(id=reservation_draft_id)
        .first()
    )
    if reservation_draft is None:
        raise ReservationDraft.DoesNotExist

    return build_reservation_draft_commercial_document_context(
        reservation_draft=reservation_draft,
        template_key=template_key,
    )


def commercial_document_context_to_titan_proforma_preview_payload(
    *,
    context: CommercialDocumentContext,
) -> dict[str, object]:
    return {
        "document_type": context.template.document_type,
        "business_scope": context.template.business_scope,
        "template_key": context.template.key,
        "template": {
            "key": context.template.key,
            "business_scope": context.template.business_scope,
            "document_type": context.template.document_type,
            "label": context.template.label,
            "version": context.template.version,
            "status": context.template.status,
            "source_kind": context.template.source_kind,
            "source_reference": context.template.source_reference,
            "template_path": context.template.template_path,
            "preview_path": context.template.preview_path,
            "validated_by_client": context.template.validated_by_client,
            "notes": context.template.notes,
        },
        "reservation_draft": {
            "id": context.reservation_draft.reservation_draft_id,
            "public_reference": context.reservation_draft.public_reference,
            "status": context.reservation_draft.status,
            "customer_id": context.reservation_draft.customer.customer_id,
            "customer_display_name": context.reservation_draft.customer.display_name,
            "start_at": context.reservation_draft.start_at,
            "end_at": context.reservation_draft.end_at,
            "notes": context.reservation_draft.notes,
            "lines": [
                {
                    "id": line.reservation_draft_line_id,
                    "inventory_item_id": line.inventory_item_id,
                    "inventory_item_name": line.inventory_item_name,
                    "inventory_item_kind": line.inventory_item_kind,
                    "quantity": line.quantity,
                    "notes": line.notes,
                }
                for line in context.reservation_draft.lines
            ],
            "created_at": context.reservation_draft.created_at,
            "updated_at": context.reservation_draft.updated_at,
        },
        "scope_flags": {
            "pdf_runtime_generated": context.runtime_scope_flags.pdf_runtime_generated,
            "reservation_confirmed": False,
            "inventory_blocked": context.runtime_scope_flags.inventory_blocked,
            "payment_created": context.runtime_scope_flags.payment_created,
            "invoice_created": context.runtime_scope_flags.invoice_created,
            "contract_created": context.runtime_scope_flags.contract_created,
        },
    }


def get_titan_proforma_draft_preview_payload_service(
    *,
    reservation_draft_id,
) -> dict[str, object]:
    context = get_reservation_draft_commercial_document_context_service(
        reservation_draft_id=reservation_draft_id,
        template_key=TITAN_PROFORMA_TEMPLATE_KEY,
    )
    return commercial_document_context_to_titan_proforma_preview_payload(context=context)


def commercial_document_context_to_document_instance_kwargs(
    *,
    reservation_draft: ReservationDraft,
    context: CommercialDocumentContext,
    actor_id: object | None,
    notes: str,
    proforma_validity_days: int | None = None,
    bank_profile: FinanceBankProfile | None = None,
    document_date=None,
    document_reference: str | None = None,
) -> dict[str, object]:
    bank_profile = bank_profile or get_default_finance_bank_profile(
        business_scope=context.template.business_scope
    )
    if (
        bank_profile is not None
        and bank_profile.account.business_scope != context.template.business_scope
    ):
        raise CommercialDocumentContextError(
            "The selected bank does not belong to the document business scope.",
            code="bank_scope_mismatch",
        )
    return {
        "reservation_draft": reservation_draft,
        "customer": reservation_draft.customer,
        "template_key": context.template.key,
        "template_version": context.template.version,
        "template_label": context.template.label,
        "business_scope": context.template.business_scope,
        "document_type": context.template.document_type,
        "template_status": context.template.status,
        "template_source_kind": context.template.source_kind,
        "template_source_reference": context.template.source_reference,
        "template_path": context.template.template_path,
        "template_preview_path": context.template.preview_path,
        "template_validated_by_client": context.template.validated_by_client,
        "template_notes": context.template.notes,
        "document_reference": (
            document_reference
            if document_reference is not None
            else build_document_reference(
                public_reference=context.reservation_draft.public_reference,
                template_key=context.template.key,
            )
        ),
        "reservation_public_reference": context.reservation_draft.public_reference,
        "reservation_status": context.reservation_draft.status,
        "customer_display_name": context.reservation_draft.customer.display_name,
        "customer_party_type": context.reservation_draft.customer.party_type,
        "customer_email": context.reservation_draft.customer.email,
        "customer_phone": context.reservation_draft.customer.phone,
        "customer_contact_points_snapshot": [
            {
                "kind": contact_point.kind,
                "value": contact_point.value,
                "label": contact_point.label,
            }
            for contact_point in context.reservation_draft.customer.contact_points
        ],
        "customer_address": context.reservation_draft.customer.address,
        "customer_civilite": context.reservation_draft.customer.civilite,
        "customer_birth_date": context.reservation_draft.customer.birth_date,
        "customer_birth_place": context.reservation_draft.customer.birth_place,
        "customer_id_type": context.reservation_draft.customer.id_type,
        "customer_id_number": context.reservation_draft.customer.id_number,
        "customer_id_issue_date": context.reservation_draft.customer.id_issue_date,
        "customer_id_issue_place": context.reservation_draft.customer.id_issue_place,
        "customer_id_duplicata_date": context.reservation_draft.customer.id_duplicata_date,
        "customer_id_duplicata_place": context.reservation_draft.customer.id_duplicata_place,
        "customer_nif": context.reservation_draft.customer.nif,
        "customer_stat": context.reservation_draft.customer.stat,
        "customer_rcs": context.reservation_draft.customer.rcs,
        "customer_representative_name": context.reservation_draft.customer.representative_name,
        "customer_representative_role": context.reservation_draft.customer.representative_role,
        "bank_profile": bank_profile,
        "bank_name": bank_profile.bank_name if bank_profile else "",
        "bank_branch": bank_profile.branch if bank_profile else "",
        "bank_account_holder": bank_profile.account_holder if bank_profile else "",
        "bank_account_number": bank_profile.account_number if bank_profile else "",
        "bank_rib": bank_profile.rib if bank_profile else "",
        "bank_iban": bank_profile.iban if bank_profile else "",
        "bank_swift_bic": bank_profile.swift_bic if bank_profile else "",
        "status": "prepared",
        "prepared_at": timezone.now(),
        "prepared_by_id": actor_id,
        "proforma_validity_days": (
            proforma_validity_days if context.template.document_type == "proforma" else None
        ),
        "valid_until": (
            timezone.now() + timedelta(days=get_titan_contract_validity_days())
            if context.template.document_type in {"contract", "material_contract"}
            else None
        ),
        "document_date": document_date,
        "notes": notes,
    }


def get_document_instance_contract_warnings(
    *, document_instance: DocumentInstance
) -> list[dict[str, str]]:
    """Return non-blocking missing-identity warnings for Titan contract documents."""
    if document_instance.template_key not in TITAN_CONTRACT_TEMPLATE_KEYS:
        return []

    warnings: list[dict[str, str]] = []

    def add_warning(field: str, label: str) -> None:
        warnings.append({"field": field, "label": label})

    if not document_instance.customer_display_name:
        add_warning("customer_display_name", "Nom ou raison sociale")
    if not document_instance.customer_address:
        add_warning("customer_address", "Adresse ou siège social")
    if not document_instance.customer_contact_points_snapshot and not (
        document_instance.customer_email or document_instance.customer_phone
    ):
        add_warning("customer_contacts", "Au moins un téléphone ou une adresse e-mail")

    if document_instance.customer_party_type == "company":
        fields = (
            ("customer_nif", "NIF"),
            ("customer_stat", "STAT"),
            ("customer_rcs", "RCS"),
            ("customer_representative_name", "Nom du représentant"),
            ("customer_representative_role", "Fonction du représentant"),
        )
    else:
        fields = (
            ("customer_birth_date", "Date de naissance"),
            ("customer_birth_place", "Lieu de naissance"),
            ("customer_id_type", "Type de pièce d'identité"),
            ("customer_id_number", "Numéro de pièce d'identité"),
            ("customer_id_issue_date", "Date de délivrance"),
            ("customer_id_issue_place", "Lieu de délivrance"),
        )
    for field, label in fields:
        if not getattr(document_instance, field):
            add_warning(field, label)

    return warnings


def hahitantsoa_event_draft_document_instance_kwargs(
    *,
    event_draft: HahitantsoaEventDraft,
    template_key: str,
    actor_id: object | None,
    notes: str,
    proforma_validity_days: int | None = None,
    bank_profile: FinanceBankProfile | None = None,
    document_date=None,
    document_reference: str | None = None,
) -> dict[str, object]:
    from apps.documents.registry import get_document_template_definition

    template_definition = get_document_template_definition(template_key)
    if template_definition is None:
        raise CommercialDocumentContextError(
            f"Unknown commercial document template key: {template_key}",
            code="unknown_commercial_document_template_key",
        )
    bank_profile = bank_profile or get_default_finance_bank_profile(
        business_scope=template_definition.business_scope
    )
    if (
        bank_profile is not None
        and bank_profile.account.business_scope != template_definition.business_scope
    ):
        raise CommercialDocumentContextError(
            "The selected bank does not belong to the document business scope.",
            code="bank_scope_mismatch",
        )

    contract_valid_until = None
    if template_definition.document_type == "contract":
        from apps.hahitantsoa.commercial_terms import get_hahitantsoa_commercial_terms

        terms = get_hahitantsoa_commercial_terms()
        contract_valid_until = timezone.now() + timedelta(days=terms.contract_validity_days)

    return {
        "hahitantsoa_event_draft": event_draft,
        "event_period_snapshot": (
            {
                "start_at": event_draft.start_at.isoformat(),
                "end_at": event_draft.end_at.isoformat(),
                "duration_option": event_draft.duration_option,
                "duration_label": event_draft.get_duration_option_display(),
            }
            if template_definition.document_type == "invoice"
            else None
        ),
        "customer": event_draft.customer,
        "template_key": template_definition.key,
        "template_version": template_definition.version,
        "template_label": template_definition.label,
        "business_scope": template_definition.business_scope,
        "document_type": template_definition.document_type,
        "template_status": template_definition.status,
        "template_source_kind": template_definition.source_kind,
        "template_source_reference": template_definition.source_reference,
        "template_path": template_definition.template_path,
        "template_preview_path": template_definition.preview_path,
        "template_validated_by_client": template_definition.validated_by_client,
        "template_notes": template_definition.notes,
        "document_reference": (
            document_reference
            if document_reference is not None
            else build_document_reference(
                public_reference=event_draft.public_reference,
                template_key=template_definition.key,
            )
        ),
        "reservation_public_reference": event_draft.public_reference,
        "reservation_status": event_draft.status,
        "customer_display_name": event_draft.customer.display_name,
        "customer_party_type": event_draft.customer.party_type,
        "customer_email": event_draft.customer.email,
        "customer_phone": event_draft.customer.phone,
        "customer_contact_points_snapshot": [
            {
                "kind": contact_point.kind,
                "value": contact_point.value,
                "label": contact_point.label,
            }
            for contact_point in sorted(
                event_draft.customer.contact_points.all(),
                key=lambda contact_point: (
                    not contact_point.is_primary,
                    contact_point.kind,
                    contact_point.created_at,
                    contact_point.id,
                ),
            )
        ],
        "customer_address": event_draft.customer.address,
        "customer_civilite": event_draft.customer.civilite,
        "customer_birth_date": event_draft.customer.birth_date,
        "customer_birth_place": event_draft.customer.birth_place,
        "customer_id_type": event_draft.customer.id_type,
        "customer_id_number": event_draft.customer.id_number,
        "customer_id_issue_date": event_draft.customer.id_issue_date,
        "customer_id_issue_place": event_draft.customer.id_issue_place,
        "customer_id_duplicata_date": event_draft.customer.id_duplicata_date,
        "customer_id_duplicata_place": event_draft.customer.id_duplicata_place,
        "customer_nif": event_draft.customer.nif,
        "customer_stat": event_draft.customer.stat,
        "customer_rcs": event_draft.customer.rcs,
        "customer_representative_name": event_draft.customer.representative_name,
        "customer_representative_role": event_draft.customer.representative_role,
        "bank_profile": bank_profile,
        "bank_name": bank_profile.bank_name if bank_profile else "",
        "bank_branch": bank_profile.branch if bank_profile else "",
        "bank_account_holder": bank_profile.account_holder if bank_profile else "",
        "bank_account_number": bank_profile.account_number if bank_profile else "",
        "bank_rib": bank_profile.rib if bank_profile else "",
        "bank_iban": bank_profile.iban if bank_profile else "",
        "bank_swift_bic": bank_profile.swift_bic if bank_profile else "",
        "status": "prepared",
        "prepared_at": timezone.now(),
        "prepared_by_id": actor_id,
        "proforma_validity_days": (
            proforma_validity_days if template_definition.document_type == "proforma" else None
        ),
        "valid_until": contract_valid_until,
        "document_date": document_date,
        "notes": notes,
    }


def _require_document_action(draft, template_key, error_type):
    blocker = document_action_blocker(draft, template_key)
    if blocker:
        raise error_type(DOCUMENT_BLOCKER_MESSAGES[blocker], code=blocker)


@transaction.atomic
def create_document_instance_from_reservation_draft(
    *,
    reservation_draft: ReservationDraft,
    template_key: str,
    actor: object | None = None,
    notes: str = "",
    proforma_validity_days: int | None = None,
    bank_profile: FinanceBankProfile | None = None,
    document_date=None,
    amendment_sequence: int | None = None,
    amendment_source_document_id=None,
) -> DocumentInstance:
    reservation_draft = lock_operational_document_dossier(
        draft=reservation_draft, template_key=template_key
    )
    _require_document_action(reservation_draft, template_key, CommercialDocumentContextError)
    context = build_reservation_draft_commercial_document_context(
        reservation_draft=reservation_draft,
        template_key=template_key,
    )
    validate_supported_reservation_draft_document_template_key(template_key)
    document_reference = None
    if context.template.document_type == "invoice":
        existing_invoice = (
            reservation_draft.document_instances.filter(document_type="invoice")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_invoice and existing_invoice.document_reference:
            document_reference = existing_invoice.document_reference
            document_date = existing_invoice.document_date or timezone.localdate()
        else:
            from apps.common.sequences import generate_next_public_reference
            from apps.documents.models import NumberingSequenceType

            document_reference = generate_next_public_reference(
                brand="titan", sequence_type=NumberingSequenceType.INVOICE
            )
            document_date = timezone.localdate()
    elif context.template.document_type == "delivery_note":
        existing_bl = (
            reservation_draft.document_instances.filter(document_type="delivery_note")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_bl and existing_bl.document_reference:
            document_reference = existing_bl.document_reference
            if document_date is None:
                document_date = existing_bl.document_date
        else:
            from apps.common.sequences import generate_next_public_reference
            from apps.documents.models import NumberingSequenceType

            document_reference = generate_next_public_reference(
                brand="titan", sequence_type=NumberingSequenceType.DELIVERY_NOTE
            )
        if document_date is None:
            document_date = timezone.localtime(reservation_draft.start_at).date() - timedelta(
                days=1
            )
    elif document_date is not None:
        raise CommercialDocumentContextError(
            "Document date can only be set for delivery notes or generated invoices.",
            code="document_date_not_applicable",
        )
    if context.template.document_type == "proforma":
        if proforma_validity_days is None:
            proforma_validity_days = DEFAULT_PROFORMA_VALIDITY_DAYS
        elif not 1 <= proforma_validity_days <= 365:
            raise CommercialDocumentContextError(
                "Proforma validity must be between 1 and 365 calendar days.",
                code="invalid_proforma_validity_days",
            )
    elif proforma_validity_days is not None:
        raise CommercialDocumentContextError(
            "Proforma validity can only be set for proforma documents.",
            code="proforma_validity_not_applicable",
        )
    actor_id = getattr(actor, "pk", None)

    instance = DocumentInstance.objects.create(
        effective_contract_application=current_operational_application(
            draft=reservation_draft, template_key=template_key
        ),
        **commercial_document_context_to_document_instance_kwargs(
            reservation_draft=reservation_draft,
            context=context,
            actor_id=actor_id,
            notes=notes,
            proforma_validity_days=proforma_validity_days,
            bank_profile=bank_profile,
            document_date=document_date,
            document_reference=document_reference,
        ),
    )
    if amendment_sequence is not None or amendment_source_document_id is not None:
        instance.amendment_sequence = amendment_sequence
        instance.amendment_source_document_id = amendment_source_document_id
        if template_key == "titan.material_amendment.v1" and amendment_sequence is not None:
            instance.document_reference = build_amendment_document_reference(
                public_reference=reservation_draft.public_reference,
                amendment_sequence=amendment_sequence,
            )
        instance.save(
            update_fields=[
                "amendment_sequence",
                "amendment_source_document_id",
                "document_reference",
                "updated_at",
            ]
        )
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_prepared",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "reservation_draft_id": str(reservation_draft.id),
            "template_key": template_key,
            "status": instance.status,
        },
    )
    return instance


def get_reservation_draft_document_instance_or_404(
    *,
    reservation_draft: ReservationDraft,
    document_instance_id,
) -> DocumentInstance:
    instance = get_document_instance_by_id(document_instance_id=document_instance_id)
    if instance is None or instance.reservation_draft_id != reservation_draft.id:
        raise DocumentInstance.DoesNotExist
    return instance


@transaction.atomic
def create_document_instance_from_hahitantsoa_event_draft(
    *,
    event_draft: HahitantsoaEventDraft,
    template_key: str,
    actor: object | None = None,
    notes: str = "",
    proforma_validity_days: int | None = None,
    bank_profile: FinanceBankProfile | None = None,
    document_date=None,
    amendment_sequence: int | None = None,
    amendment_source_document_id=None,
) -> DocumentInstance:
    validate_supported_hahitantsoa_event_draft_document_template_key(template_key)
    event_draft = lock_operational_document_dossier(draft=event_draft, template_key=template_key)
    _require_document_action(event_draft, template_key, CommercialDocumentContextError)
    from apps.documents.registry import get_document_template_definition

    template_definition = get_document_template_definition(template_key)
    doc_type = template_definition.document_type if template_definition else ""
    document_reference = None

    if doc_type == "invoice":
        existing_invoice = (
            event_draft.document_instances.filter(document_type="invoice")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_invoice and existing_invoice.document_reference:
            document_reference = existing_invoice.document_reference
            document_date = existing_invoice.document_date or timezone.localdate()
        else:
            from apps.common.sequences import generate_next_public_reference
            from apps.documents.models import NumberingSequenceType

            document_reference = generate_next_public_reference(
                brand="hahitantsoa", sequence_type=NumberingSequenceType.INVOICE
            )
            document_date = timezone.localdate()
    elif doc_type == "delivery_note" or template_key == "hahitantsoa.delivery_note.v1":
        existing_bl = (
            event_draft.document_instances.filter(document_type="delivery_note")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_bl and existing_bl.document_reference:
            document_reference = existing_bl.document_reference
            if document_date is None:
                document_date = existing_bl.document_date
        else:
            from apps.common.sequences import generate_next_public_reference
            from apps.documents.models import NumberingSequenceType

            document_reference = generate_next_public_reference(
                brand="hahitantsoa", sequence_type=NumberingSequenceType.DELIVERY_NOTE
            )
        if document_date is None:
            # Date agreed in contract: event start date
            document_date = timezone.localtime(event_draft.start_at).date()
    elif document_date is not None:
        raise CommercialDocumentContextError(
            "Document date can only be set for delivery notes or generated invoices.",
            code="document_date_not_applicable",
        )
    if template_key == HAHITANTSOA_PROFORMA_TEMPLATE_KEY:
        if proforma_validity_days is None:
            proforma_validity_days = DEFAULT_PROFORMA_VALIDITY_DAYS
        elif not 1 <= proforma_validity_days <= 365:
            raise CommercialDocumentContextError(
                "Proforma validity must be between 1 and 365 calendar days.",
                code="invalid_proforma_validity_days",
            )
    elif proforma_validity_days is not None:
        raise CommercialDocumentContextError(
            "Proforma validity can only be set for proforma documents.",
            code="proforma_validity_not_applicable",
        )
    actor_id = getattr(actor, "pk", None)
    instance = DocumentInstance.objects.create(
        effective_contract_application=current_operational_application(
            draft=event_draft, template_key=template_key
        ),
        **hahitantsoa_event_draft_document_instance_kwargs(
            event_draft=event_draft,
            template_key=template_key,
            actor_id=actor_id,
            notes=notes,
            proforma_validity_days=proforma_validity_days,
            bank_profile=bank_profile,
            document_date=document_date,
            document_reference=document_reference,
        ),
    )
    if amendment_sequence is not None or amendment_source_document_id is not None:
        instance.amendment_sequence = amendment_sequence
        instance.amendment_source_document_id = amendment_source_document_id
        if template_key == "hahitantsoa.contract_amendment.v1" and amendment_sequence is not None:
            instance.document_reference = build_amendment_document_reference(
                public_reference=event_draft.public_reference,
                amendment_sequence=amendment_sequence,
            )
        instance.save(
            update_fields=[
                "amendment_sequence",
                "amendment_source_document_id",
                "document_reference",
                "updated_at",
            ]
        )
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_prepared",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "hahitantsoa_event_draft_id": str(event_draft.id),
            "template_key": template_key,
            "status": instance.status,
        },
    )
    return instance


def get_hahitantsoa_event_draft_document_instance_or_404(
    *,
    event_draft: HahitantsoaEventDraft,
    document_instance_id,
) -> DocumentInstance:
    instance = get_document_instance_by_id(document_instance_id=document_instance_id)
    if instance is None or instance.hahitantsoa_event_draft_id != event_draft.id:
        raise DocumentInstance.DoesNotExist
    return instance


@transaction.atomic
def generate_reservation_draft_document_instance_html(
    *,
    reservation_draft: ReservationDraft,
    document_instance_id,
    actor: object | None = None,
) -> DocumentInstance:
    instance = get_reservation_draft_document_instance_or_404(
        reservation_draft=reservation_draft,
        document_instance_id=document_instance_id,
    )
    if instance.status != DocumentInstanceStatus.PREPARED:
        raise DocumentRuntimeGenerationError(
            f"Cannot generate document from status: {instance.status}",
            code="invalid_document_status_for_generation",
        )
    _require_document_action(
        instance.reservation_draft or instance.hahitantsoa_event_draft,
        instance.template_key,
        DocumentRuntimeGenerationError,
    )
    result = generate_document_instance_html(document_instance=instance, actor=actor)
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_generated",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "reservation_draft_id": str(reservation_draft.id),
            "template_key": instance.template_key,
            "status": instance.status,
            "content_checksum": result.content_checksum,
        },
    )
    return result.document_instance


@transaction.atomic
def generate_hahitantsoa_event_draft_document_instance_html(
    *,
    event_draft: HahitantsoaEventDraft,
    document_instance_id,
    actor: object | None = None,
) -> DocumentInstance:
    instance = get_hahitantsoa_event_draft_document_instance_or_404(
        event_draft=event_draft,
        document_instance_id=document_instance_id,
    )
    if instance.status != DocumentInstanceStatus.PREPARED:
        raise DocumentRuntimeGenerationError(
            f"Cannot generate document from status: {instance.status}",
            code="invalid_document_status_for_generation",
        )
    _require_document_action(
        instance.reservation_draft or instance.hahitantsoa_event_draft,
        instance.template_key,
        DocumentRuntimeGenerationError,
    )
    result = generate_document_instance_html(document_instance=instance, actor=actor)
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_generated",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "hahitantsoa_event_draft_id": str(event_draft.id),
            "template_key": instance.template_key,
            "status": instance.status,
            "content_checksum": result.content_checksum,
        },
    )
    return result.document_instance


@transaction.atomic
def ensure_reservation_draft_preparation_document(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None = None,
) -> DocumentInstance:
    """Create and emit the internal preparation sheet exactly once for a reservation."""
    reservation_draft = lock_operational_document_dossier(
        draft=reservation_draft, template_key="shared.preparation_sheet.v1"
    )
    effective = current_operational_application(
        draft=reservation_draft, template_key="shared.preparation_sheet.v1"
    )
    preparation = (
        DocumentInstance.objects.select_for_update()
        .filter(
            reservation_draft=reservation_draft,
            template_key="shared.preparation_sheet.v1",
            effective_contract_application=effective,
            status__in=(
                DocumentInstanceStatus.PREPARED,
                DocumentInstanceStatus.GENERATED,
                DocumentInstanceStatus.ISSUED,
            ),
        )
        .order_by("created_at", "id")
        .first()
    )
    if preparation is None:
        preparation = create_document_instance_from_reservation_draft(
            reservation_draft=reservation_draft,
            template_key="shared.preparation_sheet.v1",
            actor=actor,
            notes="Bon de préparation interne généré avec le bon de livraison.",
        )
    if preparation.status == DocumentInstanceStatus.PREPARED:
        preparation = generate_reservation_draft_document_instance_html(
            reservation_draft=reservation_draft,
            document_instance_id=preparation.id,
            actor=actor,
        )
    if preparation.pdf_storage_path is None:
        preparation = generate_document_instance_pdf(document_instance=preparation, actor=actor)
    return preparation


@transaction.atomic
def ensure_hahitantsoa_preparation_document(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None = None,
) -> DocumentInstance:
    """Create and emit the Hahitantsoa checking sheet exactly once."""
    event_draft = lock_operational_document_dossier(
        draft=event_draft, template_key="hahitantsoa.preparation_sheet.v1"
    )
    effective = current_operational_application(
        draft=event_draft, template_key="hahitantsoa.preparation_sheet.v1"
    )
    preparation = (
        DocumentInstance.objects.select_for_update()
        .filter(
            hahitantsoa_event_draft=event_draft,
            template_key="hahitantsoa.preparation_sheet.v1",
            effective_contract_application=effective,
            status__in=(
                DocumentInstanceStatus.PREPARED,
                DocumentInstanceStatus.GENERATED,
                DocumentInstanceStatus.ISSUED,
            ),
        )
        .order_by("created_at", "id")
        .first()
    )
    if preparation is None:
        preparation = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=event_draft,
            template_key="hahitantsoa.preparation_sheet.v1",
            actor=actor,
            notes="Checklist manuelle Hahitantsoa générée avec le bon de livraison.",
        )
    if preparation.status == DocumentInstanceStatus.PREPARED:
        preparation = generate_hahitantsoa_event_draft_document_instance_html(
            event_draft=event_draft,
            document_instance_id=preparation.id,
            actor=actor,
        )
    if preparation.pdf_storage_path is None:
        preparation = generate_document_instance_pdf(document_instance=preparation, actor=actor)
    return preparation


@transaction.atomic
def revise_reservation_draft_preparation_document_for_amendment(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
    amendment_sequence: int,
    amendment_document_id,
) -> DocumentInstance | None:
    """Replace an unexecuted Titan preparation sheet after a signed amendment."""
    current = (
        DocumentInstance.objects.select_for_update()
        .filter(
            reservation_draft=reservation_draft,
            template_key="shared.preparation_sheet.v1",
            status__in=(DocumentInstanceStatus.PREPARED, DocumentInstanceStatus.GENERATED),
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if current is None:
        return None
    current.status = DocumentInstanceStatus.VOIDED
    current.voided_at = timezone.now()
    current.voided_by = actor
    current.void_reason = f"Remplacée par l'avenant {amendment_sequence}."
    current.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
    record_audit_event_on_commit(
        actor=actor,
        action="document.preparation_voided_for_amendment",
        target_type="document_instance",
        target_id=str(current.id),
        metadata={
            "reservation_draft_id": str(reservation_draft.id),
            "amendment_document_id": str(amendment_document_id),
            "amendment_sequence": amendment_sequence,
        },
    )
    replacement = create_document_instance_from_reservation_draft(
        reservation_draft=reservation_draft,
        template_key="shared.preparation_sheet.v1",
        actor=actor,
        notes=f"Révision {amendment_sequence} après avenant.",
        amendment_sequence=amendment_sequence,
        amendment_source_document_id=amendment_document_id,
    )
    replacement.document_reference = (
        f"{reservation_draft.public_reference}-FP-R{amendment_sequence:02d}"
    )
    replacement.save(update_fields=["document_reference", "updated_at"])
    replacement = generate_reservation_draft_document_instance_html(
        reservation_draft=reservation_draft,
        document_instance_id=replacement.id,
        actor=actor,
    )
    return generate_document_instance_pdf(document_instance=replacement, actor=actor)


@transaction.atomic
def revise_hahitantsoa_preparation_document_for_amendment(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
    amendment_sequence: int,
    amendment_document_id,
) -> DocumentInstance | None:
    """Replace an unexecuted Hahitantsoa checking sheet after a signed amendment."""
    current = (
        DocumentInstance.objects.select_for_update()
        .filter(
            hahitantsoa_event_draft=event_draft,
            template_key="hahitantsoa.preparation_sheet.v1",
            status__in=(DocumentInstanceStatus.PREPARED, DocumentInstanceStatus.GENERATED),
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if current is None:
        return None
    current.status = DocumentInstanceStatus.VOIDED
    current.voided_at = timezone.now()
    current.voided_by = actor
    current.void_reason = f"Remplacée par l'avenant {amendment_sequence}."
    current.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
    record_audit_event_on_commit(
        actor=actor,
        action="document.preparation_voided_for_amendment",
        target_type="document_instance",
        target_id=str(current.id),
        metadata={
            "hahitantsoa_event_draft_id": str(event_draft.id),
            "amendment_document_id": str(amendment_document_id),
            "amendment_sequence": amendment_sequence,
        },
    )
    if not event_draft.lines.filter(is_deleted=False).exists():
        return None
    replacement = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=event_draft,
        template_key="hahitantsoa.preparation_sheet.v1",
        actor=actor,
        notes=f"Révision {amendment_sequence} après avenant.",
        amendment_sequence=amendment_sequence,
        amendment_source_document_id=amendment_document_id,
    )
    replacement.document_reference = f"{event_draft.public_reference}-FP-R{amendment_sequence:02d}"
    replacement.save(update_fields=["document_reference", "updated_at"])
    replacement = generate_hahitantsoa_event_draft_document_instance_html(
        event_draft=event_draft,
        document_instance_id=replacement.id,
        actor=actor,
    )
    return generate_document_instance_pdf(document_instance=replacement, actor=actor)


@transaction.atomic
def generate_document_instance_pdf(
    *,
    document_instance: DocumentInstance,
    actor: object | None = None,
    contract_render_capture: dict | None = None,
) -> DocumentInstance:
    """Generate a PDF artifact from an already-generated HTML document instance.

    Requires the document instance to be in ``GENERATED`` status and to have
    a stored HTML artifact. The resulting PDF is written to default storage
    and the instance is updated with PDF metadata.
    """
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    from apps.documents.contract_workflow import (
        lock_contract_generation_owner,
        read_existing_bound_pdf,
    )

    owner = lock_contract_generation_owner(document_instance)
    effective = lock_operational_document_revision(document_instance)
    locked_instance = _get_locked_document_instance(document_instance_id=document_instance.id)
    if effective is not None and locked_instance.effective_contract_application_id != effective.pk:
        if (
            locked_instance.pdf_storage_path
            and locked_instance.pdf_content_checksum
            and default_storage.exists(locked_instance.pdf_storage_path)
        ):
            with default_storage.open(locked_instance.pdf_storage_path, "rb") as artifact:
                if calculate_pdf_checksum(artifact.read()) == locked_instance.pdf_content_checksum:
                    return locked_instance
        raise DocumentPDFGenerationError(
            "Le document appartient à une ancienne version contractuelle.",
            code="stale_operational_document_revision",
        )

    if contract_render_capture is None and owner is not None:
        try:
            existing = read_existing_bound_pdf(instance=locked_instance, draft=owner, actor=actor)
        except (ValueError, OSError, PermissionError) as error:
            raise DocumentPDFGenerationError(
                "Le PDF contractuel versionné ne peut pas être remplacé.",
                code="bound_contract_pdf_immutable",
            ) from error
        if existing is not None:
            return existing
    already_had_pdf = bool(locked_instance.pdf_generated_at or locked_instance.pdf_storage_path)
    if contract_render_capture is not None:
        from apps.documents.contract_revision_render import (
            read_contract_artifact,
            verify_contract_artifact_bytes,
            verify_contract_html_bytes,
            verify_contract_pdf_bytes,
        )

        if already_had_pdf or locked_instance.pdf_content_checksum or locked_instance.issued_at:
            raise ValueError("Cannot bind a regenerated or historically issued contract PDF.")
        if locked_instance.document_type == "contract" and (
            locked_instance.valid_until is None or locked_instance.valid_until <= timezone.now()
        ):
            raise ValueError("Prepared contract validity is missing or expired.")

    if (
        locked_instance.template_key in {"titan.invoice.v1", "hahitantsoa.invoice.v1"}
        and locked_instance.invoice_amount_snapshot is not None
        and locked_instance.pdf_generated_at is not None
        and locked_instance.pdf_storage_path
        and locked_instance.pdf_content_checksum
    ):
        if not default_storage.exists(locked_instance.pdf_storage_path):
            raise DocumentPDFGenerationError(
                "The issued invoice PDF is missing; restore the original artifact.",
                code="issued_invoice_artifact_missing",
            )
        return locked_instance

    if (
        locked_instance.document_type == "proforma"
        and locked_instance.issued_at is not None
        and locked_instance.valid_until is not None
        and locked_instance.pdf_storage_path
        and locked_instance.pdf_generated_at is not None
        and locked_instance.pdf_content_checksum
    ):
        return locked_instance

    if locked_instance.status != DocumentInstanceStatus.GENERATED:
        raise DocumentPDFGenerationError(
            f"Cannot generate PDF from document status: {locked_instance.status}",
            code="invalid_document_status_for_pdf_generation",
        )

    if not locked_instance.storage_path:
        raise DocumentPDFGenerationError(
            "Document instance has no stored HTML artifact.",
            code="document_html_artifact_missing",
        )

    _require_document_action(
        locked_instance.reservation_draft or locked_instance.hahitantsoa_event_draft,
        locked_instance.template_key,
        DocumentPDFGenerationError,
    )

    # Read existing HTML content from storage
    if not default_storage.exists(locked_instance.storage_path):
        raise DocumentPDFGenerationError(
            "Stored HTML artifact does not exist.",
            code="document_html_artifact_not_found",
        )

    if contract_render_capture is not None:
        html_bytes = read_contract_artifact(
            storage=default_storage, path=locked_instance.storage_path
        )
        verify_contract_html_bytes(
            document=locked_instance,
            render_capture=contract_render_capture,
            html_bytes=html_bytes,
        )
        html_content = html_bytes.decode("utf-8")
    else:
        html_content = default_storage.open(locked_instance.storage_path).read().decode("utf-8")
    if not html_content or not html_content.strip():
        raise DocumentPDFGenerationError(
            "Stored HTML content is empty.",
            code="document_html_content_empty",
        )

    # Generate PDF via configured generator
    generator = get_pdf_generator()
    if contract_render_capture is not None and isinstance(generator, MockPDFGenerator):
        raise ValueError("Render-bound contract generation requires a real PDF generator.")
    pdf_bytes = generator.generate_pdf(html_content)
    if not pdf_bytes:
        raise DocumentPDFGenerationError(
            "PDF generator returned empty content.",
            code="pdf_generator_empty_output",
        )

    if contract_render_capture is not None:
        verify_contract_pdf_bytes(pdf_bytes)
    checksum = calculate_pdf_checksum(pdf_bytes)
    pdf_path = build_pdf_artifact_storage_path(locked_instance, checksum)

    # Validate path safety before saving
    if ".." in pdf_path or pdf_path.startswith("/"):
        raise DocumentPDFGenerationError(
            f"Unsafe PDF storage path resolved: {pdf_path}",
            code="unsafe_pdf_storage_path",
        )

    if not default_storage.exists(pdf_path):
        default_storage.save(pdf_path, ContentFile(pdf_bytes))
    if contract_render_capture is not None:
        stored_pdf = read_contract_artifact(storage=default_storage, path=pdf_path)
        if stored_pdf != pdf_bytes:
            raise ValueError("Stored PDF differs from the newly generated artifact.")

    issued_at = timezone.now()
    locked_instance.pdf_storage_path = pdf_path
    locked_instance.pdf_generated_at = issued_at
    locked_instance.pdf_content_checksum = checksum
    update_fields = ["pdf_storage_path", "pdf_generated_at", "pdf_content_checksum", "updated_at"]
    if locked_instance.document_type == "proforma":
        validity_days = locked_instance.proforma_validity_days or DEFAULT_PROFORMA_VALIDITY_DAYS
        locked_instance.proforma_validity_days = validity_days
        locked_instance.issued_at = issued_at
        locked_instance.valid_until = issued_at + timedelta(days=validity_days)
        locked_instance.status = DocumentInstanceStatus.ISSUED
        update_fields.extend(["proforma_validity_days", "issued_at", "valid_until", "status"])
    elif locked_instance.document_type == "contract":
        if contract_render_capture is not None:
            # Preserve the exact validity already used in the rendered contract.
            if locked_instance.valid_until <= issued_at:
                raise ValueError("Prepared contract expired during PDF generation.")
        else:
            if locked_instance.hahitantsoa_event_draft_id is not None:
                from apps.hahitantsoa.commercial_terms import get_hahitantsoa_commercial_terms

                validity_days = get_hahitantsoa_commercial_terms().contract_validity_days
            else:
                validity_days = get_titan_contract_validity_days()
            locked_instance.valid_until = issued_at + timedelta(days=validity_days)
        locked_instance.issued_at = issued_at
        locked_instance.status = DocumentInstanceStatus.ISSUED
        update_fields.extend(["issued_at", "valid_until", "status"])
    locked_instance.save(update_fields=update_fields)
    if contract_render_capture is not None:
        verify_contract_artifact_bytes(
            document=locked_instance,
            render_capture=contract_render_capture,
            html_bytes=html_bytes,
            pdf_bytes=stored_pdf,
        )

    if not already_had_pdf and locked_instance.template_key in {
        "titan.invoice.v1",
        "hahitantsoa.invoice.v1",
    }:
        from apps.billing.final_invoice import post_final_invoice

        post_final_invoice(document=locked_instance, actor=actor)

    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_pdf_generated",
        target_type="document_instance",
        target_id=str(locked_instance.id),
        metadata={
            "template_key": locked_instance.template_key,
            "pdf_storage_path": pdf_path,
            "pdf_content_checksum": checksum,
        },
    )
    return locked_instance


ALLOWED_OVERRIDE_TEMPLATE_KEYS = frozenset(
    {
        "hahitantsoa.preparation_sheet.v1",
        "shared.preparation_sheet.v1",
    }
)


@transaction.atomic
def override_document_instance_content(
    *,
    document_instance_id,
    html_content: str,
    actor: object | None = None,
) -> DocumentInstance:
    """Persist directly edited HTML content for a preparation sheet instance.

    Validates:
    - the document instance exists and is not voided
    - the template_key is in ALLOWED_OVERRIDE_TEMPLATE_KEYS
    - the HTML content is non-empty string

    Stores the HTML artifact, updates checksum/size/status, regenerates the synchronized PDF,
    and records an audit event on commit.
    """
    from apps.documents.runtime import (
        DocumentRuntimeGenerationError,
        calculate_document_html_checksum,
        store_document_html_artifact,
    )

    instance = DocumentInstance.objects.get(pk=document_instance_id)
    effective = lock_operational_document_revision(instance)
    locked_instance = _get_locked_document_instance(document_instance_id=document_instance_id)
    if effective is not None and locked_instance.effective_contract_application_id != effective.pk:
        raise DocumentRuntimeGenerationError(
            "Le document appartient à une ancienne version contractuelle.",
            code="stale_operational_document_revision",
        )

    if locked_instance.status == DocumentInstanceStatus.VOIDED:
        raise DocumentRuntimeGenerationError(
            "Cannot override content of a voided document.",
            code="document_instance_voided",
        )

    if locked_instance.template_key not in ALLOWED_OVERRIDE_TEMPLATE_KEYS:
        msg = (
            "Direct content override is not permitted for template "
            f"'{locked_instance.template_key}'."
        )
        raise DocumentRuntimeGenerationError(
            msg,
            code="document_content_override_not_allowed",
        )

    if not isinstance(html_content, str) or not html_content.strip():
        raise DocumentRuntimeGenerationError(
            "Overridden HTML content cannot be empty.",
            code="empty_html_content",
        )

    checksum = calculate_document_html_checksum(html_content)
    size_bytes = len(html_content.encode("utf-8"))
    storage_path = store_document_html_artifact(locked_instance, html_content, checksum)

    if locked_instance.status == DocumentInstanceStatus.PREPARED:
        locked_instance.status = DocumentInstanceStatus.GENERATED

    locked_instance.content_checksum = checksum
    locked_instance.generated_content_size_bytes = size_bytes
    locked_instance.storage_path = storage_path
    locked_instance.save(
        update_fields=[
            "status",
            "content_checksum",
            "generated_content_size_bytes",
            "storage_path",
            "updated_at",
        ]
    )

    # Regenerate synchronized PDF from updated HTML
    generate_document_instance_pdf(document_instance=locked_instance, actor=actor)

    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_content_overridden",
        target_type="document_instance",
        target_id=str(locked_instance.id),
        metadata={
            "template_key": locked_instance.template_key,
            "content_checksum": checksum,
            "storage_path": storage_path,
        },
    )
    return locked_instance


@transaction.atomic
def create_document_template_record(*, actor, validated_data, version=False):
    from apps.documents.models import DocumentTemplate, DocumentTemplateVersion
    from apps.identity.authorization import require_reservation_sensitive_actor

    require_reservation_sensitive_actor(actor=actor)
    model = DocumentTemplateVersion if version else DocumentTemplate
    if version:
        DocumentTemplate.objects.select_for_update().get(pk=validated_data["template"].pk)
    record = model.objects.create(**validated_data)
    if version and record.status == "active":
        activate_document_template_version(actor=actor, version_id=record.pk)
    record_audit_event_on_commit(
        actor=actor,
        action="documents.template_version_created" if version else "documents.template_created",
        target_type="document_template_version" if version else "document_template",
        target_id=str(record.pk),
        metadata={},
    )
    return record


@transaction.atomic
def activate_document_template_version(*, actor, version_id):
    from apps.documents.models import DocumentTemplate, DocumentTemplateVersion
    from apps.identity.authorization import require_reservation_sensitive_actor

    require_reservation_sensitive_actor(actor=actor)
    # Serialize activations by parent; locking only the chosen versions permits
    # concurrent requests to leave two active versions.
    template_id = DocumentTemplateVersion.objects.values_list("template_id", flat=True).get(
        pk=version_id
    )
    DocumentTemplate.objects.select_for_update().get(pk=template_id)
    version = DocumentTemplateVersion.objects.select_for_update().get(pk=version_id)
    DocumentTemplateVersion.objects.filter(template_id=template_id).exclude(pk=version_id).update(
        status="archived"
    )
    version.status = "active"
    version.save(update_fields=["status", "updated_at"])
    record_audit_event_on_commit(
        actor=actor,
        action="documents.template_version_activated",
        target_type="document_template_version",
        target_id=str(version.pk),
        metadata={"template_id": str(template_id)},
    )
    return version


FINANCIAL_DOCUMENT_TYPES: frozenset[str] = frozenset(
    {
        "invoice",
        "proforma",
        "payment_receipt",
        "payment_refund_receipt",
        "breakage_repair_invoice",
        "supplier_purchase_order",
    }
)

LOGISTICS_DOCUMENT_TYPES: frozenset[str] = frozenset(
    {
        "delivery_note",
        "preparation_sheet",
        "return_note",
        "internal_release_note",
        "liability_release",
        "house_rules",
    }
)

COMMERCIAL_RESTRICTED_DOCUMENT_TYPES: frozenset[str] = frozenset(
    {
        "contract",
        "contract_amendment",
        "material_contract",
        "material_amendment",
    }
)


def is_document_instance_accessible_by_actor(*, actor: object | None, document_instance) -> bool:
    from apps.identity.authorization import capabilities_for_persisted_actor

    capabilities = capabilities_for_persisted_actor(actor=actor)

    # 1. Commercial / sensitive operators have full access to all document types
    if capabilities.get("canSensitiveWrite"):
        return True

    doc_type = getattr(document_instance, "document_type", None)

    # 2. Financial operators have access only to approved financial document types
    # (Contracts, amendments, and operational logistics documents are strictly excluded)
    if capabilities.get("canManageFinance") and doc_type in FINANCIAL_DOCUMENT_TYPES:
        return True

    # 3. Logistics operators have access only to approved operational logistics documents
    # (Contracts, financial invoices, receipts, and proformas are strictly excluded)
    if capabilities.get("canOperateLogistics") and doc_type in LOGISTICS_DOCUMENT_TYPES:
        return True

    return False


def require_private_document_actor(*, actor, document_instance):
    from django.core.exceptions import PermissionDenied

    if not is_document_instance_accessible_by_actor(
        actor=actor, document_instance=document_instance
    ):
        raise PermissionDenied("Vous ne disposez pas des droits requis pour ce document privé.")

"""TS-019/020: issue a signature for an exact existing ERP document.

No legacy signature flag, inventory, payment or document write is performed.
The trusted freeze service must resolve persisted immutable revision metadata
and return its exact private PDF. No public endpoint accepts these callbacks.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
from types import MappingProxyType
from typing import TYPE_CHECKING, NoReturn
from uuid import UUID

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import has_basic_pdf_envelope, resolve_pdf_limit

if TYPE_CHECKING:
    from apps.signatures.models import SignatureRequest
    from apps.signatures.request_issuance import ParticipantIdentity

_ERROR = "signature_operational_target_invalid"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[A-Za-z0-9_.-]{1,128}")


@dataclass(frozen=True, slots=True)
class DocumentRoute:
    activity: str
    document_type: str
    # Event association is required for actual handover evidence.
    operation: str | None = None
    current_contract: bool = False
    logistics: bool = False


# Exact registry keys; never infer a policy from a label or a file name.
ROUTES = MappingProxyType(
    {
        "titan.delivery_note.v1": DocumentRoute("titan", "delivery_note", "outbound", True, True),
        "hahitantsoa.delivery_note.v1": DocumentRoute(
            "hahitantsoa", "delivery_note", "outbound", True, True
        ),
        "shared.return_note.v1": DocumentRoute("shared", "return_note", "return", True, True),
        "shared.preparation_sheet.v1": DocumentRoute(
            "shared", "preparation_sheet", current_contract=True, logistics=True
        ),
        "hahitantsoa.preparation_sheet.v1": DocumentRoute(
            "hahitantsoa", "preparation_sheet", current_contract=True, logistics=True
        ),
        "titan.proforma.v1": DocumentRoute("titan", "proforma"),
        "hahitantsoa.proforma.v1": DocumentRoute("hahitantsoa", "proforma"),
        "titan.invoice.v1": DocumentRoute("titan", "invoice", current_contract=True),
        "hahitantsoa.invoice.v1": DocumentRoute("hahitantsoa", "invoice", current_contract=True),
        "titan.payment_receipt.v1": DocumentRoute("titan", "payment_receipt"),
        "hahitantsoa.payment_receipt.v1": DocumentRoute("hahitantsoa", "payment_receipt"),
        "shared.payment_refund_receipt.v1": DocumentRoute("shared", "payment_refund_receipt"),
        "titan.breakage_repair_invoice.v1": DocumentRoute("titan", "breakage_repair_invoice"),
        "hahitantsoa.breakage_repair_invoice.v1": DocumentRoute(
            "hahitantsoa", "breakage_repair_invoice"
        ),
        "hahitantsoa.liability_release.v1": DocumentRoute("hahitantsoa", "liability_release"),
    }
)


@dataclass(frozen=True, slots=True)
class OperationalTarget:
    tenant_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    event_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class FrozenOperationalDocument:
    target: OperationalTarget
    template_key: str
    effective_application_id: UUID | None
    pdf_sha256: str
    pdf_bytes: bytes = field(repr=False)
    policy_key: str
    participants: tuple[ParticipantIdentity, ...] = field(repr=False)
    available_methods: frozenset[str]


def _fail() -> NoReturn:
    raise SignatureLifecycleError(_ERROR)


def _uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _owner(row, target: OperationalTarget) -> bool:
    expected = (
        (target.dossier_id, None) if target.activity == "titan" else (None, target.dossier_id)
    )
    return (row.reservation_draft_id, row.hahitantsoa_event_draft_id) == expected


def _deadline(document, now: datetime) -> None:
    if not _aware(now):
        _fail()
    valid_until = document.valid_until
    if valid_until is not None and (
        not _aware(valid_until) or valid_until.astimezone(UTC) <= now.astimezone(UTC)
    ):
        _fail()
    if document.template_key.endswith(".proforma.v1") and valid_until is None:
        _fail()


def validate_target(target: OperationalTarget) -> None:
    if (
        not isinstance(target, OperationalTarget)
        or target.activity not in ("titan", "hahitantsoa")
        or not all(
            _uuid(v)
            for v in (target.tenant_id, target.dossier_id, target.document_id, target.revision_id)
        )
        or (target.event_id is not None and not _uuid(target.event_id))
    ):
        _fail()


def validate_locked_document(
    *, target: OperationalTarget, draft, document, event, effective_id, now: datetime
) -> DocumentRoute:
    """Pure checks of locked ORM facts. An exception never becomes a signature."""
    validate_target(target)
    route = ROUTES.get(document.template_key)
    if (
        route is None
        or route.activity not in (target.activity, "shared")
        or document.business_scope != route.activity
        or document.document_type != route.document_type
        or document.template_version != "v1"
        or document.template_validated_by_client is not True
        or document.pk != target.document_id
        or draft.pk != target.dossier_id
        or not _owner(document, target)
        or document.customer_id != draft.customer_id
        or not _uuid(draft.customer_id)
        or draft.is_deleted is not False
        or draft.status not in ("draft", "confirmed")
        or document.status not in ("generated", "issued")
        or document.voided_at is not None
        or not _aware(document.pdf_generated_at)
        or not document.pdf_storage_path
        or not isinstance(document.pdf_content_checksum, str)
        or not _DIGEST.fullmatch(document.pdf_content_checksum)
    ):
        _fail()
    _deadline(document, now)
    if document.pdf_generated_at > now:
        _fail()
    if effective_id is not None and not _uuid(effective_id):
        _fail()
    # No grandfathering of operational provenance and no silent adoption of
    # a new contract version. Historical receipts remain exact frozen records.
    if route.current_contract and (
        draft.status != "confirmed"
        or not _uuid(effective_id)
        or document.effective_contract_application_id != effective_id
        or not all(
            _aware(v) and v <= now
            for v in (
                draft.contract_signed_at,
                draft.required_deposit_received_at,
                draft.confirmed_at,
            )
        )
    ):
        _fail()
    if route.operation is None:
        if target.event_id is not None or event is not None:
            _fail()
    elif (
        event is None
        or target.event_id is None
        or event.pk != target.event_id
        or not _owner(event, target)
        or event.document_instance_id != document.pk
        or event.event_type != "handover"
        or event.operation != route.operation
        or event.status != "completed"
        or not _aware(event.executed_at)
        or event.executed_at > now
        or event.signature_required is not True
        or event.signature_received is not False
        or event.signature_status != "pending"
        or bool(event.signature_exception_reason)
        or bool(event.signed_document_file)
        or bool(event.signed_document_hash)
        or bool(event.signed_by_client_name)
        or event.signed_at is not None
        or event.signed_by_id is not None
        or (
            event.contract_revision_application_id is not None
            and event.contract_revision_application_id != effective_id
        )
    ):
        _fail()
    return route


def validate_frozen_document(
    *, target: OperationalTarget, document, effective_id, frozen, tenant_max_pdf_bytes=None
) -> FrozenOperationalDocument:
    validate_target(target)
    if (
        not isinstance(frozen, FrozenOperationalDocument)
        or frozen.target != target
        or document.pk != target.document_id
        or frozen.template_key != document.template_key
        or frozen.effective_application_id != effective_id
        or document.effective_contract_application_id != effective_id
        or (effective_id is not None and not _uuid(effective_id))
        or frozen.pdf_sha256 != document.pdf_content_checksum
        or type(frozen.pdf_bytes) is not bytes
        or not 0
        < len(frozen.pdf_bytes)
        <= resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
        or sha256(frozen.pdf_bytes).hexdigest() != frozen.pdf_sha256
        or not has_basic_pdf_envelope(frozen.pdf_bytes)
        or not isinstance(frozen.policy_key, str)
        or not _KEY.fullmatch(frozen.policy_key)
        or type(frozen.participants) is not tuple
        or not frozen.participants
        or type(frozen.available_methods) is not frozenset
        or not frozen.available_methods
        or not frozen.available_methods <= {"native", "connect", "paper_scan"}
    ):
        _fail()
    return frozen


def issue_operational_request(
    *,
    actor,
    target: OperationalTarget,
    policies: Mapping,
    approved_template_policies: Mapping[str, str],
    resolve_frozen_document: Callable,
    read_page_count: Callable[[bytes], int],
    resolve_revision_target: Callable | None = None,
    tenant_max_pdf_bytes: int | None = None,
    using: str = "default",
) -> SignatureRequest:
    """Concrete ORM-to-Core composition; all writes belong to the existing issuer.

    Server-owned resolver must bind a persisted revision to document, current
    contract, event, policy and participants, and read exact immutable bytes.
    It must not render, mutate ERP data or perform external writes. Page parser
    must inspect the exact bytes, not accept a client count. No fallback.
    """
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.db import connections, transaction
    from django.utils import timezone

    from apps.documents.authorization import document_action_blocker
    from apps.documents.models import ContractRevisionApplication, DocumentInstance
    from apps.documents.registry import get_document_template_definition
    from apps.hahitantsoa.models import HahitantsoaEventDraft
    from apps.identity.authorization import capabilities_for_persisted_actor
    from apps.logistics.models import LogisticsEvent
    from apps.reservations.models import ReservationDraft
    from apps.signatures.erp_issuance import (
        AuthorizedRevision,
        ERPDocumentRevision,
        issue_erp_request,
    )
    from apps.signatures.request_issuance import ParticipantIdentity

    validate_target(target)
    actor_id = getattr(actor, "pk", None)
    configured = getattr(settings, "TITANSIGN_SINGLE_TENANT_ID", None)
    try:
        configured = UUID(configured) if isinstance(configured, str) else configured
    except ValueError:
        _fail()
    if (
        using != "default"
        or connections[using].vendor != "postgresql"
        or type(actor_id) is not int
        or not 0 < actor_id < 2**63
        or not isinstance(actor, get_user_model())
        or actor._state.adding
        or actor._state.db != using
        or actor.is_active is not True
        or actor.is_authenticated is not True
        or configured != target.tenant_id
        or not isinstance(approved_template_policies, Mapping)
        or not isinstance(policies, Mapping)
        or capabilities_for_persisted_actor(actor=actor).get("canSensitiveWrite") is not True
        or not callable(resolve_frozen_document)
        or not callable(read_page_count)
        or (resolve_revision_target is not None and not callable(resolve_revision_target))
    ):
        _fail()
    model, owner_field = (
        (ReservationDraft, "reservation_draft_id")
        if target.activity == "titan"
        else (HahitantsoaEventDraft, "hahitantsoa_event_draft_id")
    )
    owner = {owner_field: target.dossier_id}

    def authorize(route: DocumentRoute) -> None:
        caps = capabilities_for_persisted_actor(actor=actor)
        # Conservative initial policy: sensitive-write capability for all
        # documents, and logistics capability additionally for logistics.
        if caps.get("canSensitiveWrite") is not True or (
            route.logistics and caps.get("canOperateLogistics") is not True
        ):
            _fail()

    with transaction.atomic(using=using):
        # Proposed order for this adapter; not a global deadlock proof.
        draft = model.objects.select_for_update().get(pk=target.dossier_id)
        event = (
            LogisticsEvent.objects.select_for_update().get(pk=target.event_id, **owner)
            if target.event_id is not None
            else None
        )
        document = DocumentInstance.objects.select_for_update().get(pk=target.document_id, **owner)
        effective = (
            ContractRevisionApplication.objects.filter(**owner).order_by("-revision_number").first()
        )
        effective_id = effective.pk if effective is not None else None
        route = validate_locked_document(
            target=target,
            draft=draft,
            document=document,
            event=event,
            effective_id=effective_id,
            now=timezone.now(),
        )
        authorize(route)
        definition = get_document_template_definition(document.template_key)
        if (
            definition is None
            or definition.validated_by_client is not True
            or definition.business_scope != route.activity
            or definition.document_type != route.document_type
            or definition.version != document.template_version
            or document_action_blocker(draft, document.template_key) is not None
        ):
            _fail()
        # Keep the provenance on the actual document, not the current dossier
        # revision for historical receipts and other non-operational records.
        bound_application_id = document.effective_contract_application_id
        if bound_application_id is not None and (
            not _uuid(bound_application_id)
            or (
                bound_application_id != effective_id
                and not ContractRevisionApplication.objects.filter(
                    pk=bound_application_id, **owner
                ).exists()
            )
        ):
            _fail()
        approved_key = approved_template_policies.get(document.template_key)
        if not isinstance(approved_key, str) or not _KEY.fullmatch(approved_key):
            _fail()
        # Resolve an existing durable revision identity only after all ownership,
        # authorization and current-document checks, under the same locks.
        if resolve_revision_target is not None:
            resolved_target = resolve_revision_target(target, document, bound_application_id, using)
            validate_target(resolved_target)
            if replace(resolved_target, revision_id=target.revision_id) != target:
                _fail()
            target = resolved_target
        core_target = ERPDocumentRevision(
            target.tenant_id, target.activity, target.document_id, target.revision_id
        )
        frozen = validate_frozen_document(
            target=target,
            document=document,
            effective_id=bound_application_id,
            frozen=resolve_frozen_document(target, document, bound_application_id, using),
            tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        )
        if frozen.policy_key != approved_key or not all(
            isinstance(p, ParticipantIdentity) for p in frozen.participants
        ):
            _fail()
        pages = read_page_count(frozen.pdf_bytes)
        if type(pages) is not int or not 0 < pages < 2**31:
            _fail()

        def resolve(resolved_actor, resolved_target, alias):
            if (
                type(resolved_actor) is not int
                or resolved_actor != actor_id
                or resolved_target != core_target
                or alias != using
            ):
                _fail()
            return AuthorizedRevision(
                core_target,
                frozen.policy_key,
                frozen.pdf_sha256,
                pages,
                frozen.participants,
                frozen.available_methods,
            )

        request = issue_erp_request(
            actor_id=actor_id,
            target=core_target,
            resolve_authorized_revision=resolve,
            policies=policies,
            using=using,
        )
        authorize(route)
        now = timezone.now()
        _deadline(document, now)
        if (
            request.tenant_id != target.tenant_id
            or request.revision_id != target.revision_id
            or request.document_sha256 != frozen.pdf_sha256
            or not _aware(request.expires_at)
            or request.expires_at <= now
            or (document.valid_until is not None and request.expires_at > document.valid_until)
        ):
            _fail()
        return request

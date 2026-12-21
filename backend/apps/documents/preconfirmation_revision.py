"""Complete preconfirmation contract revision lifecycle before a dossier is confirmed."""

import hashlib
import json
import re
from copy import copy
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from django.conf import settings
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.documents.contract_revision_application import require_bound_initial_application
from apps.documents.contract_revision_binding import INITIAL_KEYS
from apps.documents.contract_revision_proposals import _scope_model
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_pdf_bytes,
)
from apps.documents.models import (
    DocumentInstance,
    DocumentInstanceStatus,
    PreconfirmationContractRevision,
    PreconfirmationRevisionApplication,
    PreconfirmationRevisionClosure,
    PreconfirmationRevisionIssuance,
)
from apps.documents.preconfirmation_commercial import calculate_preconfirmation_terms
from apps.hahitantsoa.commercial_terms import (
    capped_hahitantsoa_deposit,
    hahitantsoa_event_amounts,
)
from apps.identity.authorization import require_reservation_sensitive_actor
from apps.inventory.models import InventoryItem
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.reservations.commercial import reservation_amounts, snapshot_inventory_rental_price
from apps.reservations.validation import assert_reservable_inventory_item_kind

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_OPEN_TITANSIGN_STATES = ("draft", "ready", "in_progress", "partially_signed")


def _effective_signed_contract_qs(*, draft, scope, lock=True):
    unapplied_issuance = PreconfirmationRevisionIssuance.objects.filter(
        issued_document_id=OuterRef("pk"),
        application__isnull=True,
    )
    qs = draft.document_instances
    if lock:
        qs = qs.select_for_update()
    return (
        qs.filter(
            template_key=INITIAL_KEYS[scope],
            status__in=(DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED),
        )
        .filter(~Exists(unapplied_issuance))
        .order_by("-created_at", "-pk")
    )


def _assert_unconfirmed_signed_dossier_eligible(*, draft):
    if (
        draft.is_deleted
        or draft.status != "draft"
        or not draft.contract_signed_at
        or not draft.contract_signed_by_id
        or draft.required_deposit_received_at
        or draft.payments.exists()
        or draft.billing_invoices.exists()
        or draft.logistics_events.exists()
        or draft.return_operations.exists()
    ):
        raise ValueError("La révision exige un dossier signé, non confirmé et sans opération.")


def _verify_reference_document_pdf(*, scope, draft, document):
    if not (
        document.pdf_generated_at
        and document.pdf_generated_at <= draft.contract_signed_at
        and document.pdf_storage_path
        and document.pdf_content_checksum
    ):
        raise ValueError("Le PDF de référence doit correspondre au contrat signé.")
    require_bound_initial_application(scope=scope, draft=draft, document=document)
    try:
        pdf = read_contract_artifact(storage=default_storage, path=document.pdf_storage_path)
    except OSError as error:
        raise ValueError("Le PDF du contrat signé est inaccessible.") from error
    if verify_contract_pdf_bytes(pdf)["sha256"] != document.pdf_content_checksum:
        raise ValueError("L’empreinte du PDF du contrat signé diverge.")
    return pdf


def _lock_and_check_requested_items(*, draft, quantities):
    items = list(
        InventoryItem.objects.select_for_update()
        .filter(pk__in=quantities, is_active=True, is_deleted=False)
        .order_by("pk")
    )
    if len(items) != len(quantities):
        raise ValueError("Chaque article demandé doit être actif.")
    for item in items:
        assert_reservable_inventory_item_kind(item.kind)
    summary = inventory_stock_summaries(items, start_at=draft.start_at, end_at=draft.end_at)
    for item in items:
        stock = summary[item.pk]
        if stock["availability_blocked"] or quantities[item.pk] > stock["available_stock"]:
            raise ValueError(
                f"Stock insuffisant pour {item.name}. Disponible : {stock['available_stock']}."
            )
    return items


def _cancel_open_titansign_requests_for_issuance(*, proposal):
    """Best-effort/transactional cancellation of open TitanSign requests for a closed issuance."""
    if not getattr(settings, "TITANSIGN_ENABLED", False):
        return ()
    issuance = PreconfirmationRevisionIssuance.objects.filter(proposal=proposal).first()
    if issuance is None:
        return ()
    from django.db import connections

    if connections["default"].vendor != "postgresql":
        return ()
    from apps.signatures.erp_runtime_gateway import (
        _runtime_schema,
        _runtime_tenant_id,
        _titansign_search_path,
    )
    from apps.signatures.models import SignatureRequest

    try:
        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
    except Exception:
        return ()
    cancelled = []
    with _titansign_search_path(schema=schema, using="default"):
        with connections["default"].cursor() as cursor:
            cursor.execute(
                f'SELECT revision_id FROM "{schema}"."titansign_operational_revision" '
                "WHERE tenant_id = %s AND document_id = %s",
                [tenant_id, issuance.issued_document_id],
            )
            revision_ids = [row[0] for row in cursor.fetchall()]
        if not revision_ids:
            return ()
        for req in (
            SignatureRequest.objects.select_for_update()
            .filter(
                tenant_id=tenant_id,
                revision_id__in=revision_ids,
                state__in=_OPEN_TITANSIGN_STATES,
            )
            .order_by("id")
        ):
            req.state = "cancelled"
            req.save(update_fields=["state"])
            cancelled.append(req.id)
    return tuple(cancelled)


def _compute_candidate_for_issuance(*, scope, draft, current_lines, items, quantities):
    candidate = copy(draft)
    previous = {}
    for line in current_lines:
        if line.inventory_item_id in previous and line.inventory_item_id in quantities:
            raise ValueError("Les lignes historiques du même article doivent être rapprochées.")
        previous[line.inventory_item_id] = line

    proposed_lines = []
    line_model = draft.lines.model
    owner_field = "reservation_draft" if scope == "titan" else "event_draft"
    for item in items:
        line = copy(previous[item.pk]) if item.pk in previous else line_model()
        setattr(line, owner_field, candidate)
        line.inventory_item = item
        line.quantity = quantities[item.pk]
        line.is_deleted = False
        line.deleted_at = None
        if item.pk not in previous:
            line.unit_rental_price = snapshot_inventory_rental_price(inventory_item=item)
        proposed_lines.append(line)

    if scope == "titan":
        candidate.subtotal_amount, candidate.total_amount, candidate.required_deposit_amount = (
            reservation_amounts(draft=candidate, lines=proposed_lines)
        )
    else:
        candidate.logistics_amount, candidate.total_amount = hahitantsoa_event_amounts(
            event_draft=candidate, lines=proposed_lines
        )
        if candidate.total_amount >= 0:
            candidate.required_deposit_amount = capped_hahitantsoa_deposit(
                required_deposit=Decimal(candidate.required_deposit_amount),
                total=candidate.total_amount,
            )
    if candidate.total_amount < 0 or candidate.required_deposit_amount < 0:
        raise ValueError("Les montants révisés ne peuvent pas être négatifs.")
    if candidate.required_deposit_amount > candidate.total_amount:
        raise ValueError("L’acompte dépasse le total proposé.")
    return candidate, tuple(proposed_lines)


def _canonical_snapshot_bytes(*, payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _build_issuance_snapshot_payload(
    *, scope, draft, previous_document, issued_document, proposal, candidate, proposed_lines
):
    payload = {
        "schema_version": 1,
        "scope": scope,
        "dossier_id": str(draft.pk),
        "proposal_id": str(proposal.pk),
        "previous_document_id": str(previous_document.pk),
        "previous_contract_sha256": previous_document.pdf_content_checksum,
        "issued_document_id": str(issued_document.pk),
        "template_key": issued_document.template_key,
        "document_reference": issued_document.document_reference,
        "valid_until": (
            issued_document.valid_until.isoformat() if issued_document.valid_until else None
        ),
        "total_amount": str(candidate.total_amount),
        "required_deposit_amount": str(candidate.required_deposit_amount),
        "lines": [
            {
                "item_id": str(line.inventory_item_id),
                "name": line.inventory_item.name,
                "quantity": line.quantity,
                "unit_price": str(line.unit_rental_price),
                "notes": line.notes or "",
            }
            for line in proposed_lines
        ],
    }
    if scope == "titan":
        payload["subtotal_amount"] = str(candidate.subtotal_amount)
    else:
        payload["logistics_amount"] = str(candidate.logistics_amount)
    return payload


@transaction.atomic
def propose_preconfirmation_revision(
    *,
    scope,
    dossier_id,
    previous_document_id,
    operation_id,
    reason,
    quantities,
    actor,
    replaces_id=None,
):
    """Snapshot an unpaid signed draft and record requested quantities, under its lock."""
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(operation_id, UUID):
        raise ValueError("Une identité d’opération est requise.")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
        raise ValueError("Un motif de révision est requis.")
    reason = reason.strip()
    if not isinstance(quantities, dict) or not quantities:
        raise ValueError("La révision doit contenir des articles.")
    if any(not isinstance(item_id, UUID) for item_id in quantities) or any(
        type(quantity) is not int or not 1 <= quantity <= 2_147_483_647
        for quantity in quantities.values()
    ):
        raise ValueError("Articles ou quantités invalides.")
    requested = {str(item_id): quantity for item_id, quantity in quantities.items()}

    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    existing = (
        PreconfirmationContractRevision.objects.select_related("predecessor_document")
        .filter(pk=operation_id)
        .first()
    )
    if existing:
        replacement = PreconfirmationRevisionClosure.objects.filter(replacement=existing).first()
        if (
            existing.predecessor_document_id == previous_document_id
            and getattr(existing.predecessor_document, owner_field) == draft.pk
            and existing.predecessor_document.template_key == INITIAL_KEYS[scope]
            and existing.requested_by_id == actor.pk
            and existing.reason == reason
            and existing.requested_lines == requested
            and (replacement.proposal_id if replacement else None) == replaces_id
        ):
            return existing
        raise ValueError("Cette identité d’opération est déjà utilisée.")

    previous_document = _effective_signed_contract_qs(draft=draft, scope=scope).first()
    if previous_document is None or previous_document.pk != previous_document_id:
        raise ValueError("Le contrat de référence a changé.")

    active = PreconfirmationContractRevision.objects.filter(
        **{f"predecessor_document__{owner_field}": draft.pk},
        closure__isnull=True,
        application__isnull=True,
    ).first()
    if active and active.predecessor_document_id != previous_document.pk:
        raise ValueError("Abandonnez la proposition liée au contrat précédent.")
    if (active.pk if active else None) != replaces_id:
        raise ValueError("Une révision existe déjà ou la proposition à remplacer a changé.")

    _assert_unconfirmed_signed_dossier_eligible(draft=draft)
    _verify_reference_document_pdf(scope=scope, draft=draft, document=previous_document)

    current_lines = list(draft.lines.select_for_update().filter(is_deleted=False).order_by("pk"))
    items = _lock_and_check_requested_items(draft=draft, quantities=quantities)

    proposed_terms, preview_html = calculate_preconfirmation_terms(
        scope=scope,
        draft=draft,
        current_lines=current_lines,
        items=items,
        quantities=quantities,
        template_key=previous_document.template_key,
    )

    proposal = PreconfirmationContractRevision.objects.create(
        id=operation_id,
        predecessor_document=previous_document,
        requested_by=actor,
        reason=reason,
        requested_lines=requested,
        proposed_terms=proposed_terms,
        preview_html=preview_html,
        previous_terms={
            "signed_at": draft.contract_signed_at.isoformat(),
            "signed_by": str(draft.contract_signed_by_id),
            "pdf_sha256": previous_document.pdf_content_checksum,
            "total_amount": str(draft.total_amount),
            "required_deposit_amount": str(draft.required_deposit_amount),
            "lines": [
                {
                    "inventory_item_id": str(line.inventory_item_id),
                    "quantity": line.quantity,
                    "unit_rental_price": str(line.unit_rental_price),
                    "notes": line.notes,
                }
                for line in current_lines
            ],
        },
    )

    if active:
        _cancel_open_titansign_requests_for_issuance(proposal=active)
        PreconfirmationRevisionClosure.objects.create(
            proposal=active, replacement=proposal, actor=actor, reason=reason
        )
    return proposal


@transaction.atomic
def issue_preconfirmation_revision(*, scope, dossier_id, proposal_id, actor):
    """Emit the definitive revised contract PDF without mutating the signed dossier."""
    from apps.documents.runtime import generate_document_instance_html
    from apps.documents.services import (
        create_document_instance_from_hahitantsoa_event_draft,
        create_document_instance_from_reservation_draft,
        generate_document_instance_pdf,
    )

    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    proposal = PreconfirmationContractRevision.objects.select_related("predecessor_document").get(
        pk=proposal_id, **{f"predecessor_document__{owner_field}": draft.pk}
    )

    existing_issuance = (
        PreconfirmationRevisionIssuance.objects.select_related("issued_document")
        .filter(proposal=proposal)
        .first()
    )
    if existing_issuance is not None:
        if PreconfirmationRevisionClosure.objects.filter(proposal=proposal).exists():
            raise ValueError("Cette proposition est close.")
        pdf = read_contract_artifact(
            storage=default_storage, path=existing_issuance.issued_document.pdf_storage_path
        )
        if verify_contract_pdf_bytes(pdf)["sha256"] != existing_issuance.pdf_sha256:
            raise ValueError("L’empreinte du contrat révisé émis diverge.")
        return existing_issuance

    if PreconfirmationRevisionClosure.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition est close.")
    if PreconfirmationRevisionApplication.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition a déjà été appliquée.")

    _assert_unconfirmed_signed_dossier_eligible(draft=draft)
    previous_document = _effective_signed_contract_qs(draft=draft, scope=scope).first()
    if previous_document is None or previous_document.pk != proposal.predecessor_document_id:
        raise ValueError("Le contrat de référence a changé.")
    _verify_reference_document_pdf(scope=scope, draft=draft, document=previous_document)

    quantities = {UUID(item_id): qty for item_id, qty in proposal.requested_lines.items()}
    current_lines = list(draft.lines.select_for_update().filter(is_deleted=False).order_by("pk"))
    items = _lock_and_check_requested_items(draft=draft, quantities=quantities)
    candidate, proposed_lines = _compute_candidate_for_issuance(
        scope=scope,
        draft=draft,
        current_lines=current_lines,
        items=items,
        quantities=quantities,
    )

    if proposal.proposed_terms and (
        str(candidate.total_amount) != proposal.proposed_terms.get("total_amount")
        or str(candidate.required_deposit_amount)
        != proposal.proposed_terms.get("required_deposit_amount")
    ):
        raise ValueError(
            "Les conditions tarifaires ont évolué depuis la proposition. Remplacez-la."
        )

    now = timezone.now()
    if previous_document.proforma_validity_days:
        validity_days = max(1, min(int(previous_document.proforma_validity_days), 90))
    elif scope == "hahitantsoa":
        from apps.hahitantsoa.commercial_terms import get_hahitantsoa_commercial_terms

        validity_days = max(1, int(get_hahitantsoa_commercial_terms().contract_validity_days or 7))
    else:
        validity_days = 7
    prev_ref = previous_document.document_reference or previous_document.pk
    note_text = (
        f"Révision préconfirmation remplaçant le contrat {prev_ref}. Motif : {proposal.reason}"
    )
    if scope == "titan":
        issued_doc = create_document_instance_from_reservation_draft(
            reservation_draft=draft,
            template_key=INITIAL_KEYS[scope],
            actor=actor,
            notes=note_text,
            amendment_source_document_id=previous_document.pk,
        )
    else:
        issued_doc = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=draft,
            template_key=INITIAL_KEYS[scope],
            actor=actor,
            notes=note_text,
            amendment_source_document_id=previous_document.pk,
        )

    base_ref = (previous_document.document_reference or f"CT-{draft.public_reference}")[:44]
    issued_doc.document_reference = f"{base_ref}-R{issued_doc.pk.hex[:8]}"
    issued_doc.valid_until = now + timedelta(days=validity_days)
    issued_doc.save(update_fields=["document_reference", "valid_until", "updated_at"])

    render_result = generate_document_instance_html(
        document_instance=issued_doc,
        actor=actor,
        capture_contract_revision=True,
        contract_candidate=SimpleNamespace(draft=candidate, lines=proposed_lines),
        preconfirmation_revision_candidate=True,
    )
    issued_doc = generate_document_instance_pdf(
        document_instance=render_result.document_instance,
        actor=actor,
        contract_render_capture=render_result.contract_render_capture,
    )
    pdf_bytes = read_contract_artifact(storage=default_storage, path=issued_doc.pdf_storage_path)
    pdf_info = verify_contract_pdf_bytes(pdf_bytes)
    if pdf_info["sha256"] != issued_doc.pdf_content_checksum:
        raise ValueError("L’empreinte du PDF contractuel émis est incohérente.")

    snapshot_payload = _build_issuance_snapshot_payload(
        scope=scope,
        draft=draft,
        previous_document=previous_document,
        issued_document=issued_doc,
        proposal=proposal,
        candidate=candidate,
        proposed_lines=proposed_lines,
    )
    canonical_snapshot = _canonical_snapshot_bytes(payload=snapshot_payload)
    snapshot_sha256 = hashlib.sha256(canonical_snapshot).hexdigest()

    issuance = PreconfirmationRevisionIssuance.objects.create(
        proposal=proposal,
        issued_document=issued_doc,
        canonical_snapshot=canonical_snapshot,
        snapshot_sha256=snapshot_sha256,
        pdf_sha256=pdf_info["sha256"],
        pdf_size_bytes=pdf_info["size_bytes"],
        issued_by=actor,
    )
    AuditEvent.objects.create(
        actor=actor,
        action="preconfirmation_revision.issued",
        target_type="preconfirmation_revision_issuance",
        target_id=str(issuance.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "proposal_id": str(proposal.pk),
            "previous_document_id": str(previous_document.pk),
            "issued_document_id": str(issued_doc.pk),
            "snapshot_sha256": snapshot_sha256,
            "pdf_sha256": pdf_info["sha256"],
        },
    )
    return issuance


@transaction.atomic
def create_preconfirmation_titansign_request(*, scope, dossier_id, proposal_id, actor):
    """Create (or return) the TitanSign request bound to the issued revised contract PDF."""
    require_reservation_sensitive_actor(actor=actor)
    if not getattr(settings, "TITANSIGN_ENABLED", False):
        raise RuntimeError("TitanSign est désactivé sur cette instance.")
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    proposal = PreconfirmationContractRevision.objects.select_related("predecessor_document").get(
        pk=proposal_id, **{f"predecessor_document__{owner_field}": draft.pk}
    )
    if PreconfirmationRevisionClosure.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition est close.")
    if PreconfirmationRevisionApplication.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition a déjà été appliquée.")
    issuance = (
        PreconfirmationRevisionIssuance.objects.select_related("issued_document")
        .filter(proposal=proposal)
        .first()
    )
    if issuance is None:
        raise ValueError(
            "Émettez d’abord le contrat définitif révisé avant de lancer la signature."
        )
    _assert_unconfirmed_signed_dossier_eligible(draft=draft)
    previous_document = _effective_signed_contract_qs(draft=draft, scope=scope).first()
    if previous_document is None or previous_document.pk != proposal.predecessor_document_id:
        raise ValueError("Le contrat de référence a changé.")
    issued_doc = DocumentInstance.objects.select_for_update().get(pk=issuance.issued_document_id)
    if issued_doc.valid_until is not None and issued_doc.valid_until <= timezone.now():
        raise ValueError("Le contrat révisé émis est expiré.")
    pdf_bytes = read_contract_artifact(storage=default_storage, path=issued_doc.pdf_storage_path)
    if verify_contract_pdf_bytes(pdf_bytes)["sha256"] != issuance.pdf_sha256:
        raise ValueError("L’empreinte du contrat révisé émis diverge.")

    quantities = {UUID(item_id): qty for item_id, qty in proposal.requested_lines.items()}
    _lock_and_check_requested_items(draft=draft, quantities=quantities)

    from apps.signatures.erp_runtime_gateway import (
        LazyERPCommercialSignatureGateway,
        _runtime_schema,
        _runtime_tenant_id,
        _titansign_search_path,
        ensure_operational_revision_for_document,
    )
    from apps.signatures.models import SignatureRequest

    schema = _runtime_schema()
    tenant_id = _runtime_tenant_id()
    with _titansign_search_path(schema=schema, using="default"):
        revision_id = ensure_operational_revision_for_document(
            schema=schema,
            tenant_id=tenant_id,
            activity=scope,
            draft=draft,
            document=issued_doc,
            using="default",
        )
        existing_req = (
            SignatureRequest.objects.filter(tenant_id=tenant_id, revision_id=revision_id)
            .order_by("-created_at")
            .first()
        )
        if existing_req is not None and existing_req.state in _OPEN_TITANSIGN_STATES:
            return {
                "request_id": str(existing_req.pk),
                "revision_id": str(existing_req.revision_id),
                "document_sha256": existing_req.document_sha256,
                "policy_sha256": existing_req.policy_sha256,
                "state": existing_req.state,
                "expires_at": existing_req.expires_at.isoformat(),
            }
        issued_dto = LazyERPCommercialSignatureGateway(using="default").issue_request(
            actor=actor,
            activity=scope,
            dossier_id=draft.pk,
            document_id=issued_doc.pk,
            revision_id=revision_id,
            event_id=None,
        )
    return {
        "request_id": str(issued_dto.request_id),
        "revision_id": str(issued_dto.revision_id),
        "document_sha256": issued_dto.document_sha256,
        "policy_sha256": issued_dto.policy_sha256,
        "state": issued_dto.state,
        "expires_at": issued_dto.expires_at_iso,
    }


@transaction.atomic
def apply_preconfirmation_revision(
    *,
    scope,
    dossier_id,
    proposal_id,
    operation_id,
    verified_claims,
    signed_pdf_bytes,
    actor,
    titansign_request_id=None,
    titansign_outbox_event_id=None,
):
    """Transactionally apply a server-verified signed revised contract before confirmation.

    NEVER callable with untrusted client-supplied claims. The caller must be a
    trusted server-side verifier (TitanSign outbox projection or approved scan
    verification) holding verified proof bytes and metadata.
    """
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(operation_id, UUID) or type(verified_claims) is not dict:
        raise ValueError("Une preuve vérifiée serveur et un identifiant d’opération sont requis.")
    provider = str(verified_claims.get("provider") or "").strip()
    proof_id = str(verified_claims.get("proof_id") or "").strip()
    signed_sha = str(verified_claims.get("signed_pdf_sha256") or "").strip()
    if (
        not provider
        or len(provider) > 64
        or not proof_id
        or len(proof_id) > 255
        or not _SHA256_RE.fullmatch(signed_sha)
    ):
        raise ValueError("Preuve de signature invalide ou incomplète.")
    if type(signed_pdf_bytes) is not bytes or not signed_pdf_bytes:
        raise ValueError("Le PDF signé est requis.")
    pdf_info = verify_contract_pdf_bytes(signed_pdf_bytes)
    if pdf_info["sha256"] != signed_sha:
        raise ValueError("L’empreinte du PDF signé ne correspond pas à la preuve vérifiée.")

    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    proposal = PreconfirmationContractRevision.objects.select_related("predecessor_document").get(
        pk=proposal_id, **{f"predecessor_document__{owner_field}": draft.pk}
    )

    existing_app = PreconfirmationRevisionApplication.objects.filter(proposal=proposal).first()
    if existing_app is not None:
        if (
            existing_app.operation_id == operation_id
            and existing_app.provider == provider
            and existing_app.proof_id == proof_id
            and existing_app.signed_pdf_sha256 == signed_sha
        ):
            return existing_app
        raise ValueError("Cette révision a déjà été appliquée avec une preuve différente.")

    if PreconfirmationRevisionApplication.objects.filter(operation_id=operation_id).exists():
        raise ValueError("Cette identité d’opération est déjà utilisée.")
    if PreconfirmationRevisionApplication.objects.filter(
        provider=provider, proof_id=proof_id
    ).exists():
        raise ValueError("Cette preuve de signature a déjà été consommée.")

    if PreconfirmationRevisionClosure.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition est close et ne peut plus être appliquée.")

    issuance = (
        PreconfirmationRevisionIssuance.objects.select_related("issued_document")
        .filter(proposal=proposal)
        .first()
    )
    if issuance is None:
        raise ValueError("Aucun contrat définitif n’a été émis pour cette proposition.")

    if verified_claims.get("document_id") != str(issuance.issued_document_id):
        raise ValueError("La signature porte sur un autre document contractuel.")
    if verified_claims.get("unsigned_pdf_sha256") != issuance.pdf_sha256:
        raise ValueError("La signature ne correspond pas au PDF contractuel émis.")
    if signed_sha == issuance.pdf_sha256:
        raise ValueError("Le document non signé ne constitue pas une preuve de signature.")

    _assert_unconfirmed_signed_dossier_eligible(draft=draft)
    previous_document = _effective_signed_contract_qs(draft=draft, scope=scope).first()
    if previous_document is None or previous_document.pk != proposal.predecessor_document_id:
        raise ValueError("Le contrat de référence a changé.")
    _verify_reference_document_pdf(scope=scope, draft=draft, document=previous_document)

    issued_doc = DocumentInstance.objects.select_for_update().get(pk=issuance.issued_document_id)
    if issued_doc.valid_until is not None and issued_doc.valid_until <= timezone.now():
        raise ValueError("Le contrat révisé émis est expiré.")
    unsigned_bytes = read_contract_artifact(
        storage=default_storage, path=issued_doc.pdf_storage_path
    )
    if verify_contract_pdf_bytes(unsigned_bytes)["sha256"] != issuance.pdf_sha256:
        raise ValueError("L’empreinte du contrat révisé émis diverge.")

    raw_snapshot = bytes(issuance.canonical_snapshot)
    if hashlib.sha256(raw_snapshot).hexdigest() != issuance.snapshot_sha256:
        raise ValueError("L’instantané commercial immuable a été altéré.")
    snapshot = json.loads(raw_snapshot.decode("utf-8"))
    if (
        snapshot.get("scope") != scope
        or snapshot.get("dossier_id") != str(draft.pk)
        or snapshot.get("proposal_id") != str(proposal.pk)
        or snapshot.get("previous_document_id") != str(previous_document.pk)
        or snapshot.get("previous_contract_sha256") != previous_document.pdf_content_checksum
        or snapshot.get("issued_document_id") != str(issued_doc.pk)
    ):
        raise ValueError("L’instantané commercial ne correspond pas à la révision.")

    quantities = {UUID(row["item_id"]): int(row["quantity"]) for row in snapshot["lines"]}
    items = _lock_and_check_requested_items(draft=draft, quantities=quantities)
    items_by_id = {item.pk: item for item in items}

    now = timezone.now()
    line_owner_field = "reservation_draft" if scope == "titan" else "event_draft"
    requested_ids = list(quantities)
    draft.lines.filter(is_deleted=False).exclude(inventory_item_id__in=requested_ids).update(
        is_deleted=True, deleted_at=now, updated_by=actor, updated_at=now
    )
    for row in snapshot["lines"]:
        item_id = UUID(row["item_id"])
        values = {
            "quantity": int(row["quantity"]),
            "unit_rental_price": Decimal(row["unit_price"]),
            "notes": row.get("notes", ""),
            "is_deleted": False,
            "deleted_at": None,
            "updated_by": actor,
        }
        existing_line = draft.lines.select_for_update().filter(inventory_item_id=item_id).first()
        if existing_line is None:
            draft.lines.model.objects.create(
                **{line_owner_field: draft},
                inventory_item=items_by_id[item_id],
                created_by=actor,
                **values,
            )
        else:
            for key, value in values.items():
                setattr(existing_line, key, value)
            existing_line.save(update_fields=[*values, "updated_at"])

    if scope == "titan":
        draft.subtotal_amount = Decimal(snapshot["subtotal_amount"])
        update_fields = [
            "subtotal_amount",
            "total_amount",
            "required_deposit_amount",
            "contract_signed_at",
            "contract_signed_by",
            "updated_by",
            "updated_at",
        ]
    else:
        draft.logistics_amount = Decimal(snapshot["logistics_amount"])
        update_fields = [
            "logistics_amount",
            "total_amount",
            "required_deposit_amount",
            "contract_signed_at",
            "contract_signed_by",
            "updated_by",
            "updated_at",
        ]
    draft.total_amount = Decimal(snapshot["total_amount"])
    draft.required_deposit_amount = Decimal(snapshot["required_deposit_amount"])
    draft.contract_signed_at = now
    draft.contract_signed_by = actor
    draft.updated_by = actor
    draft.full_clean()
    draft.save(update_fields=update_fields)

    application = PreconfirmationRevisionApplication.objects.create(
        proposal=proposal,
        issuance=issuance,
        applied_document=issued_doc,
        operation_id=operation_id,
        provider=provider,
        proof_id=proof_id,
        signed_pdf_sha256=signed_sha,
        previous_contract_sha256=previous_document.pdf_content_checksum,
        titansign_request_id=titansign_request_id,
        titansign_outbox_event_id=titansign_outbox_event_id,
        applied_by=actor,
    )
    AuditEvent.objects.create(
        actor=actor,
        action="preconfirmation_revision.applied",
        target_type="preconfirmation_revision_application",
        target_id=str(application.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "proposal_id": str(proposal.pk),
            "previous_document_id": str(previous_document.pk),
            "applied_document_id": str(issued_doc.pk),
            "previous_contract_sha256": previous_document.pdf_content_checksum,
            "signed_pdf_sha256": signed_sha,
            "provider": provider,
            "proof_id": proof_id,
            "operation_id": str(operation_id),
            "titansign_request_id": str(titansign_request_id) if titansign_request_id else None,
            "titansign_outbox_event_id": (
                str(titansign_outbox_event_id) if titansign_outbox_event_id else None
            ),
        },
    )
    return application


@transaction.atomic
def abandon_preconfirmation_revision(*, scope, dossier_id, proposal_id, reason, actor):
    """Close a proposal without changing the signed dossier or its artifacts."""
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
        raise ValueError("Un motif d’abandon est requis.")
    reason = reason.strip()
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    proposal = PreconfirmationContractRevision.objects.get(
        pk=proposal_id, **{f"predecessor_document__{owner_field}": draft.pk}
    )
    if PreconfirmationRevisionApplication.objects.filter(proposal=proposal).exists():
        raise ValueError("Cette proposition a déjà été appliquée et ne peut pas être abandonnée.")
    existing = PreconfirmationRevisionClosure.objects.filter(proposal=proposal).first()
    if existing:
        if (
            existing.replacement_id is None
            and existing.actor_id == actor.pk
            and existing.reason == reason
        ):
            return existing
        raise ValueError("Cette proposition est déjà close.")
    _cancel_open_titansign_requests_for_issuance(proposal=proposal)
    return PreconfirmationRevisionClosure.objects.create(
        proposal=proposal, actor=actor, reason=reason
    )


def has_active_preconfirmation_revision(*, scope, dossier_id):
    """Check for a pending transition while the caller holds the dossier lock."""
    _, owner_field = _scope_model(scope)
    return PreconfirmationContractRevision.objects.filter(
        **{f"predecessor_document__{owner_field}": dossier_id},
        closure__isnull=True,
        application__isnull=True,
    ).exists()

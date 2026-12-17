"""Isolated remote client signing service (LOT G — OFF by default, simulated OTP only).

Reuses canonical TitanSign Core & TS-024 remote primitives:
- `invitation.py` + `invitation_store.py` (`titansign_remote_invitation` with immutability guard)
- `access_gate.py` (`charge_attempt` + `throttled_exchange`, PostgreSQL-serialized rate limiting)
- `otp.py` (salted SHA-256 OTP with persistent failed-attempt cap & single-use consumption)
- `channel.py` (`SimulatedRemoteChannel` — zero live SMTP/SMS calls)
- `session_issuance.py` + `native_visual_record.py` + `native_finalization.py`

Security invariants:
- Remote client NEVER receives an ERP session, ERP navigation, or access to any other dossier.
- Raw token is carried in the URL fragment and omitted from query parameters, storage and logs.
- Public operations normalize failures to `remote_invitation_unavailable` and charge attempts
  BEFORE any invitation lookup.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.utils import timezone

from apps.signatures.config import is_remote_signing_enabled
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.employee_capture_http import ALLOWED_CLIENT_SIGNER_CAPACITIES
from apps.signatures.erp_runtime_gateway import (
    DjangoDefaultStoragePDFStore,
    _resolve_erp_pdf_storage_paths,
    _runtime_schema,
    _runtime_tenant_id,
    _titansign_search_path,
    consent_for_role,
    expected_consent_sha_by_role_for_policy,
    read_pdf_page_count_pypdf,
)
from apps.signatures.erp_sync_adapter import (
    _assert_provenance_matches,
    _default_erp_sync_provenance_resolver,
    _load_canonical_revision_by_id,
    _load_operational_revision_with_bytes,
    _lock_document_orm,
    _lock_dossier_orm,
    _require_dossier_write_actor,
    _require_private_document_read_actor,
)
from apps.signatures.lifecycle import RequestState, SignatureLifecycleError
from apps.signatures.local_keyring import build_runtime_evidence_key_provider
from apps.signatures.models import SignatureParticipant, SignatureRequest
from apps.signatures.native_finalization import (
    REMOTE_CLIENT_IDENTIFICATION_LEVEL,
    all_required_participants_staged,
    compute_counter_identity_sha256,
    finalize_native_signature_request,
)
from apps.signatures.native_visual_record import stage_native_visual_record
from apps.signatures.policy_repository import load_request_policy
from apps.signatures.remote.access_gate import charge_attempt, throttled_exchange
from apps.signatures.remote.channel import (
    RemoteChannel,
    SimulatedRemoteChannel,
    mask_recipient_contact,
)
from apps.signatures.remote.invitation import (
    MAX_LIFETIME_SECONDS,
    CurrentAccess,
    Invitation,
    InvitationError,
    InvitationScope,
    issue_invitation,
    require_invitation_token,
)
from apps.signatures.remote.invitation_store import (
    _load as _load_invitation_row,
)
from apps.signatures.remote.invitation_store import (
    _table as _invitation_table,
)
from apps.signatures.remote.invitation_store import (
    revoke_invitation,
    stage_invitation,
)
from apps.signatures.remote.otp import (
    consume_verified_otp,
    issue_remote_otp,
    verify_remote_otp,
)
from apps.signatures.remote.reception_gate import validated_https_origin
from apps.signatures.remote.session_grant import mint_grant
from apps.signatures.remote.session_store import require_session
from apps.signatures.session_issuance import issue_native_session

_ERROR = "remote_invitation_unavailable"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_DOWNLOAD_WINDOW_MINUTES = 15


def _attempt_hmac_key() -> bytes:
    raw = getattr(settings, "TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY", "")
    if isinstance(raw, bytes) and 32 <= len(raw) <= 64:
        return raw
    if isinstance(raw, str) and raw.strip():
        return hashlib.sha256(b"titansign-remote-hmac-v1|" + raw.encode("utf-8")).digest()
    raise SignatureLifecycleError("signature_remote_unavailable")


def _remote_capabilities_sha256() -> str:
    return hashlib.sha256(b"titansign-remote-web-v1").hexdigest()


def _public_origin() -> str:
    try:
        return validated_https_origin(getattr(settings, "TITANSIGN_REMOTE_PUBLIC_ORIGIN", ""))
    except ValueError:
        raise SignatureLifecycleError("signature_remote_unavailable") from None


def _require_remote_enabled() -> None:
    if not is_remote_signing_enabled():
        raise SignatureLifecycleError("signature_remote_unavailable")


def _check_public_attempt_gate(
    *, peer: str, tenant_id: UUID, invitation_id: UUID, using: str
) -> None:
    _require_remote_enabled()
    schema = _runtime_schema()
    key = _attempt_hmac_key()
    allowed = charge_attempt(
        peer=peer,
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        key=key,
        schema=schema,
        using=using,
    )
    if not allowed:
        raise InvitationError(_ERROR)


@dataclass(frozen=True, slots=True)
class StaffIssuedRemoteInvitation:
    invitation_id: UUID
    tenant_id: UUID
    request_id: UUID
    participant_id: UUID
    state: str
    expires_at_iso: str
    signing_path: str
    signing_url: str
    masked_recipient: str
    delivery_channel: str


def issue_client_remote_invitation(
    *,
    actor: object,
    request_id: UUID,
    signer_name: str,
    signer_capacity: str = "client_signatory",
    recipient_contact: str = "",
    lifetime_seconds: int = 3600,
    channel: RemoteChannel | None = None,
    using: str = "default",
) -> StaffIssuedRemoteInvitation:
    """Authorized ERP staff issues a single-use isolated remote client signing link."""
    from apps.audit.models import AuditEvent

    _require_remote_enabled()
    if (
        not isinstance(signer_name, str)
        or not 2 <= len(signer_name.strip()) <= 160
        or signer_capacity not in ALLOWED_CLIENT_SIGNER_CAPACITIES
        or type(lifetime_seconds) is not int
        or not 60 <= lifetime_seconds <= MAX_LIFETIME_SECONDS
    ):
        raise SignatureLifecycleError("signature_invalid_request")

    if not isinstance(recipient_contact, str) or len(recipient_contact) > 160:
        raise SignatureLifecycleError("signature_invalid_request")
    origin = _public_origin()
    clean_signer_name = " ".join(signer_name.split())
    masked_contact = mask_recipient_contact(recipient_contact)
    schema = _runtime_schema()
    tenant_id = _runtime_tenant_id()
    active_channel = channel or SimulatedRemoteChannel()

    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            req_meta = (
                SignatureRequest.objects.using(using)
                .filter(pk=request_id, tenant_id=tenant_id)
                .values("revision_id")
                .first()
            )
            if req_meta is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            rev = _load_canonical_revision_by_id(
                schema=schema,
                tenant_id=tenant_id,
                revision_id=req_meta["revision_id"],
                using=using,
            )
            draft = _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=using)
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=using,
            )
            actor_pk = _require_dossier_write_actor(actor, document_type=doc.document_type)
            req = (
                SignatureRequest.objects.using(using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=tenant_id)
                .first()
            )
            if req is None or req.state not in (
                RequestState.READY.value,
                RequestState.IN_PROGRESS.value,
                RequestState.PARTIALLY_SIGNED.value,
            ):
                raise SignatureLifecycleError("signature_request_not_open")
            now = timezone.now().astimezone(UTC)
            if req.expires_at <= now:
                raise SignatureLifecycleError("signature_request_not_open")
            if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now:
                raise SignatureLifecycleError("signature_revision_obsolete")
            if not isinstance(doc.pdf_content_checksum, str) or not hmac.compare_digest(
                doc.pdf_content_checksum, req.document_sha256
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")
            effective_app_id = _default_erp_sync_provenance_resolver(
                draft=draft, document=doc, using=using
            )
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=rev.application_id,
                document=doc,
            )
            customer = getattr(draft, "customer", None)
            if customer is None or getattr(customer, "is_deleted", False):
                raise SignatureLifecycleError("signature_operational_target_invalid")
            client_part = (
                SignatureParticipant.objects.using(using)
                .select_for_update()
                .filter(request=req, role="client")
                .first()
            )
            if client_part is None or client_part.signer_ref != f"customer-{customer.pk}":
                raise SignatureLifecycleError("signature_operational_target_invalid")

            policy, _ = load_request_policy(tenant_id=tenant_id, request_id=req.pk, using=using)
            _, consent_sha = consent_for_role("client", consent_version=policy.consent_version)
            invitation_id = uuid4()
            scope = InvitationScope(
                invitation_id=invitation_id,
                tenant_id=tenant_id,
                request_id=req.pk,
                revision_id=req.revision_id,
                participant_id=client_part.pk,
                document_sha256=req.document_sha256,
                policy_sha256=req.policy_sha256,
                consent_sha256=consent_sha,
                recipient_ref=client_part.signer_ref,
            )
            issued = issue_invitation(
                scope,
                now=now,
                request_expires_at=req.expires_at,
                lifetime_seconds=lifetime_seconds,
            )
            # Expired invitations must not monopolize the partial unique index.
            # The request and participant are already locked in canonical order.
            table = _invitation_table(schema)
            with connections[using].cursor() as cur:
                cur.execute(
                    f"""
                    SELECT invitation_id FROM {table}
                    WHERE tenant_id = %s AND request_id = %s AND revision_id = %s
                      AND participant_id = %s AND state = 'issued' AND expires_at <= %s
                    ORDER BY invitation_id FOR UPDATE
                    """,
                    [tenant_id, req.pk, req.revision_id, client_part.pk, now],
                )
                expired_ids = [row[0] for row in cur.fetchall()]
            for expired_id in expired_ids:
                revoke_invitation(
                    tenant_id=tenant_id, invitation_id=expired_id, schema=schema, using=using
                )
            try:
                stage_invitation(issued.invitation, schema=schema, using=using)
            except InvitationError:
                raise SignatureLifecycleError("signature_request_already_active") from None

            expires_iso = issued.invitation.expires_at.astimezone(UTC).isoformat()
            signing_path = f"/sign/remote/{tenant_id}/{invitation_id}#token={issued.token}"
            signing_url = f"{origin}{signing_path}"

            # Log the invitation ID, masked contact and signer identity.
            AuditEvent.objects.using(using).create(
                actor=actor,
                action="titansign.remote_invitation_issued",
                target_type="signature_remote_invitation",
                target_id=str(invitation_id),
                metadata={
                    "tenant_id": str(tenant_id),
                    "request_id": str(req.pk),
                    "revision_id": str(req.revision_id),
                    "participant_id": str(client_part.pk),
                    "dossier_id": str(draft.pk),
                    "document_id": str(doc.pk),
                    "issuer_actor_id": actor_pk,
                    "issuer_actor_ref": f"employee-{actor_pk}",
                    "customer_id": str(customer.pk),
                    "customer_display_name": getattr(customer, "display_name", ""),
                    "client_signer_name": clean_signer_name,
                    "client_signer_capacity": signer_capacity,
                    "masked_recipient": masked_contact,
                    "delivery_channel": active_channel.channel_name,
                    "expires_at": expires_iso,
                },
            )

    active_channel.send_invitation_link(
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        masked_recipient=masked_contact,
        signing_url=signing_url,
        expires_at_iso=expires_iso,
    )
    return StaffIssuedRemoteInvitation(
        invitation_id=invitation_id,
        tenant_id=tenant_id,
        request_id=request_id,
        participant_id=client_part.pk,
        state=issued.invitation.state,
        expires_at_iso=expires_iso,
        signing_path=signing_path,
        signing_url=signing_url,
        masked_recipient=masked_contact,
        delivery_channel=active_channel.channel_name,
    )


def revoke_client_remote_invitation(
    *,
    actor: object,
    request_id: UUID,
    invitation_id: UUID,
    using: str = "default",
) -> str:
    """Authorized ERP staff revokes an open remote invitation."""
    from apps.audit.models import AuditEvent

    _require_remote_enabled()
    schema = _runtime_schema()
    tenant_id = _runtime_tenant_id()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            req_meta = (
                SignatureRequest.objects.using(using)
                .filter(pk=request_id, tenant_id=tenant_id)
                .values("revision_id")
                .first()
            )
            if req_meta is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            rev = _load_canonical_revision_by_id(
                schema=schema,
                tenant_id=tenant_id,
                revision_id=req_meta["revision_id"],
                using=using,
            )
            _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=using)
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=using,
            )
            _require_dossier_write_actor(actor, document_type=doc.document_type)
            req = (
                SignatureRequest.objects.using(using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=tenant_id)
                .first()
            )
            if req is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            try:
                invitation = _load_invitation_row(
                    connections[using],
                    _invitation_table(schema),
                    tenant_id,
                    invitation_id,
                    lock=True,
                )
                if (
                    invitation.scope.request_id != req.pk
                    or invitation.scope.revision_id != req.revision_id
                ):
                    raise InvitationError(_ERROR)
                new_state = revoke_invitation(
                    tenant_id=tenant_id,
                    invitation_id=invitation_id,
                    request_id=request_id,
                    revision_id=req_meta["revision_id"],
                    schema=schema,
                    using=using,
                )
            except InvitationError:
                raise SignatureLifecycleError("signature_request_not_open") from None
            AuditEvent.objects.using(using).create(
                actor=actor,
                action="titansign.remote_invitation_revoked",
                target_type="signature_remote_invitation",
                target_id=str(invitation_id),
                metadata={"request_id": str(request_id), "new_state": new_state},
            )
            return new_state


def get_request_remote_invitation_status(
    *, actor: object, request_id: UUID, using: str = "default"
) -> list[dict[str, object]]:
    """Read-only list of remote invitations for an ERP signature request (zero raw tokens)."""
    _require_remote_enabled()
    schema = _runtime_schema()
    tenant_id = _runtime_tenant_id()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            req_meta = (
                SignatureRequest.objects.using(using)
                .filter(pk=request_id, tenant_id=tenant_id)
                .values("revision_id")
                .first()
            )
            if req_meta is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            rev = _load_canonical_revision_by_id(
                schema=schema,
                tenant_id=tenant_id,
                revision_id=req_meta["revision_id"],
                using=using,
            )
            _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=using)
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=using,
            )
            _require_private_document_read_actor(actor, document_type=doc.document_type)
            table = _invitation_table(schema)
            with connections[using].cursor() as cur:
                cur.execute(
                    f"""
                    SELECT invitation_id, state, issued_at, expires_at, closed_at, session_id
                    FROM {table}
                    WHERE tenant_id = %s AND request_id = %s
                    ORDER BY issued_at DESC
                    LIMIT 20
                    """,
                    [tenant_id, request_id],
                )
                rows = cur.fetchall()
            out: list[dict[str, object]] = []
            for inv_id, st, issued_at, expires_at, closed_at, sess_id in rows:
                out.append(
                    {
                        "invitation_id": str(inv_id),
                        "state": st,
                        "issued_at": issued_at.astimezone(UTC).isoformat(),
                        "expires_at": expires_at.astimezone(UTC).isoformat(),
                        "closed_at": closed_at.astimezone(UTC).isoformat() if closed_at else None,
                        "redeemed_session_id": str(sess_id) if sess_id else None,
                    }
                )
            return out


def _load_invitation_audit_meta(invitation_id: UUID, *, using: str) -> dict[str, object]:
    from apps.audit.models import AuditEvent

    ev = (
        AuditEvent.objects.using(using)
        .filter(
            action="titansign.remote_invitation_issued",
            target_type="signature_remote_invitation",
            target_id=str(invitation_id),
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if ev is None or not isinstance(ev.metadata, dict):
        raise InvitationError(_ERROR)
    return ev.metadata


def _load_valid_open_invitation(
    *, schema: str, tenant_id: UUID, invitation_id: UUID, token: str, using: str
) -> Invitation:
    db = connections[using]
    inv = _load_invitation_row(db, _invitation_table(schema), tenant_id, invitation_id, lock=False)
    require_invitation_token(inv, token=token, now=timezone.now())
    return inv


def inspect_remote_invitation(
    *, peer: str, tenant_id: UUID, invitation_id: UUID, token: str, using: str = "default"
) -> dict[str, object]:
    """Public isolated inspection of one remote invitation (no ERP session or navigation)."""
    _check_public_attempt_gate(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, using=using
    )
    schema = _runtime_schema()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            inv = _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            return {
                "invitation_id": str(invitation_id),
                "state": inv.state,
                "expires_at": inv.expires_at.astimezone(UTC).isoformat(),
                "otp_required": True,
            }


def request_remote_otp(
    *,
    peer: str,
    tenant_id: UUID,
    invitation_id: UUID,
    token: str,
    channel: RemoteChannel | None = None,
    using: str = "default",
) -> dict[str, object]:
    """Public endpoint requesting a simulated OTP code for an open remote invitation."""
    _check_public_attempt_gate(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, using=using
    )
    schema = _runtime_schema()
    active_channel = channel or SimulatedRemoteChannel()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            meta = _load_invitation_audit_meta(invitation_id, using=using)
            issued_otp = issue_remote_otp(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                delivery_channel=active_channel.channel_name,
                using=using,
            )
    expires_iso = issued_otp.expires_at.astimezone(UTC).isoformat()
    active_channel.send_otp_code(
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        masked_recipient=str(meta.get("masked_recipient") or ""),
        otp_code=issued_otp.code,
        expires_at_iso=expires_iso,
    )
    payload: dict[str, object] = {
        "otp_id": str(issued_otp.otp_id),
        "expires_at": expires_iso,
        "delivery_channel": active_channel.channel_name,
        "masked_recipient": str(meta.get("masked_recipient") or ""),
    }
    # Simulated demo echo is strictly opt-in (OFF by default) for local reception demos.
    if getattr(settings, "TITANSIGN_REMOTE_SIMULATED_OTP_ECHO", False) is True:
        payload["simulated_otp_code"] = issued_otp.code
    return payload


def verify_remote_otp_public(
    *,
    peer: str,
    tenant_id: UUID,
    invitation_id: UUID,
    token: str,
    otp_id: UUID,
    code: str,
    using: str = "default",
) -> dict[str, object]:
    """Public OTP verification committing attempt counters even on mismatch."""
    _check_public_attempt_gate(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, using=using
    )
    schema = _runtime_schema()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            verified_at = verify_remote_otp(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                otp_id=otp_id,
                code=code,
                using=using,
            )
    if verified_at is None:
        raise InvitationError(_ERROR)
    # Failed attempts have already committed; only a successful code can obtain the grant.
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            inv = _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            grant = mint_grant(
                key=_attempt_hmac_key(),
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                otp_id=otp_id,
                token_digest=inv.token_sha256,
                verified_at=verified_at,
            )
            require_session(
                schema=schema,
                inv=inv,
                otp_id=otp_id,
                remote_session=grant,
                key=_attempt_hmac_key(),
                using=using,
            )
            meta = _load_invitation_audit_meta(invitation_id, using=using)
            policy, _ = load_request_policy(
                tenant_id=tenant_id, request_id=inv.scope.request_id, using=using
            )
            consent_text, consent_sha = consent_for_role(
                "client", consent_version=policy.consent_version
            )
            if not hmac.compare_digest(consent_sha, inv.scope.consent_sha256):
                raise InvitationError(_ERROR)
            return {
                "otp_id": str(otp_id),
                "verified": True,
                "remote_session": grant,
                "document_sha256": inv.scope.document_sha256,
                "consent_text": consent_text,
                "consent_sha256": consent_sha,
                "signer_name": str(meta.get("client_signer_name") or ""),
            }


def preview_remote_original_pdf(
    *,
    peer: str,
    tenant_id: UUID,
    invitation_id: UUID,
    token: str,
    otp_id: UUID,
    remote_session: str,
    using: str = "default",
) -> tuple[bytes, str]:
    """Stream exact frozen original PDF for the single invited document after OTP verification."""
    _check_public_attempt_gate(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, using=using
    )
    schema = _runtime_schema()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            inv = _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            # Recheck current target before granting private PDF access.
            rev = _load_canonical_revision_by_id(
                schema=schema, tenant_id=tenant_id, revision_id=inv.scope.revision_id, using=using
            )
            draft = _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=using)
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=using,
            )
            req = (
                SignatureRequest.objects.using(using)
                .select_for_update()
                .filter(pk=inv.scope.request_id, tenant_id=tenant_id)
                .first()
            )
            now = timezone.now()
            if (
                req is None
                or req.revision_id != inv.scope.revision_id
                or req.state
                not in (
                    RequestState.READY.value,
                    RequestState.IN_PROGRESS.value,
                    RequestState.PARTIALLY_SIGNED.value,
                )
                or req.expires_at <= now
                or req.document_sha256 != inv.scope.document_sha256
                or req.policy_sha256 != inv.scope.policy_sha256
                or doc.pdf_content_checksum != inv.scope.document_sha256
                or (doc.valid_until is not None and doc.valid_until <= now)
            ):
                raise InvitationError(_ERROR)
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=_default_erp_sync_provenance_resolver(
                    draft=draft, document=doc, using=using
                ),
                bound_app_id=rev.application_id,
                document=doc,
            )
            # Core locks precede OTP lock. Re-read invitation after Core locks.
            inv = _load_valid_open_invitation(
                schema=schema,
                tenant_id=tenant_id,
                invitation_id=invitation_id,
                token=token,
                using=using,
            )
            require_session(
                schema=schema,
                inv=inv,
                otp_id=otp_id,
                remote_session=remote_session,
                key=_attempt_hmac_key(),
                using=using,
            )
            op_rev = _load_operational_revision_with_bytes(
                schema=schema,
                tenant_id=tenant_id,
                revision_id=inv.scope.revision_id,
                using=using,
            )
            digest = hashlib.sha256(op_rev.pdf_bytes).hexdigest()
            if not hmac.compare_digest(digest, inv.scope.document_sha256):
                raise InvitationError(_ERROR)
            return op_rev.pdf_bytes, digest


def redeem_and_sign_remote(
    *,
    peer: str,
    tenant_id: UUID,
    invitation_id: UUID,
    token: str,
    otp_id: UUID,
    remote_session: str,
    consent_sha256: str,
    visual_payload_bytes: bytes,
    idempotency_key: UUID,
    using: str = "default",
) -> dict[str, object]:
    """Atomically redeem one remote invitation, stage visual proof, and finalize when complete."""
    from apps.audit.models import AuditEvent

    _require_remote_enabled()
    if (
        not isinstance(consent_sha256, str)
        or not _HEX64.fullmatch(consent_sha256)
        or type(visual_payload_bytes) is not bytes
        or not visual_payload_bytes
    ):
        raise InvitationError(_ERROR)

    schema = _runtime_schema()
    key = _attempt_hmac_key()
    key_provider = build_runtime_evidence_key_provider()
    pdf_store = DjangoDefaultStoragePDFStore()
    ctx: dict[str, object] = {}

    def _resolve_access(scope: InvitationScope, alias: str) -> CurrentAccess:
        with connections[alias].cursor() as cur:
            cur.execute(f'SET LOCAL search_path TO "{schema}", public')
        rev = _load_canonical_revision_by_id(
            schema=schema, tenant_id=scope.tenant_id, revision_id=scope.revision_id, using=alias
        )
        draft = _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=alias)
        doc = _lock_document_orm(
            activity=rev.activity,
            dossier_id=rev.dossier_id,
            document_id=rev.document_id,
            using=alias,
        )
        now = timezone.now().astimezone(UTC)
        if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now:
            raise InvitationError(_ERROR)
        if not isinstance(doc.pdf_content_checksum, str) or not hmac.compare_digest(
            doc.pdf_content_checksum, scope.document_sha256
        ):
            raise InvitationError(_ERROR)
        effective_app_id = _default_erp_sync_provenance_resolver(
            draft=draft, document=doc, using=alias
        )
        try:
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=rev.application_id,
                document=doc,
            )
        except SignatureLifecycleError:
            raise InvitationError(_ERROR) from None
        req = (
            SignatureRequest.objects.using(alias)
            .select_for_update()
            .filter(pk=scope.request_id, tenant_id=scope.tenant_id)
            .first()
        )
        if req is None or req.state not in (
            RequestState.READY.value,
            RequestState.IN_PROGRESS.value,
            RequestState.PARTIALLY_SIGNED.value,
        ):
            raise InvitationError(_ERROR)
        part = (
            SignatureParticipant.objects.using(alias)
            .select_for_update()
            .filter(pk=scope.participant_id, request=req, role="client")
            .first()
        )
        if part is None:
            raise InvitationError(_ERROR)
        customer = getattr(draft, "customer", None)
        if customer is None or part.signer_ref != f"customer-{customer.pk}":
            raise InvitationError(_ERROR)
        meta = _load_invitation_audit_meta(scope.invitation_id, using=alias)
        issuer_user = (
            get_user_model()
            .objects.using(alias)
            .filter(pk=meta.get("issuer_actor_id"), is_active=True)
            .first()
        )
        if issuer_user is None:
            raise InvitationError(_ERROR)
        # The issuer may have lost commercial access since the link was created.
        _require_dossier_write_actor(issuer_user, document_type=doc.document_type)
        policy, page_count = load_request_policy(
            tenant_id=scope.tenant_id, request_id=req.pk, using=alias
        )
        op_rev = _load_operational_revision_with_bytes(
            schema=schema, tenant_id=scope.tenant_id, revision_id=req.revision_id, using=alias
        )
        if read_pdf_page_count_pypdf(op_rev.pdf_bytes) != page_count:
            raise InvitationError(_ERROR)
        # Check the bearer against the exact durable challenge before consumption.
        inv = _load_valid_open_invitation(
            schema=schema,
            tenant_id=scope.tenant_id,
            invitation_id=scope.invitation_id,
            token=token,
            using=alias,
        )
        if (
            inv.scope != scope
            or req.revision_id != scope.revision_id
            or req.policy_sha256 != scope.policy_sha256
        ):
            raise InvitationError(_ERROR)
        require_session(
            schema=schema,
            inv=inv,
            otp_id=otp_id,
            remote_session=remote_session,
            key=key,
            using=alias,
        )
        # Consume verified OTP inside the exact same transaction as redemption
        consume_verified_otp(
            schema=schema,
            tenant_id=scope.tenant_id,
            invitation_id=scope.invitation_id,
            otp_id=otp_id,
            using=alias,
        )
        ctx.update(
            {
                "req": req,
                "part": part,
                "draft": draft,
                "doc": doc,
                "policy": policy,
                "page_count": page_count,
                "meta": meta,
                "issuer_user": issuer_user,
            }
        )
        return CurrentAccess(
            scope=scope,
            authenticated_recipient_ref=part.signer_ref,
            identity_verified=True,
            remote_authorized=True,
            participant_eligible=True,
            consent_accepted=hmac.compare_digest(consent_sha256, scope.consent_sha256),
            accepted_consent_sha256=consent_sha256,
            request_expires_at=req.expires_at,
        )

    def _create_and_stage_session(scope: InvitationScope, alias: str) -> UUID:
        req = ctx["req"]
        part = ctx["part"]
        draft = ctx["draft"]
        doc = ctx["doc"]
        policy = ctx["policy"]
        page_count = ctx["page_count"]
        meta = ctx["meta"]
        issuer_user = ctx["issuer_user"]

        issued_sess = issue_native_session(
            tenant_id=scope.tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            participant_id=part.pk,
            document_sha256=req.document_sha256,
            capabilities_sha256=_remote_capabilities_sha256(),
            frozen_policy=policy,
            page_count=page_count,
            using=alias,
        )
        session_id = issued_sess.scope.session_id
        actor_ref = str(meta["issuer_actor_ref"])
        signer_name = str(meta["client_signer_name"])
        signer_capacity = str(meta["client_signer_capacity"])
        customer_display_name = str(meta["customer_display_name"])
        customer_id = str(meta["customer_id"])

        identity_sha = compute_counter_identity_sha256(
            request_id=str(req.pk),
            revision_id=str(req.revision_id),
            participant_id=str(part.pk),
            session_id=str(session_id),
            customer_id=customer_id,
            customer_display_name=customer_display_name,
            signer_name=signer_name,
            signer_capacity=signer_capacity,
            assisted_by_actor_ref=actor_ref,
            identification_level=REMOTE_CLIENT_IDENTIFICATION_LEVEL,
        )
        AuditEvent.objects.using(alias).create(
            actor=issuer_user,
            action="titansign.client_remote_session_issued",
            target_type="signature_session",
            target_id=str(session_id),
            metadata={
                "request_id": str(req.pk),
                "revision_id": str(req.revision_id),
                "participant_id": str(part.pk),
                "session_id": str(session_id),
                "invitation_id": str(scope.invitation_id),
                "otp_id": str(otp_id),
                "document_id": str(doc.pk),
                "dossier_id": str(draft.pk),
                "assisted_by_actor_ref": actor_ref,
                "client_signer_ref": part.signer_ref,
                "client_customer_id": customer_id,
                "client_customer_display_name": customer_display_name,
                "client_signer_name": signer_name,
                "client_signer_capacity": signer_capacity,
                "identification_level": REMOTE_CLIENT_IDENTIFICATION_LEVEL,
                "counter_identity_sha256": identity_sha,
                "consent_version": policy.consent_version,
                "consent_sha256": scope.consent_sha256,
            },
        )
        # Re-bind the submitted visual payload's session_id field if it carried the invitation_id
        # placeholder before session issuance, preserving strict stroke parsing.
        import json as _json

        try:
            raw_obj = _json.loads(visual_payload_bytes.decode("utf-8"))
        except Exception:
            raise InvitationError(_ERROR) from None
        if (
            not isinstance(raw_obj, dict)
            or raw_obj.get("session_id") != str(scope.invitation_id)
            or not isinstance(raw_obj.get("document_sha256"), str)
            or not hmac.compare_digest(raw_obj["document_sha256"], req.document_sha256)
        ):
            raise InvitationError(_ERROR)
        raw_obj["session_id"] = str(session_id)
        bound_body = _json.dumps(raw_obj, separators=(",", ":")).encode("utf-8")

        now = timezone.now()
        acceptance = ConsentAcceptance(
            scope=issued_sess.scope,
            policy_sha256=req.policy_sha256,
            version=policy.consent_version,
            text_sha256=scope.consent_sha256,
            locale="fr-MG",
            actor_ref=actor_ref,
            signer_ref=part.signer_ref,
            accepted_at=now,
            accepted=True,
        )
        ref = stage_native_visual_record(
            body=bound_body,
            expected_scope=issued_sess.scope,
            expected_policy_sha256=req.policy_sha256,
            token=issued_sess.token,
            idempotency_key=idempotency_key,
            frozen_policy=policy,
            page_count=page_count,
            acceptance=acceptance,
            consent_text_sha256=scope.consent_sha256,
            consent_locale="fr-MG",
            evidence_id=uuid4(),
            key_provider=key_provider,
            using=alias,
        )
        from apps.signatures.models import SignatureConsumptionReceipt

        persisted_receipt = SignatureConsumptionReceipt.objects.using(alias).get(pk=session_id)
        AuditEvent.objects.using(alias).create(
            actor=issuer_user,
            action="titansign.session_consent_recorded",
            target_type="signature_session",
            target_id=str(session_id),
            metadata={
                "request_id": str(req.pk),
                "revision_id": str(req.revision_id),
                "participant_id": str(part.pk),
                "session_id": str(session_id),
                "role": "client",
                "actor_ref": actor_ref,
                "signer_ref": part.signer_ref,
                "evidence_id": str(ref.evidence_id),
                "consent_version": policy.consent_version,
                "consent_text_sha256": scope.consent_sha256,
                "consent_locale": "fr-MG",
                "accepted_at_iso": now.astimezone(UTC).isoformat(timespec="microseconds"),
                "receipt_consent_sha256": persisted_receipt.consent_sha256,
                "client_customer_id": customer_id,
                "client_customer_display_name": customer_display_name,
                "client_signer_name": signer_name,
                "client_signer_capacity": signer_capacity,
                "assisted_by_actor_ref": actor_ref,
                "identification_level": REMOTE_CLIENT_IDENTIFICATION_LEVEL,
                "counter_identity_sha256": identity_sha,
            },
        )
        ctx["evidence_id"] = ref.evidence_id
        if all_required_participants_staged(
            tenant_id=scope.tenant_id, request_id=req.pk, using=alias
        ):
            finalized = finalize_native_signature_request(
                schema=schema,
                tenant_id=scope.tenant_id,
                request_id=req.pk,
                actor=issuer_user,
                key_provider=key_provider,
                pdf_store=pdf_store,
                auto_project=True,
                expected_consent_sha_by_role=expected_consent_sha_by_role_for_policy(policy),
                using=alias,
            )
            ctx["finalized"] = finalized
        return session_id

    session_id = throttled_exchange(
        peer=peer,
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        token=token,
        key=key,
        schema=schema,
        resolve_current_access=_resolve_access,
        create_capture_session=_create_and_stage_session,
        using=using,
    )
    finalized = ctx.get("finalized")
    result: dict[str, object] = {
        "invitation_id": str(invitation_id),
        "session_id": str(session_id),
        "evidence_id": str(ctx["evidence_id"]),
        "state": "completed" if finalized is not None else "staged",
    }
    if finalized is not None:
        result["finalization"] = {
            "request_id": str(finalized.request_id),
            "original_pdf_sha256": finalized.original_pdf_sha256,
            "signed_pdf_sha256": finalized.signed_pdf_sha256,
            "projection_status": finalized.projection_status,
            "signature_mode": finalized.signature_mode,
        }
    return result


def download_remote_final_pdf(
    *,
    peer: str,
    tenant_id: UUID,
    invitation_id: UUID,
    token: str,
    otp_id: UUID,
    remote_session: str,
    using: str = "default",
) -> tuple[bytes, str]:
    """Allow immediate post-signature download of the signed PDF within 15 min of redemption."""
    _check_public_attempt_gate(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, using=using
    )
    if not isinstance(token, str) or not _HEX64.fullmatch(token):
        raise InvitationError(_ERROR)
    schema = _runtime_schema()
    pdf_store = DjangoDefaultStoragePDFStore()
    with transaction.atomic(using=using):
        with _titansign_search_path(schema=schema, using=using):
            db = connections[using]
            inv = _load_invitation_row(
                db, _invitation_table(schema), tenant_id, invitation_id, lock=False
            )
            if inv.state != "redeemed" or inv.closed_at is None:
                raise InvitationError(_ERROR)
            now = timezone.now().astimezone(UTC)
            if now > inv.closed_at.astimezone(UTC) + timedelta(minutes=_DOWNLOAD_WINDOW_MINUTES):
                raise InvitationError(_ERROR)
            from apps.signatures.remote.invitation import _token_digest

            expected_digest = _token_digest(inv.scope, inv.issued_at, inv.expires_at, token)
            if not hmac.compare_digest(expected_digest, inv.token_sha256):
                raise InvitationError(_ERROR)
            require_session(
                schema=schema,
                inv=inv,
                otp_id=otp_id,
                remote_session=remote_session,
                key=_attempt_hmac_key(),
                using=using,
                final=True,
            )
            req = (
                SignatureRequest.objects.using(using)
                .filter(
                    pk=inv.scope.request_id,
                    tenant_id=tenant_id,
                    revision_id=inv.scope.revision_id,
                    state=RequestState.COMPLETED.value,
                )
                .first()
            )
            if req is None or req.document_sha256 != inv.scope.document_sha256:
                raise InvitationError(_ERROR)
            from apps.signatures.models import SignatureConsumptionReceipt

            # The redeemed invitation must point to its own consumed capture session.
            if (
                not SignatureConsumptionReceipt.objects.using(using)
                .filter(
                    session_id=inv.session_id,
                    session__participant_id=inv.scope.participant_id,
                    session__participant__request_id=req.pk,
                    session__state="consumed",
                    session__consumed_at__isnull=False,
                )
                .exists()
            ):
                raise InvitationError(_ERROR)
            from apps.audit.models import AuditEvent

            # Bind the consumed OTP to the exact session recorded during redemption.
            if (
                not AuditEvent.objects.using(using)
                .filter(
                    action="titansign.client_remote_session_issued",
                    target_type="signature_session",
                    target_id=str(inv.session_id),
                    metadata__invitation_id=str(invitation_id),
                    metadata__otp_id=str(otp_id),
                    metadata__request_id=str(req.pk),
                    metadata__revision_id=str(req.revision_id),
                )
                .exists()
            ):
                raise InvitationError(_ERROR)
            from apps.signatures.erp_sync_adapter import _load_immutable_receipt_for_request

            receipt = _load_immutable_receipt_for_request(
                schema=schema, tenant_id=tenant_id, request_id=inv.scope.request_id, using=using
            )
            if (
                receipt.revision_id != inv.scope.revision_id
                or receipt.original_pdf_sha256 != inv.scope.document_sha256
            ):
                raise InvitationError(_ERROR)
            _, signed_path = _resolve_erp_pdf_storage_paths(
                schema=schema,
                tenant_id=tenant_id,
                request_id=inv.scope.request_id,
                using=using,
            )
            pdf_bytes = pdf_store.read_bytes(signed_path)
            digest = hashlib.sha256(pdf_bytes).hexdigest()
            if not hmac.compare_digest(digest, receipt.signed_pdf_sha256):
                raise InvitationError(_ERROR)
            return pdf_bytes, digest

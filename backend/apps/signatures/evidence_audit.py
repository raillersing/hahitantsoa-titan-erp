"""Draft evidence access audit on a separate PostgreSQL connection.

Only trusted server-resolved actor facts may be used. Never persist proof
bytes, session tokens, key material or exception text.
"""

from uuid import UUID

from django.db import connections, transaction

from apps.signatures.evidence_access import EvidenceReadGrant
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureEvidenceAccessEvent

_ERROR = "signature_evidence_audit_unavailable"
_OUTCOMES = ("attempt", "denied", "failed", "release_ready")


def append_read_event(
    *,
    audit_using: str,
    read_using: str,
    attempt_id: UUID,
    grant: EvidenceReadGrant,
    outcome: str,
) -> None:
    """Append a committed event using a trusted, separately configured alias.

    Pending attempts do not imply successful release. A separate audit role
    and approved retention policy remain required.
    """
    if (
        audit_using == read_using
        or not isinstance(attempt_id, UUID)
        or not attempt_id.int
        or outcome not in _OUTCOMES
    ):
        raise SignatureLifecycleError(_ERROR)
    actor_id = tenant_id = evidence_id = None
    if isinstance(grant, EvidenceReadGrant):
        if type(grant.user_id) is int and 0 < grant.user_id < 2**63:
            actor_id = grant.user_id
        if isinstance(grant.tenant_id, UUID) and grant.tenant_id.int:
            tenant_id = grant.tenant_id
        if isinstance(grant.evidence_id, UUID) and grant.evidence_id.int:
            evidence_id = grant.evidence_id
    try:
        db = connections[audit_using]
        if db.vendor != "postgresql" or db.in_atomic_block or not db.get_autocommit():
            raise SignatureLifecycleError(_ERROR)
        with transaction.atomic(using=audit_using, durable=True):
            SignatureEvidenceAccessEvent.objects.using(audit_using).create(
                attempt_id=attempt_id,
                actor_id=actor_id,
                tenant_id=tenant_id,
                evidence_id=evidence_id,
                outcome=outcome,
            )
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None

"""Read-only structural reconciliation of a trusted tenant's draft vault."""

from dataclasses import dataclass
from uuid import UUID

from django.db.models import Exists, OuterRef

from apps.signatures.lifecycle import SessionState
from apps.signatures.models import (
    SignatureConsumptionReceipt,
    SignatureEvidenceEnvelope,
    SignatureRecord,
    SignatureSession,
)


@dataclass(frozen=True, slots=True)
class RecoveryPage:
    findings: tuple[tuple[UUID, str], ...]
    next_cursor: UUID | None


def inspect_evidence_page(
    *, tenant_id: UUID, after: UUID | None = None, limit: int = 100, using: str = "default"
) -> RecoveryPage:
    """Inspect without decrypting or writing. Use a stable snapshot for a full scan."""
    if (
        not isinstance(tenant_id, UUID)
        or not tenant_id.int
        or (after is not None and not isinstance(after, UUID))
        or type(limit) is not int
        or not 1 <= limit <= 500
    ):
        raise ValueError("invalid_evidence_recovery_scope")
    sessions = SignatureSession.objects.using(using).filter(
        participant__request__tenant_id=tenant_id
    )
    if after is not None:
        sessions = sessions.filter(pk__gt=after)
    related = {"pk": OuterRef("pk")}
    rows = list(
        sessions.order_by("pk")
        .annotate(
            has_receipt=Exists(SignatureConsumptionReceipt.objects.using(using).filter(**related)),
            has_record=Exists(SignatureRecord.objects.using(using).filter(**related)),
            has_envelope=Exists(SignatureEvidenceEnvelope.objects.using(using).filter(**related)),
        )
        .values_list("pk", "state", "consumed_at", "has_receipt", "has_record", "has_envelope")[
            : limit + 1
        ]
    )
    findings = []
    for session_id, state, consumed_at, receipt, record, envelope in rows[:limit]:
        if state != SessionState.CONSUMED.value:
            if consumed_at is not None or receipt or record or envelope:
                findings.append((session_id, "unexpected_consumption_state"))
            continue
        if consumed_at is None:
            findings.append((session_id, "missing_consumption_timestamp"))
        if not receipt:
            findings.append((session_id, "missing_receipt"))
        elif not record:
            findings.append((session_id, "missing_record"))
        elif not envelope:
            findings.append((session_id, "missing_envelope"))
    return RecoveryPage(tuple(findings), rows[limit - 1][0] if len(rows) > limit else None)

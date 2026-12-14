"""Bounded local execution of verified finalization events."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import connections

from apps.signatures.outbox_store import OutboxError

if TYPE_CHECKING:
    from apps.signatures.challenge import ChallengeScope
    from apps.signatures.evidence_keys import EvidenceKeyProvider
    from apps.signatures.final_document_readback import PDFReadbackSource
    from apps.signatures.finalization_transaction import ExpectedRoleEvidence, FinalizationBinding
    from apps.signatures.outbox_store import OutboxCandidate
    from apps.signatures.policies import SignaturePolicySnapshot


@dataclass(frozen=True, slots=True)
class OutboxBatchResult:
    delivered: int
    deferred: int
    quarantined: int


def run_finalization_batch(
    *,
    schema: str,
    resolve_inputs: Callable[
        [OutboxCandidate, str],
        tuple[FinalizationBinding, PDFReadbackSource, SignaturePolicySnapshot, int],
    ],
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    apply_database_projection: Callable[[OutboxCandidate, str], None],
    should_stop: Callable[[], bool],
    limit: int = 25,
    using: str = "default",
) -> OutboxBatchResult:
    """Commit each event independently and check for shutdown between events.

    The caller supplies trusted server dependencies. The guarded consumer
    verifies the artifacts and commits the projection and acknowledgement
    together. Only aggregate counts leave this executor.
    """
    if type(limit) is not int or not 1 <= limit <= 100 or not callable(should_stop):
        raise OutboxError("outbox_invalid_batch")
    if not connections[using].get_autocommit():
        raise OutboxError("outbox_batch_requires_autocommit")

    from apps.signatures.finalization_transaction import consume_verified_finalization_candidate

    counts = {"delivered": 0, "pending": 0, "quarantined": 0}
    for _ in range(limit):
        if should_stop():
            break
        state = consume_verified_finalization_candidate(
            schema=schema,
            resolve_inputs=resolve_inputs,
            key_provider=key_provider,
            verify_role_artifact=verify_role_artifact,
            verify_final_document=verify_final_document,
            apply_database_projection=apply_database_projection,
            using=using,
        )
        if state is None:
            break
        counts[state] += 1
    return OutboxBatchResult(counts["delivered"], counts["pending"], counts["quarantined"])

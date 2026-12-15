"""Internal gateway for the unmounted employee REST views.

A trusted resolver must lock and authorize the current business revision in
the default ERP transaction, and supply immutable server facts. It must be
read-only: the dedicated signature database commits independently of ERP.
No commercial confirmation, customer signing or external side effect occurs.
"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID

from django.db import connections, transaction

from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.employee_capture_http import CaptureChallengeResponse
from apps.signatures.employee_capture_service import (
    issue_employee_session,
    stage_employee_visual_record,
)
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot

_ERROR = "signature_employee_access_denied"


@dataclass(frozen=True, slots=True)
class EmployeeIssueFacts:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    participant_id: UUID
    document_sha256: str
    capabilities_sha256: str
    frozen_policy: SignaturePolicySnapshot
    page_count: int
    consent_text: str | None = None
    consent_text_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class EmployeeSubmitFacts:
    scope: ChallengeScope
    policy_sha256: str
    frozen_policy: SignaturePolicySnapshot
    page_count: int
    acceptance: ConsentAcceptance
    consent_text_sha256: str
    consent_locale: str
    key_provider: EvidenceKeyProvider


@dataclass(frozen=True, slots=True)
class TransactionalEmployeeCaptureGateway:
    schema: str
    using: str
    resolve_issue: Callable[[object, UUID, UUID], EmployeeIssueFacts]
    resolve_submit: Callable[[object, UUID], EmployeeSubmitFacts]

    def _require_boundary(self) -> None:
        if (
            self.using == "default"
            or connections[self.using].vendor != "postgresql"
            or connections[self.using].in_atomic_block
            or not callable(self.resolve_issue)
            or not callable(self.resolve_submit)
        ):
            raise SignatureLifecycleError("signature_transaction_required")

    def issue(
        self, *, actor: object, request_id: UUID, participant_id: UUID, document_sha256: str
    ) -> CaptureChallengeResponse:
        self._require_boundary()
        # Resolver must acquire the actual business lock before any signature lock.
        with transaction.atomic(using="default"):
            facts = self.resolve_issue(actor, request_id, participant_id)
            if (
                not isinstance(facts, EmployeeIssueFacts)
                or facts.request_id != request_id
                or facts.participant_id != participant_id
                or facts.document_sha256 != document_sha256
            ):
                raise SignatureLifecycleError(_ERROR)
            with transaction.atomic(using=self.using, durable=True):
                issued = issue_employee_session(
                    actor=actor,
                    tenant_id=facts.tenant_id,
                    request_id=facts.request_id,
                    revision_id=facts.revision_id,
                    participant_id=facts.participant_id,
                    document_sha256=facts.document_sha256,
                    capabilities_sha256=facts.capabilities_sha256,
                    frozen_policy=facts.frozen_policy,
                    page_count=facts.page_count,
                    schema=self.schema,
                    using=self.using,
                )
                if transaction.get_rollback(using="default") or transaction.get_rollback(
                    using=self.using
                ):
                    raise SignatureLifecycleError("signature_transaction_required")
        consent_text = facts.consent_text
        consent_sha256 = facts.consent_text_sha256
        consent_version: str | None = None
        if consent_text is not None or consent_sha256 is not None:
            if (
                not isinstance(consent_text, str)
                or not consent_text.strip()
                or not isinstance(consent_sha256, str)
                or not compare_digest(
                    sha256(consent_text.encode("utf-8")).hexdigest(), consent_sha256
                )
            ):
                raise SignatureLifecycleError("signature_consent_required")
            consent_version = facts.frozen_policy.consent_version
        return CaptureChallengeResponse(
            issued.scope.session_id,
            issued.scope.document_sha256,
            issued.token,
            consent_text=consent_text,
            consent_version=consent_version,
            consent_sha256=consent_sha256,
        )

    def submit(
        self,
        *,
        actor: object,
        session_id: UUID,
        body: bytes,
        token: str,
        idempotency_key: UUID,
        consent_sha256: str,
    ) -> UUID:
        self._require_boundary()
        with transaction.atomic(using="default"):
            facts = self.resolve_submit(actor, session_id)
            if (
                not isinstance(facts, EmployeeSubmitFacts)
                or not isinstance(facts.scope, ChallengeScope)
                or facts.scope.session_id != session_id
            ):
                raise SignatureLifecycleError(_ERROR)
            if consent_sha256 != facts.consent_text_sha256:
                raise SignatureLifecycleError("signature_consent_required")
            # The resolver retrieves the original server-recorded consent, including
            # its timestamp, for retry; it must never invent consent from ink.
            with transaction.atomic(using=self.using, durable=True):
                reference = stage_employee_visual_record(
                    actor=actor,
                    body=body,
                    expected_scope=facts.scope,
                    expected_policy_sha256=facts.policy_sha256,
                    token=token,
                    idempotency_key=idempotency_key,
                    frozen_policy=facts.frozen_policy,
                    page_count=facts.page_count,
                    acceptance=facts.acceptance,
                    consent_text_sha256=facts.consent_text_sha256,
                    consent_locale=facts.consent_locale,
                    key_provider=facts.key_provider,
                    schema=self.schema,
                    using=self.using,
                )
                if transaction.get_rollback(using="default") or transaction.get_rollback(
                    using=self.using
                ):
                    raise SignatureLifecycleError("signature_transaction_required")
        return reference.evidence_id

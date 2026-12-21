"""SaaS extensibility protocols for TitanSign (LOT J — single-tenant Ergon active).

Decouples tenant resolution, signature policy resolution, consent catalog resolution,
webhooks, and quota governance behind narrow Protocols without activating multi-tenant
commercial SaaS features (`TS-028/030/031` remain hard-locked OFF via `is_saas_enabled()`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from django.conf import settings

from apps.signatures.config import is_pades_seal_enabled, is_pades_seal_required, is_saas_enabled
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot


@dataclass(frozen=True, slots=True)
class TenantSealPolicy:
    """Per-tenant cryptographic PDF sealing requirement (distinct from legal QES claims)."""

    pades_seal_enabled: bool
    pades_seal_required: bool
    tsa_required: bool = False
    profile_key: str = "default"


@dataclass(frozen=True, slots=True)
class TenantBrandingProfile:
    """Configurable tenant branding hooks for invitations & PDF footers (no ERP coupling)."""

    tenant_id: UUID
    display_name: str
    locale: str = "fr-MG"


class TenantResolver(Protocol):
    def resolve_tenant_id(self, *, actor: object | None = None) -> UUID: ...


class SignaturePolicyResolver(Protocol):
    def resolve_policies(
        self, *, tenant_id: UUID
    ) -> Mapping[tuple[UUID, str, str], SignaturePolicySnapshot]: ...

    def resolve_seal_policy(
        self, *, tenant_id: UUID, activity: str, template_key: str
    ) -> TenantSealPolicy: ...


class ConsentCatalogResolver(Protocol):
    def resolve_consent_text(
        self, *, tenant_id: UUID, role: str, version: str, locale: str = "fr-MG"
    ) -> tuple[str, str]: ...


class WebhookDispatcherProtocol(Protocol):
    def dispatch_event(
        self, *, tenant_id: UUID, event_type: str, payload: Mapping[str, object]
    ) -> bool: ...


class TenantQuotaPolicyProtocol(Protocol):
    def check_quota(self, *, tenant_id: UUID, operation: str) -> None: ...


class SingleTenantErgonResolver:
    """Active pilot resolver bound strictly to `settings.TITANSIGN_SINGLE_TENANT_ID`."""

    def resolve_tenant_id(self, *, actor: object | None = None) -> UUID:
        raw = getattr(settings, "TITANSIGN_SINGLE_TENANT_ID", "")
        try:
            parsed = UUID(raw) if isinstance(raw, str) else raw
        except ValueError:
            raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable") from None
        if not isinstance(parsed, UUID) or not parsed.int:
            raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable")
        return parsed


class ErgonStaticPolicyResolver:
    """Default Ergon single-tenant policy resolver delegating to canonical ERP templates."""

    def resolve_policies(
        self, *, tenant_id: UUID
    ) -> Mapping[tuple[UUID, str, str], SignaturePolicySnapshot]:
        from apps.signatures.erp_runtime_gateway import build_default_erp_policies

        return build_default_erp_policies(tenant_id)

    def resolve_seal_policy(
        self, *, tenant_id: UUID, activity: str, template_key: str
    ) -> TenantSealPolicy:
        return TenantSealPolicy(
            pades_seal_enabled=is_pades_seal_enabled(),
            pades_seal_required=is_pades_seal_required(),
            tsa_required=False,
            profile_key="default",
        )


class DisabledWebhookDispatcher:
    """No-op fail-closed webhook dispatcher while TS-028/030/031 SaaS remains OFF."""

    def dispatch_event(
        self, *, tenant_id: UUID, event_type: str, payload: Mapping[str, object]
    ) -> bool:
        if is_saas_enabled():
            raise SignatureLifecycleError("signature_saas_webhook_not_configured")
        return False


class SingleTenantPilotQuotaPolicy:
    """Pilot quota hook: enforces tenant UUID validity without commercial SaaS metering."""

    def check_quota(self, *, tenant_id: UUID, operation: str) -> None:
        if not isinstance(tenant_id, UUID) or not tenant_id.int or not operation:
            raise SignatureLifecycleError("signature_invalid_request")

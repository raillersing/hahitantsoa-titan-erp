"""Provisional TS-021 provider selection; no adapter loading or license activation.

Only trusted server-resolved policy, tenant configuration, health and entitlement
facts may be supplied. This is a decision contract, not authorization, a quota
reservation, verification of a vendor license, or a production marketplace.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

from apps.signatures.policies import (
    SignaturePolicyError,
    SignatureRoleRule,
    require_signature_method,
)


class ProviderSelectionError(ValueError):
    """The explicit selection is unavailable or not entitled."""


@dataclass(frozen=True, slots=True)
class ProviderDefinition:
    key: str
    method: str
    external: bool


# Proposed internal identifiers, not claims of implemented vendor capability.
PROVIDERS = MappingProxyType(
    {
        "native_web": ProviderDefinition("native_web", "native", False),
        "native_wacom_stu": ProviderDefinition("native_wacom_stu", "native", True),
        "wacom_commercial": ProviderDefinition("wacom_commercial", "connect", True),
        "signotec": ProviderDefinition("signotec", "connect", True),
        "docusign": ProviderDefinition("docusign", "connect", True),
        "paper_scan": ProviderDefinition("paper_scan", "paper_scan", False),
    }
)


@dataclass(frozen=True, slots=True)
class ProviderFacts:
    tenant_id: UUID
    provider: str
    configuration_version: int
    enabled: bool
    adapter_qualified: bool
    entitlement_active: bool
    license_verified: bool
    healthy: bool
    valid_from: datetime
    valid_until: datetime
    remaining_uses: int


@dataclass(frozen=True, slots=True)
class ProviderSelection:
    tenant_id: UUID
    provider: str
    method: str
    configuration_version: int
    capabilities_sha256: str


def require_provider_selection(
    *,
    tenant_id: UUID,
    role_rule: SignatureRoleRule,
    requested_provider: str,
    facts: ProviderFacts,
    now: datetime,
) -> ProviderSelection:
    """Fail closed with no fallback or mutation.

    Health/qualification/license flags are assertions from trusted services,
    not vendor tests. The caller must authenticate the tenant, validate the
    frozen policy and atomically reserve quota before creating a session.
    """
    error = "signature_provider_not_entitled"
    if (
        not isinstance(tenant_id, UUID)
        or not tenant_id.int
        or not isinstance(requested_provider, str)
        or not isinstance(facts, ProviderFacts)
        or facts.tenant_id != tenant_id
        or facts.provider != requested_provider
        or not isinstance(role_rule, SignatureRoleRule)
        or type(role_rule.allowed_methods) is not frozenset
    ):
        raise ProviderSelectionError(error)
    definition = PROVIDERS.get(requested_provider)
    if definition is None:
        raise ProviderSelectionError(error)
    if (
        type(facts.configuration_version) is not int
        or not 0 < facts.configuration_version < 2**63
        or type(facts.remaining_uses) is not int
        or not 0 < facts.remaining_uses < 2**63
        or any(
            flag is not True
            for flag in (
                facts.enabled,
                facts.adapter_qualified,
                facts.entitlement_active,
                facts.healthy,
            )
        )
        or (definition.external and facts.license_verified is not True)
    ):
        raise ProviderSelectionError(error)
    try:
        times = (facts.valid_from, now, facts.valid_until)
        if any(not isinstance(t, datetime) or t.utcoffset() is None for t in times):
            raise ProviderSelectionError(error)
        start, instant, end = (t.astimezone(UTC) for t in times)
    except (OverflowError, ValueError) as exc:
        raise ProviderSelectionError(error) from exc
    if not start <= instant < end:
        raise ProviderSelectionError(error)
    try:
        method = require_signature_method(
            role_rule,
            requested_method=definition.method,
            available_methods=frozenset({definition.method}),
        )
    except SignaturePolicyError as exc:
        raise ProviderSelectionError(error) from exc
    # Candidate binding only: no runtime capabilities or secret configuration.
    payload = [
        "titansign-provider-selection-v1",
        str(tenant_id),
        definition.key,
        method,
        facts.configuration_version,
        start.isoformat(timespec="microseconds"),
        end.isoformat(timespec="microseconds"),
    ]
    digest = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("ascii"))
    return ProviderSelection(
        tenant_id=tenant_id,
        provider=definition.key,
        method=method,
        configuration_version=facts.configuration_version,
        capabilities_sha256=digest.hexdigest(),
    )

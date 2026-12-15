"""TS-021 capture manifest and session binding; no provider activation.

All configuration, qualification and entitlement facts originate on the server.
No SDK, secrets, network, dynamic plugin loading or automatic fallback. This
candidate covers capture only, not verification, remote signing or trust.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from hmac import compare_digest
from types import MappingProxyType
from uuid import UUID

from apps.signatures.policies import SignatureRoleRule
from apps.signatures.provider_registry import (
    PROVIDERS,
    ProviderFacts,
    ProviderSelection,
    ProviderSelectionError,
    require_provider_selection,
)

_ERROR = "signature_provider_capabilities_invalid"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Candidate internal proof formats, not assertions of real vendor capabilities.
_CAPTURE_FORMATS = MappingProxyType(
    {
        "native_web": "visual_geometry_v1",
        "native_wacom_stu": "visual_geometry_v1",
        "wacom_commercial": "provider_original_v1",
        "signotec": "provider_original_v1",
        "docusign": "provider_original_v1",
        "paper_scan": "reviewed_scan_v1",
    }
)


@dataclass(frozen=True, slots=True)
class CaptureManifest:
    """Trusted configuration and qualification references, never SDK secrets.

    The build digest must identify the deployed adapter. The configuration
    digest must cover the approved non-secret configuration (including the
    immutable account/credential reference versions, NOT secret values).
    The qualification digest refers to approved evidence for this exact build
    and configuration. The runtime resolver must establish these facts.
    """

    tenant_id: UUID
    provider: str
    configuration_version: int
    adapter_version: str
    adapter_build_sha256: str = field(repr=False)
    configuration_sha256: str = field(repr=False)
    qualification_sha256: str = field(repr=False)
    evidence_format: str
    license_mode: str
    offline: bool = False
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class EffectiveCapture:
    selection: ProviderSelection = field(repr=False)
    manifest: CaptureManifest = field(repr=False)
    capabilities_sha256: str


@dataclass(frozen=True, slots=True)
class PublicCaptureOption:
    """Safe projection of an already authorized capture choice, not a public API."""

    provider: str
    method: str
    evidence_format: str
    offline: bool


def _validate_manifest(manifest: CaptureManifest, selection: ProviderSelection) -> None:
    if type(manifest) is not CaptureManifest or type(selection) is not ProviderSelection:
        raise ProviderSelectionError(_ERROR)
    if type(selection.provider) is not str:
        raise ProviderSelectionError(_ERROR)
    definition = PROVIDERS.get(selection.provider)
    if (
        definition is None
        or selection.method != definition.method
        or type(selection.tenant_id) is not UUID
        or not selection.tenant_id.int
        or type(selection.configuration_version) is not int
        or not 0 < selection.configuration_version < 2**63
        or type(manifest.provider) is not str
        or type(manifest.evidence_format) is not str
        or type(manifest.license_mode) is not str
        or type(manifest.schema_version) is not int
        or manifest.schema_version != 1
        or type(manifest.tenant_id) is not UUID
        or manifest.tenant_id != selection.tenant_id
        or manifest.provider != selection.provider
        or type(manifest.configuration_version) is not int
        or manifest.configuration_version != selection.configuration_version
        or not isinstance(manifest.adapter_version, str)
        or not _VERSION.fullmatch(manifest.adapter_version)
        or manifest.evidence_format != _CAPTURE_FORMATS.get(selection.provider)
        or manifest.license_mode != ("external" if definition.external else "internal")
        or manifest.offline is not False
        or any(
            type(value) is not str or not _DIGEST.fullmatch(value)
            for value in (
                manifest.adapter_build_sha256,
                manifest.configuration_sha256,
                manifest.qualification_sha256,
                selection.selection_sha256,
            )
        )
    ):
        raise ProviderSelectionError(_ERROR)


def resolve_effective_capture(
    *,
    tenant_id: UUID,
    role_rule: SignatureRoleRule,
    requested_provider: str,
    facts: ProviderFacts,
    manifest: CaptureManifest,
    now: datetime,
) -> EffectiveCapture:
    """Bind a qualified manifest to an explicit current registry selection.

    Use the resulting digest as a candidate ChallengeScope.capabilities_sha256.
    Issuance must still authorize the actor, lock the session and reserve quota.
    The digest proves consistency of trusted input, not vendor authenticity,
    actual hardware capability, legal consent, or availability of a real SDK.
    Offline remains explicitly disabled pending TS-025.
    """
    selection = require_provider_selection(
        tenant_id=tenant_id,
        role_rule=role_rule,
        requested_provider=requested_provider,
        facts=facts,
        now=now,
    )
    _validate_manifest(manifest, selection)
    payload = [
        "titansign-capture-capabilities-v1",
        selection.selection_sha256,
        str(selection.tenant_id),
        selection.provider,
        selection.method,
        manifest.schema_version,
        manifest.configuration_version,
        manifest.adapter_version,
        manifest.adapter_build_sha256,
        manifest.configuration_sha256,
        manifest.qualification_sha256,
        manifest.evidence_format,
        manifest.license_mode,
        manifest.offline,
    ]
    digest = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("ascii"))
    return EffectiveCapture(selection, manifest, digest.hexdigest())


def require_issued_capture(
    *,
    expected_capabilities_sha256: str,
    tenant_id: UUID,
    role_rule: SignatureRoleRule,
    requested_provider: str,
    facts: ProviderFacts,
    manifest: CaptureManifest,
    now: datetime,
) -> EffectiveCapture:
    """Re-resolve server facts and reject drift; never silently switch methods.

    Caller must supply the digest from the actual persisted session, recheck
    authorization/consent and atomically enforce session expiry and consumption.
    Entitlement facts must account for the operation's own reservation.
    """
    if type(expected_capabilities_sha256) is not str or not _DIGEST.fullmatch(
        expected_capabilities_sha256
    ):
        raise ProviderSelectionError(_ERROR)
    current = resolve_effective_capture(
        tenant_id=tenant_id,
        role_rule=role_rule,
        requested_provider=requested_provider,
        facts=facts,
        manifest=manifest,
        now=now,
    )
    if not compare_digest(current.capabilities_sha256, expected_capabilities_sha256):
        raise ProviderSelectionError("signature_provider_capabilities_changed")
    return current


def public_capture_option(capture: EffectiveCapture) -> PublicCaptureOption:
    """Project a trusted resolved choice; never serialize manifest/configuration."""
    if type(capture) is not EffectiveCapture:
        raise ProviderSelectionError(_ERROR)
    _validate_manifest(capture.manifest, capture.selection)
    return PublicCaptureOption(
        capture.selection.provider,
        capture.selection.method,
        capture.manifest.evidence_format,
        capture.manifest.offline,
    )

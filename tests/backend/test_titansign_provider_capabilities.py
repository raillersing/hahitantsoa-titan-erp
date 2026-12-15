"""Synthetic TS-021 capture manifest tests, no licensed providers or real ink."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from apps.signatures.policies import SignatureRoleRule
from apps.signatures.provider_capabilities import (
    CaptureManifest,
    public_capture_option,
    require_issued_capture,
    resolve_effective_capture,
)
from apps.signatures.provider_registry import ProviderFacts, ProviderSelectionError


@pytest.fixture
def options():
    tenant = uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return dict(
        tenant_id=tenant,
        role_rule=SignatureRoleRule("client", frozenset({"native", "connect", "paper_scan"})),
        requested_provider="wacom_commercial",
        facts=ProviderFacts(
            tenant,
            "wacom_commercial",
            1,
            True,
            True,
            True,
            True,
            True,
            now - timedelta(days=1),
            now + timedelta(days=1),
            5,
        ),
        manifest=CaptureManifest(
            tenant,
            "wacom_commercial",
            1,
            "1.2.3",
            "a" * 64,
            "b" * 64,
            "c" * 64,
            "provider_original_v1",
            "external",
        ),
        now=now,
    )


@pytest.mark.parametrize(
    "provider,method,fmt,license_mode",
    [
        ("native_web", "native", "visual_geometry_v1", "internal"),
        ("native_wacom_stu", "native", "visual_geometry_v1", "external"),
        ("wacom_commercial", "connect", "provider_original_v1", "external"),
        ("signotec", "connect", "provider_original_v1", "external"),
        ("docusign", "connect", "provider_original_v1", "external"),
        ("paper_scan", "paper_scan", "reviewed_scan_v1", "internal"),
    ],
)
def test_exact_provider_and_safe_projection(options, provider, method, fmt, license_mode):
    options.update(
        requested_provider=provider,
        facts=replace(options["facts"], provider=provider),
        manifest=replace(
            options["manifest"], provider=provider, evidence_format=fmt, license_mode=license_mode
        ),
    )
    capture = resolve_effective_capture(**options)
    assert len(capture.capabilities_sha256) == 64
    assert (
        require_issued_capture(expected_capabilities_sha256=capture.capabilities_sha256, **options)
        == capture
    )
    assert asdict(public_capture_option(capture)) == dict(
        provider=provider, method=method, evidence_format=fmt, offline=False
    )
    assert "a" * 64 not in repr(capture)
    assert "b" * 64 not in repr(capture)
    assert "c" * 64 not in repr(capture)


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("schema_version", 2),
        ("schema_version", "1"),
        ("tenant_id", UUID(int=0)),
        ("tenant_id", "tenant"),
        ("provider", "signotec"),
        ("configuration_version", True),
        ("configuration_version", 0),
        ("configuration_version", 2),
        ("adapter_version", ""),
        ("adapter_version", "a" * 65),
        ("adapter_version", "../adapter"),
        ("adapter_version", "é"),
        ("adapter_build_sha256", "A" * 64),
        ("adapter_build_sha256", "a" * 63),
        ("adapter_build_sha256", b"a" * 64),
        ("configuration_sha256", None),
        ("qualification_sha256", "z" * 64),
        ("evidence_format", "reviewed_scan_v1"),
        ("evidence_format", "raw_biometric"),
        ("license_mode", "internal"),
        ("offline", True),
        ("offline", 0),
        ("offline", None),
    ],
)
def test_invalid_manifest(options, field, value):
    options["manifest"] = replace(options["manifest"], **{field: value})
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_invalid"):
        resolve_effective_capture(**options)


@pytest.mark.parametrize(
    "field,value",
    [
        ("adapter_version", "1.2.4"),
        ("adapter_build_sha256", "d" * 64),
        ("configuration_sha256", "e" * 64),
        ("qualification_sha256", "f" * 64),
    ],
)
def test_valid_manifest_drift_refused(options, field, value):
    original = resolve_effective_capture(**options)
    options["manifest"] = replace(options["manifest"], **{field: value})
    assert resolve_effective_capture(**options).capabilities_sha256 != original.capabilities_sha256
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_changed"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


def test_configuration_version_drift(options):
    original = resolve_effective_capture(**options)
    options["manifest"] = replace(options["manifest"], configuration_version=2)
    options["facts"] = replace(options["facts"], configuration_version=2)
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_changed"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


@pytest.mark.parametrize(
    "field,value",
    [
        ("enabled", False),
        ("adapter_qualified", False),
        ("entitlement_active", False),
        ("license_verified", False),
        ("healthy", False),
        ("remaining_uses", 0),
        ("remaining_uses", True),
        ("provider", "signotec"),
        ("tenant_id", UUID(int=0)),
    ],
)
def test_entitlement_rechecked(options, field, value):
    original = resolve_effective_capture(**options)
    options["facts"] = replace(options["facts"], **{field: value})
    with pytest.raises(ProviderSelectionError, match="signature_provider_not_entitled"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


def test_cross_tenant_same_configuration_rejected(options):
    original = resolve_effective_capture(**options)
    tenant = uuid4()
    options.update(
        tenant_id=tenant,
        facts=replace(options["facts"], tenant_id=tenant),
        manifest=replace(options["manifest"], tenant_id=tenant),
    )
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_changed"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


def test_no_fallback_even_when_native_permitted(options):
    original = resolve_effective_capture(**options)
    options.update(
        requested_provider="native_web",
        facts=replace(options["facts"], provider="native_web"),
        manifest=replace(
            options["manifest"],
            provider="native_web",
            license_mode="internal",
            evidence_format="visual_geometry_v1",
        ),
    )
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_changed"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


def test_policy_restriction(options):
    options["role_rule"] = SignatureRoleRule("client", frozenset({"native"}))
    with pytest.raises(ProviderSelectionError, match="signature_provider_not_entitled"):
        resolve_effective_capture(**options)


@pytest.mark.parametrize("digest", [None, "", "a" * 63, "A" * 64, b"a" * 64, True])
def test_invalid_issued_digest(options, digest):
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_invalid"):
        require_issued_capture(expected_capabilities_sha256=digest, **options)


def test_exclusive_expiry(options):
    original = resolve_effective_capture(**options)
    options["now"] = options["facts"].valid_until
    with pytest.raises(ProviderSelectionError, match="signature_provider_not_entitled"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


def test_equivalent_utc_instants_and_positive_quota_do_not_change_digest(options):
    original = resolve_effective_capture(**options)
    offset = timezone(timedelta(hours=3))
    facts = options["facts"]
    options.update(
        now=options["now"].astimezone(offset),
        facts=replace(
            facts,
            valid_from=facts.valid_from.astimezone(offset),
            valid_until=facts.valid_until.astimezone(offset),
            remaining_uses=4,
        ),
    )
    assert resolve_effective_capture(**options) == replace(original, selection=original.selection)


def test_entitlement_period_change_invalidates_digest(options):
    original = resolve_effective_capture(**options)
    options["facts"] = replace(
        options["facts"], valid_until=options["facts"].valid_until + timedelta(days=1)
    )
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_changed"):
        require_issued_capture(expected_capabilities_sha256=original.capabilities_sha256, **options)


@pytest.mark.parametrize(
    "field,value", [("method", "connect-other"), ("provider", []), ("configuration_version", True)]
)
def test_public_projection_rejects_malformed_selection(options, field, value):
    capture = resolve_effective_capture(**options)
    with pytest.raises(ProviderSelectionError, match="signature_provider_capabilities_invalid"):
        public_capture_option(
            replace(capture, selection=replace(capture.selection, **{field: value}))
        )

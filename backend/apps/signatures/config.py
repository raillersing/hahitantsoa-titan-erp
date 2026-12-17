"""Fail-closed runtime feature flags for TitanSign (OFF by default).

Non-qualified hardware, live external providers, experimental biometrics
(TS-026/027), and SaaS capabilities (TS-028/030/031) are hard-locked OFF.
"""

from __future__ import annotations

from django.conf import settings


def is_titansign_enabled() -> bool:
    return getattr(settings, "TITANSIGN_ENABLED", False) is True


def is_employee_capture_enabled() -> bool:
    return is_titansign_enabled() and (
        getattr(settings, "TITANSIGN_EMPLOYEE_CAPTURE_ENABLED", False) is True
    )


def is_paper_scan_enabled() -> bool:
    return is_titansign_enabled() and (
        getattr(settings, "TITANSIGN_PAPER_SCAN_ENABLED", False) is True
    )


def is_pades_seal_enabled() -> bool:
    return is_titansign_enabled() and (
        getattr(settings, "TITANSIGN_PADES_SEAL_ENABLED", False) is True
    )


def is_pades_seal_required() -> bool:
    return is_titansign_enabled() and (
        getattr(settings, "TITANSIGN_PADES_SEAL_REQUIRED", False) is True
    )


def is_pades_test_pki() -> bool:
    return getattr(settings, "TITANSIGN_PADES_IS_TEST_PKI", True) is not False


def is_remote_signing_enabled() -> bool:
    """Isolated remote client signing (strictly OFF by default; simulated OTP only)."""
    return is_titansign_enabled() and (
        getattr(settings, "TITANSIGN_REMOTE_SIGNING_ENABLED", False) is True
    )


def is_physical_wacom_enabled() -> bool:
    """Hard-locked OFF until physical Wacom hardware & licence are qualified."""
    return False


def is_external_provider_enabled() -> bool:
    """Hard-locked OFF until external providers (DocuSign/Yousign) are qualified."""
    return False


def is_experimental_biometrics_enabled() -> bool:
    """Hard-locked OFF (TS-026/027 policy restriction)."""
    return False


def is_saas_enabled() -> bool:
    """Hard-locked OFF (TS-028/030/031 policy restriction)."""
    return False


def titansign_runtime_flags() -> dict[str, bool]:
    """Return read-only runtime capability flags for authenticated diagnostics."""
    from apps.signatures.remote.reception_gate import reception_ready

    return {
        "titansign_enabled": is_titansign_enabled(),
        "employee_capture_enabled": is_employee_capture_enabled(),
        "paper_scan_enabled": is_paper_scan_enabled(),
        "pades_seal_enabled": is_pades_seal_enabled(),
        "pades_seal_required": is_pades_seal_required(),
        "pades_is_test_pki": is_pades_test_pki(),
        "remote_signing_enabled": reception_ready(),
        "physical_wacom_enabled": is_physical_wacom_enabled(),
        "external_provider_enabled": is_external_provider_enabled(),
        "experimental_biometrics_enabled": is_experimental_biometrics_enabled(),
        "saas_enabled": is_saas_enabled(),
    }

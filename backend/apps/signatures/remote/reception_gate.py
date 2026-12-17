"""Fail-closed gate for isolated remote reception; never authorizes live delivery."""

from __future__ import annotations

import re
from inspect import signature
from ipaddress import ip_address
from urllib.parse import urlsplit


def validated_https_origin(value: object) -> str:
    if (
        type(value) is not str
        or not value
        or len(value) > 512
        or any(ord(c) <= 32 or ord(c) >= 127 for c in value)
        or "\\" in value
    ):
        raise ValueError("signature_remote_origin_invalid")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
            or "%" in parsed.netloc
            or parsed.port == 0
            or parsed.netloc.endswith(":")
        ):
            raise ValueError("signature_remote_origin_invalid")
    except ValueError:
        raise ValueError("signature_remote_origin_invalid") from None
    host = parsed.hostname
    try:
        ip_address(host)
    except ValueError:
        if len(host) > 253 or any(
            not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in host.split(".")
        ):
            raise ValueError("signature_remote_origin_invalid") from None
    host = f"[{host}]" if ":" in host else host
    return f"https://{host}" + (f":{parsed.port}" if parsed.port not in (None, 443) else "")


def isolated_reception_configured(settings: object) -> bool:
    # This is exclusively the isolated simulated OTP mode, not client production.
    if getattr(settings, "TITANSIGN_PRIVATE_COLLECTIVE_UAT", False) is not True:
        return False
    if any(
        getattr(settings, key, False) is not True
        for key in (
            "TITANSIGN_ENABLED",
            "TITANSIGN_REMOTE_SIGNING_ENABLED",
            "TITANSIGN_REMOTE_ISOLATED_RECEPTION",
            "TITANSIGN_REMOTE_SIMULATED_OTP_ECHO",
            "TITANSIGN_REMOTE_RECEPTION_QUALIFIED",
        )
    ):
        return False
    try:
        validated_https_origin(getattr(settings, "TITANSIGN_REMOTE_PUBLIC_ORIGIN", ""))
    except ValueError:
        return False
    key = getattr(settings, "TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY", "")
    return type(key) in (str, bytes) and 32 <= len(key) <= 64 and len(set(key)) >= 16


def post_otp_contract_present(service: object) -> bool:
    """Structural prerequisite only; NOT evidence that the post-OTP code is secure."""
    try:
        return all(
            (param := signature(getattr(service, name)).parameters.get("remote_session"))
            is not None
            and param.default is param.empty
            for name in (
                "preview_remote_original_pdf",
                "redeem_and_sign_remote",
                "download_remote_final_pdf",
            )
        )
    except AttributeError, TypeError, ValueError:
        return False


def reception_ready() -> bool:
    from django.conf import settings

    if not isolated_reception_configured(settings):
        return False
    from apps.signatures.remote import service

    return post_otp_contract_present(service)

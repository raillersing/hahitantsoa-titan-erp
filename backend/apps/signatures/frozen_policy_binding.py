"""Candidate TS-006 canonical policy binding, not a policy repository.

The trusted server supplies the persisted snapshot and actual PDF page count.
A new versioned digest format must be adopted explicitly by the request issuer;
existing opaque digests must never be silently migrated or reinterpreted.
"""

import hashlib
import json
import re
from hmac import compare_digest

from apps.signatures.fields import SignatureField, SignatureFieldError
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import (
    SignaturePolicyError,
    SignaturePolicySnapshot,
    SignatureRoleRule,
    require_signature_method,
    validate_policy_snapshot,
)

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_policy_not_satisfied"


def canonical_frozen_policy(policy: SignaturePolicySnapshot, *, page_count: int) -> str:
    """Encode the versioned payload used by the existing digest."""
    if not isinstance(policy, SignaturePolicySnapshot):
        raise SignatureLifecycleError(_ERROR)
    try:
        validate_policy_snapshot(policy, page_count=page_count)
    except SignaturePolicyError:
        raise SignatureLifecycleError(_ERROR) from None
    except SignatureFieldError:
        raise SignatureLifecycleError(_ERROR) from None
    identifiers = [policy.policy_key, policy.consent_version]
    for rule in policy.ordered_roles:
        identifiers.append(rule.role)
        identifiers.extend(rule.allowed_methods)
    if (
        len(policy.ordered_roles) > 32
        or len(policy.fields) > 256
        or any(not _IDENTIFIER.fullmatch(value) for value in identifiers)
        or policy.version >= 2**63
        or policy.ttl_seconds >= 2**63
        or page_count >= 2**31
    ):
        raise SignatureLifecycleError(_ERROR)
    payload = [
        "titansign-frozen-policy-v1",
        policy.policy_key,
        policy.version,
        policy.consent_version,
        policy.ttl_seconds,
        page_count,
        [[rule.role, sorted(rule.allowed_methods)] for rule in policy.ordered_roles],
        [
            [field.page_number, field.x, field.y, field.width, field.height, field.role]
            for field in policy.fields
        ],
    ]
    if policy.pades_seal_required:
        payload[0] = "titansign-frozen-policy-v2"
        payload.append(True)
    return json.dumps(payload, separators=(",", ":"))


def frozen_policy_digest(policy: SignaturePolicySnapshot, *, page_count: int) -> str:
    payload = canonical_frozen_policy(policy, page_count=page_count)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def decode_frozen_policy(payload: str) -> tuple[SignaturePolicySnapshot, int]:
    """Reject noncanonical, unsupported, and malformed stored representations."""
    if not isinstance(payload, str) or len(payload) > 512_000:
        raise SignatureLifecycleError(_ERROR)
    try:
        values = json.loads(payload)
        seal_required = (
            isinstance(values, list)
            and len(values) == 9
            and values[0] == "titansign-frozen-policy-v2"
            and values[8] is True
        )
        tag, key, version, consent, ttl, pages, roles, fields = (
            values[:8] if seal_required else values
        )
        if tag != (
            "titansign-frozen-policy-v2" if seal_required else "titansign-frozen-policy-v1"
        ) or not isinstance(roles, list):
            raise ValueError
        policy = SignaturePolicySnapshot(
            key,
            version,
            consent,
            ttl,
            tuple(SignatureRoleRule(role, frozenset(methods)) for role, methods in roles),
            tuple(SignatureField(*field) for field in fields),
            pades_seal_required=seal_required,
        )
        if canonical_frozen_policy(policy, page_count=pages) != payload:
            raise ValueError
    except ValueError, TypeError, RecursionError:
        raise SignatureLifecycleError(_ERROR) from None
    return policy, pages


def require_frozen_policy(
    policy: SignaturePolicySnapshot, *, page_count: int, expected_sha256: str
) -> tuple[str, ...]:
    if (
        not isinstance(expected_sha256, str)
        or not _DIGEST.fullmatch(expected_sha256)
        or not compare_digest(frozen_policy_digest(policy, page_count=page_count), expected_sha256)
    ):
        raise SignatureLifecycleError(_ERROR)
    return tuple(rule.role for rule in policy.ordered_roles)


def require_native_role(policy: SignaturePolicySnapshot, *, role: str) -> None:
    """Call only after validating the exact frozen policy; no provider fallback."""
    for rule in policy.ordered_roles:
        if rule.role == role:
            try:
                require_signature_method(
                    rule, requested_method="native", available_methods=frozenset({"native"})
                )
            except SignaturePolicyError:
                raise SignatureLifecycleError("signature_provider_not_entitled") from None
            return
    raise SignatureLifecycleError(_ERROR)

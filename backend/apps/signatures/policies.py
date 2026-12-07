"""Provisional signature-policy snapshot validation (TS-006).

The server must supply the policy, capabilities and document metadata.
A policy snapshot is not a signature authorization, an entitlement, or evidence.
"""

from dataclasses import dataclass

from apps.signatures.fields import SignatureField, validate_signature_field


class SignaturePolicyError(ValueError):
    """The proposed policy or requested method is not admissible."""


@dataclass(frozen=True, slots=True)
class SignatureRoleRule:
    role: str
    allowed_methods: frozenset[str]


@dataclass(frozen=True, slots=True)
class SignaturePolicySnapshot:
    policy_key: str
    version: int
    consent_version: str
    ttl_seconds: int
    ordered_roles: tuple[SignatureRoleRule, ...]
    fields: tuple[SignatureField, ...]


def _valid_identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def validate_policy_snapshot(
    policy: SignaturePolicySnapshot, *, page_count: int
) -> SignaturePolicySnapshot:
    """Check a frozen candidate policy against the exact document page count."""
    if not isinstance(policy, SignaturePolicySnapshot) or not _valid_identifier(policy.policy_key):
        raise SignaturePolicyError("Invalid policy key.")
    if type(policy.version) is not int or policy.version < 1:
        raise SignaturePolicyError("Invalid policy version.")
    if not _valid_identifier(policy.consent_version):
        raise SignaturePolicyError("Consent version required.")
    if type(policy.ttl_seconds) is not int or policy.ttl_seconds < 1:
        raise SignaturePolicyError("Invalid policy lifetime.")
    if type(policy.ordered_roles) is not tuple or not policy.ordered_roles:
        raise SignaturePolicyError("Ordered roles required.")
    if type(policy.fields) is not tuple or not policy.fields:
        raise SignaturePolicyError("Signature fields required.")

    roles: set[str] = set()
    for rule in policy.ordered_roles:
        if not isinstance(rule, SignatureRoleRule) or not _valid_identifier(rule.role):
            raise SignaturePolicyError("Invalid signature role.")
        if rule.role in roles:
            raise SignaturePolicyError("Duplicate signature role.")
        if type(rule.allowed_methods) is not frozenset or not rule.allowed_methods:
            raise SignaturePolicyError("Explicit signature methods required.")
        if any(not _valid_identifier(method) for method in rule.allowed_methods):
            raise SignaturePolicyError("Invalid signature method.")
        roles.add(rule.role)

    allowed_roles = frozenset(roles)
    covered_roles: set[str] = set()
    for field in policy.fields:
        if not isinstance(field, SignatureField):
            raise SignaturePolicyError("Invalid signature field.")
        validate_signature_field(field, page_count=page_count, allowed_roles=allowed_roles)
        covered_roles.add(field.role)

    if covered_roles != roles:
        raise SignaturePolicyError("Every required role needs a signature field.")

    return policy


def require_same_policy(
    *, frozen: SignaturePolicySnapshot, candidate: SignaturePolicySnapshot
) -> None:
    """Reject substitutions, including altered content under the same version."""
    if (
        not isinstance(frozen, SignaturePolicySnapshot)
        or not isinstance(candidate, SignaturePolicySnapshot)
        or frozen != candidate
    ):
        raise SignaturePolicyError("Signature policy changed.")


def require_signature_method(
    rule: SignatureRoleRule, *, requested_method: str, available_methods: frozenset[str]
) -> str:
    """Require an explicitly chosen, allowed and available method; never fallback."""
    if (
        not isinstance(rule, SignatureRoleRule)
        or not _valid_identifier(rule.role)
        or type(rule.allowed_methods) is not frozenset
        or type(available_methods) is not frozenset
        or any(not _valid_identifier(method) for method in rule.allowed_methods)
        or any(not _valid_identifier(method) for method in available_methods)
        or not _valid_identifier(requested_method)
        or requested_method not in rule.allowed_methods
        or requested_method not in available_methods
    ):
        raise SignaturePolicyError("Signature method not available or permitted.")
    return requested_method

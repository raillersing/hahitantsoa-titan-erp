"""Validate proposed signature placement against server-owned document metadata.

Coordinates use integer millionths of the displayed page, origin top left.
A renderer must separately handle the actual page box and rotation.
This module does not authorize a signer, parse a PDF, or persist a policy.
"""

from dataclasses import dataclass

PAGE_SCALE = 1_000_000


class SignatureFieldError(ValueError):
    """The proposed field does not satisfy the placement contract."""


@dataclass(frozen=True, slots=True)
class SignatureField:
    page_number: int
    x: int
    y: int
    width: int
    height: int
    role: str


def validate_signature_field(
    field: SignatureField,
    *,
    page_count: int,
    allowed_roles: frozenset[str],
) -> SignatureField:
    """Validate a one-based page and normalized rectangle without rounding."""
    if type(page_count) is not int or page_count < 1:
        raise SignatureFieldError("Invalid document page count.")

    if type(field.page_number) is not int or not 1 <= field.page_number <= page_count:
        raise SignatureFieldError("Signature page outside document.")

    values = (field.x, field.y, field.width, field.height)
    if any(type(value) is not int for value in values):
        raise SignatureFieldError("Coordinates must be integers.")

    if field.x < 0 or field.y < 0 or field.width <= 0 or field.height <= 0:
        raise SignatureFieldError("Invalid signature rectangle.")

    if field.x + field.width > PAGE_SCALE or field.y + field.height > PAGE_SCALE:
        raise SignatureFieldError("Signature rectangle outside page.")

    if not isinstance(field.role, str) or not field.role or field.role not in allowed_roles:
        raise SignatureFieldError("Signature role not permitted.")

    return field

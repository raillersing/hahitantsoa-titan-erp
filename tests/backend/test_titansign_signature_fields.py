from dataclasses import FrozenInstanceError, replace

import pytest

from apps.signatures.fields import (
    PAGE_SCALE,
    SignatureField,
    SignatureFieldError,
    validate_signature_field,
)


@pytest.fixture
def field():
    return SignatureField(
        page_number=2,
        x=100_000,
        y=200_000,
        width=300_000,
        height=100_000,
        role="customer",
    )


def validate(field, *, page_count=2):
    return validate_signature_field(
        field,
        page_count=page_count,
        allowed_roles=frozenset({"customer", "employee"}),
    )


def test_valid_field_is_returned_unchanged(field):
    assert validate(field) is field
    with pytest.raises(FrozenInstanceError):
        field.x = 0


def test_exact_page_boundary_is_accepted(field):
    edge = replace(field, x=PAGE_SCALE - field.width, y=PAGE_SCALE - field.height)
    assert validate(edge) == edge


@pytest.mark.parametrize("page_count", [0, -1, True, 2.5])
def test_invalid_document_page_count(field, page_count):
    with pytest.raises(SignatureFieldError, match="Invalid document page count"):
        validate(field, page_count=page_count)


@pytest.mark.parametrize("page_number", [0, -1, 3, True, 1.5])
def test_invalid_page_is_rejected(field, page_number):
    changed = replace(field, page_number=page_number)
    with pytest.raises(SignatureFieldError, match="outside document"):
        validate(changed)


@pytest.mark.parametrize(
    "changes",
    [
        {"x": True},
        {"y": float("nan")},
        {"width": float("inf")},
        {"height": "100"},
    ],
)
def test_non_integer_coordinates_are_rejected(field, changes):
    changed = replace(field, **changes)
    with pytest.raises(SignatureFieldError, match="Coordinates must be integers"):
        validate(changed)


@pytest.mark.parametrize(
    "changes",
    [
        {"x": -1},
        {"y": -1},
        {"width": 0},
        {"height": -1},
    ],
)
def test_invalid_rectangle_is_rejected(field, changes):
    changed = replace(field, **changes)
    with pytest.raises(SignatureFieldError, match="Invalid signature rectangle"):
        validate(changed)


@pytest.mark.parametrize(
    "changes",
    [
        {"x": PAGE_SCALE},
        {"y": PAGE_SCALE},
        {"width": PAGE_SCALE + 1},
        {"height": PAGE_SCALE + 1},
    ],
)
def test_out_of_page_rectangle_is_rejected(field, changes):
    changed = replace(field, **changes)
    with pytest.raises(SignatureFieldError, match="outside page"):
        validate(changed)


@pytest.mark.parametrize("role", ["", "unknown", "Customer", None])
def test_unknown_role_is_rejected(field, role):
    changed = replace(field, role=role)
    with pytest.raises(SignatureFieldError, match="Signature role not permitted"):
        validate(changed)


def test_empty_policy_roles_are_rejected(field):
    with pytest.raises(SignatureFieldError, match="Signature role not permitted"):
        validate_signature_field(field, page_count=2, allowed_roles=frozenset())

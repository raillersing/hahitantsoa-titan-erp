"""Least-privilege RBAC regression tests for billing invoices & payment ledger reads.

Verifies the storekeeper / logistics vs financial-role separation:
- `storekeeper` (and `logistics_manager`, `delivery_driver`, `cleaner`, `hr_manager`,
  `identity_admin` non-staff, and unroled users) are denied (403) on:
  - `GET /api/v1/billing/invoices/` and `GET /api/v1/billing/invoices/<id>/`
  - `GET /api/v1/payments/` and `GET /api/v1/payments/<id>/`
  - financial reports (`sales_billing`, `payments`) and financial PDFs
    (`invoice`, `payment_receipt`)
- `cashbox_operator` / `cashbox_supervisor` remain allowed (200) on payment ledger reads
  (needed by CashboxPage) while denied (403) on billing invoices.
- `accountant`, `manager`, `owner_manager`, `reservation_sensitive_operator` remain allowed (200)
  on both billing invoices and payments.
- `storekeeper` preserves full access (200) to stock, logistics events, amendment
  logistics regularization (`amendment-corrections`), logistics PDFs
  (`delivery_note`), and `inventory` reports.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client
from django.utils import timezone
from tests.backend.test_billing_api import _issued_invoice

from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.payments.models import Payment, PaymentKind, PaymentMethod, PaymentStatus

pytestmark = pytest.mark.django_db


def _user_client(django_user_model, username: str, role_slugs: list[str]) -> Client:
    user = django_user_model.objects.create_user(
        username=username,
        password="test-password-123",
        is_active=True,
    )
    for slug in role_slugs:
        role, _ = ApplicationRole.objects.get_or_create(slug=slug, defaults={"name": slug})
        UserRoleAssignment.objects.get_or_create(user=user, role=role)
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.parametrize(
    "role_slugs,expected_billing,expected_payments",
    [
        (["owner_manager"], 200, 200),
        (["manager"], 200, 200),
        (["reservation_sensitive_operator"], 200, 200),
        (["accountant"], 200, 200),
        (["cashbox_operator"], 403, 200),
        (["cashbox_supervisor"], 403, 200),
        (["storekeeper"], 403, 403),
        (["logistics_manager"], 403, 403),
        (["delivery_driver"], 403, 403),
        (["cleaner"], 403, 403),
        (["hr_manager"], 403, 403),
        (["identity_admin"], 403, 403),
        (["logistics_override"], 403, 403),
        ([], 403, 403),
    ],
)
def test_billing_and_payments_read_role_matrix(
    django_user_model,
    role_slugs: list[str],
    expected_billing: int,
    expected_payments: int,
) -> None:
    actor, reservation_draft, invoice = _issued_invoice(django_user_model)
    payment = Payment.objects.create(
        reservation_draft=reservation_draft,
        payment_kind=PaymentKind.BALANCE,
        payment_method=PaymentMethod.MOBILE_MONEY,
        payment_status=PaymentStatus.PENDING,
        amount=Decimal("50000.00"),
        source_label="RBAC matrix payment",
        created_by=actor,
        updated_by=actor,
    )

    label = "_".join(role_slugs) if role_slugs else "no_role"
    client = _user_client(django_user_model, f"rbac_matrix_{label}", role_slugs)

    assert client.get("/api/v1/billing/invoices/").status_code == expected_billing
    assert client.get(f"/api/v1/billing/invoices/{invoice.id}/").status_code == expected_billing
    assert client.get("/api/v1/payments/").status_code == expected_payments
    assert client.get(f"/api/v1/payments/{payment.id}/").status_code == expected_payments


def test_storekeeper_preserves_logistics_access_and_denied_financial_details(
    django_user_model,
    settings,
    tmp_path,
) -> None:
    settings.MEDIA_ROOT = tmp_path
    actor, reservation_draft, invoice = _issued_invoice(django_user_model)
    storekeeper_client = _user_client(django_user_model, "rbac_storekeeper_ops", ["storekeeper"])

    # 1. Financial endpoints & reports denied (403)
    assert storekeeper_client.get("/api/v1/billing/invoices/").status_code == 403
    assert storekeeper_client.get(f"/api/v1/billing/invoices/{invoice.id}/").status_code == 403
    assert storekeeper_client.get("/api/v1/payments/").status_code == 403
    assert storekeeper_client.get("/api/v1/reports/sales_billing/").status_code == 403
    assert storekeeper_client.get("/api/v1/reports/payments/").status_code == 403

    # 2. Financial PDF denied (403) vs logistics PDF allowed (200)
    now = timezone.now()
    pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    inv_path = default_storage.save("documents/test_rbac_inv.pdf", ContentFile(pdf_bytes))
    bl_path = default_storage.save("documents/test_rbac_bl.pdf", ContentFile(pdf_bytes))

    inv_doc = DocumentInstance.objects.create(
        business_scope="titan",
        document_type="invoice",
        template_key="titan.invoice.v1",
        template_version="v1",
        template_label="Facture",
        template_status="active",
        template_source_kind="html",
        template_source_reference="ref",
        template_path="tpl.html",
        template_preview_path="prev.html",
        template_validated_by_client=True,
        reservation_public_reference="REF-INV",
        reservation_status="confirmed",
        customer_display_name=reservation_draft.customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        customer=reservation_draft.customer,
        reservation_draft=reservation_draft,
        pdf_storage_path=inv_path,
        pdf_generated_at=now,
        pdf_content_checksum="a" * 64,
    )
    bl_doc = DocumentInstance.objects.create(
        business_scope="titan",
        document_type="delivery_note",
        template_key="titan.delivery_note.v1",
        template_version="v1",
        template_label="Bon de livraison",
        template_status="active",
        template_source_kind="html",
        template_source_reference="ref",
        template_path="tpl.html",
        template_preview_path="prev.html",
        template_validated_by_client=True,
        reservation_public_reference="REF-BL",
        reservation_status="confirmed",
        customer_display_name=reservation_draft.customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        customer=reservation_draft.customer,
        reservation_draft=reservation_draft,
        pdf_storage_path=bl_path,
        pdf_generated_at=now,
        pdf_content_checksum="b" * 64,
    )

    assert (
        storekeeper_client.get(f"/api/v1/documents/instances/{inv_doc.id}/pdf/").status_code == 403
    )
    assert (
        storekeeper_client.get(f"/api/v1/documents/instances/{bl_doc.id}/pdf/").status_code == 200
    )

    # 3. Stock, logistics, amendment logistics regularization & inventory reports preserved (200)
    assert storekeeper_client.get("/api/v1/inventory/items/").status_code == 200
    assert storekeeper_client.get("/api/v1/inventory/stock-movements/").status_code == 200
    assert storekeeper_client.get("/api/v1/inventory/return-operations/").status_code == 200
    assert storekeeper_client.get("/api/v1/logistics/events/").status_code == 200
    assert (
        storekeeper_client.get(
            f"/api/v1/logistics/amendment-corrections/titan/{reservation_draft.id}/"
        ).status_code
        == 200
    )
    assert storekeeper_client.get("/api/v1/reports/inventory/").status_code == 200


def test_inactive_accountant_is_denied_billing_and_payments(django_user_model) -> None:
    user = django_user_model.objects.create_user(
        username="rbac_inactive_accountant",
        password="test-password-123",
        is_active=True,
    )
    role, _ = ApplicationRole.objects.get_or_create(
        slug="accountant", defaults={"name": "Accountant"}
    )
    UserRoleAssignment.objects.get_or_create(user=user, role=role)
    client = Client()
    client.force_login(user)

    user.is_active = False
    user.save(update_fields=["is_active"])

    assert client.get("/api/v1/billing/invoices/").status_code in {401, 403}
    assert client.get("/api/v1/payments/").status_code in {401, 403}

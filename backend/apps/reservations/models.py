import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.common.models import (
    AuditableModel,
    SoftDeleteModel,
    TimestampedModel,
    UUIDModel,
)
from apps.customers.models import Customer
from apps.inventory.models import InventoryItem
from apps.reservations.periods import validate_reservation_period
from apps.reservations.scope import assert_reservable_inventory_item_kind


class ReservationDraftStatus(models.TextChoices):
    DRAFT = "draft", "draft"
    CONFIRMED = "confirmed", "confirmed"
    CANCELLED = "cancelled", "cancelled"


RESERVATION_DRAFT_STATUS_VALUES = [status.value for status in ReservationDraftStatus]


def generate_reservation_draft_public_reference() -> str:
    try:
        from apps.common.sequences import generate_next_public_reference

        return generate_next_public_reference("titan")
    except Exception:
        year = timezone.now().year
        return f"T-{uuid.uuid4().hex[:4].upper()}/{year}"


class ReservationDraft(UUIDModel, TimestampedModel, SoftDeleteModel, AuditableModel):
    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,
        related_name="reservation_drafts",
    )
    public_reference = models.CharField(
        max_length=32,
        unique=True,
        default=generate_reservation_draft_public_reference,
    )
    status = models.CharField(
        max_length=32,
        choices=ReservationDraftStatus.choices,
        default=ReservationDraftStatus.DRAFT,
    )
    proforma_requested_at = models.DateTimeField(null=True, blank=True, editable=False)
    contract_signed_at = models.DateTimeField(null=True, blank=True)
    contract_signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    required_deposit_received_at = models.DateTimeField(null=True, blank=True)
    required_deposit_received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    notes = models.TextField(blank=True)
    subtotal_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    delivery_fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    discount_reason = models.TextField(blank=True)
    discount_applied_at = models.DateTimeField(null=True, blank=True)
    discount_applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    required_deposit_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0"),
    )

    class Meta:
        ordering = ["-created_at", "public_reference"]
        verbose_name = "Reservation draft"
        verbose_name_plural = "Reservation drafts"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=RESERVATION_DRAFT_STATUS_VALUES),
                name="reservation_draft_status_allowed",
            ),
            models.CheckConstraint(
                condition=models.Q(end_at__gt=models.F("start_at")),
                name="reservation_draft_end_after_start",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(subtotal_amount__gte=0)
                    & models.Q(delivery_fee__gte=0)
                    & models.Q(discount_amount__gte=0)
                    & models.Q(total_amount__gte=0)
                ),
                name="reservation_draft_commercial_amounts_nonnegative",
            ),
            models.CheckConstraint(
                condition=models.Q(required_deposit_amount__gte=0),
                name="reservation_draft_required_deposit_amount_nonnegative",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(discount_amount=0)
                        & models.Q(discount_applied_at__isnull=True)
                        & models.Q(discount_applied_by__isnull=True)
                    )
                    | (
                        models.Q(discount_amount__gt=0)
                        & models.Q(discount_applied_at__isnull=False)
                        & models.Q(discount_applied_by__isnull=False)
                    )
                ),
                name="reservation_draft_discount_attribution_complete",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(contract_signed_at__isnull=True)
                        & models.Q(contract_signed_by__isnull=True)
                    )
                    | (
                        models.Q(contract_signed_at__isnull=False)
                        & models.Q(contract_signed_by__isnull=False)
                    )
                ),
                name="reservation_draft_contract_signed_marker_complete",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(required_deposit_received_at__isnull=True)
                        & models.Q(required_deposit_received_by__isnull=True)
                    )
                    | (
                        models.Q(required_deposit_received_at__isnull=False)
                        & models.Q(required_deposit_received_by__isnull=False)
                    )
                ),
                name="reservation_draft_required_deposit_received_marker_complete",
            ),
        ]

    def clean(self) -> None:
        try:
            validate_reservation_period(start_at=self.start_at, end_at=self.end_at)
        except (TypeError, ValueError) as error:
            raise ValidationError({"end_at": str(error)}) from error

        if self.customer_id and (not self.customer.is_active or self.customer.is_deleted):
            raise ValidationError({"customer": "Reservation draft customer must be active."})
        commercial_base = self.subtotal_amount + self.delivery_fee
        if self.discount_amount > commercial_base:
            raise ValidationError({"discount_amount": "Discount cannot exceed the subtotal."})
        if self.discount_amount and not self.discount_reason.strip():
            raise ValidationError({"discount_reason": "A discount reason is required."})
        if self.total_amount != commercial_base - self.discount_amount:
            raise ValidationError(
                {"total_amount": "Total must equal subtotal plus delivery minus discount."}
            )
        expected_deposit_amount = (self.total_amount * Decimal("0.25")).quantize(Decimal("0.01"))
        if self.required_deposit_amount != expected_deposit_amount:
            raise ValidationError(
                {"required_deposit_amount": "Titan deposit must equal 25% of the total."}
            )

    def __str__(self) -> str:
        return self.public_reference


class ReservationCloseout(UUIDModel, TimestampedModel):
    """Append-only evidence that a reservation closeout was executed once."""

    class Status(models.TextChoices):
        CLOSED = "closed", "closed"

    reservation_draft = models.OneToOneField(
        ReservationDraft,
        on_delete=models.PROTECT,
        related_name="closeout_record",
    )
    closed_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.CLOSED,
    )
    idempotency_key = models.CharField(max_length=128, blank=True, default="")
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reservation_closeouts",
    )
    summary_snapshot = models.JSONField(default=dict)

    class Meta:
        ordering = ["-closed_at", "-created_at", "id"]
        verbose_name = "Reservation closeout"
        verbose_name_plural = "Reservation closeouts"

    def clean(self) -> None:
        if self.closed_at is None:
            raise ValidationError("Reservation closeouts require a closing timestamp.")
        if self.status != self.Status.CLOSED:
            raise ValidationError("Reservation closeouts must be closed when persisted.")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Reservation closeouts are append-only.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Reservation closeouts are append-only.")


class ReservationDraftLine(UUIDModel, TimestampedModel, SoftDeleteModel, AuditableModel):
    reservation_draft = models.ForeignKey(
        ReservationDraft,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    inventory_item = models.ForeignKey(
        InventoryItem,
        on_delete=models.PROTECT,
        related_name="reservation_draft_lines",
    )
    quantity = models.PositiveIntegerField(default=1)
    unit_rental_price = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Reservation draft line"
        verbose_name_plural = "Reservation draft lines"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name="reservation_draft_line_quantity_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_rental_price__gte=0),
                name="reservation_draft_line_unit_rental_price_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["reservation_draft", "inventory_item"],
                name="reservation_draft_line_unique_item",
            ),
        ]

    def clean(self) -> None:
        if self.quantity < 1:
            raise ValidationError({"quantity": "Quantity must be greater than zero."})

        try:
            assert_reservable_inventory_item_kind(self.inventory_item.kind)
        except ValueError as error:
            raise ValidationError(
                {"inventory_item": "Inventory item kind is not reservable in Titan."}
            ) from error

        if not self.inventory_item.is_active or self.inventory_item.is_deleted:
            raise ValidationError({"inventory_item": "Reservation draft item must be active."})

    def __str__(self) -> str:
        return f"{self.reservation_draft} - {self.inventory_item} x {self.quantity}"


class ReservationDraftAmendment(UUIDModel, TimestampedModel, AuditableModel):
    """Audited Titan amendment request and its source business notes."""

    reservation_draft = models.ForeignKey(
        ReservationDraft,
        on_delete=models.PROTECT,
        related_name="amendments",
    )
    reason = models.CharField(max_length=255)
    notes = models.TextField(blank=True)
    changed_start_at = models.DateTimeField(null=True, blank=True)
    changed_end_at = models.DateTimeField(null=True, blank=True)
    changed_lines = models.JSONField(default=list, blank=True)
    document_instance_id = models.UUIDField(null=True, blank=True)
    amendment_sequence = models.PositiveSmallIntegerField(null=True, blank=True)
    source_contract_document_id = models.UUIDField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["reservation_draft", "amendment_sequence"],
                name="reservation_draft_amendment_sequence_unique",
            )
        ]

    def clean(self) -> None:
        super().clean()
        if not self.reason.strip():
            raise ValidationError({"reason": "An amendment requires a reason."})


class ReservationWizardSession(UUIDModel, TimestampedModel):
    """Private recovery state; never a reservation or stock allocation."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    client_key = models.UUIDField()
    schema_version = models.PositiveSmallIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)
    domain = models.CharField(max_length=16, blank=True, default="")
    step = models.PositiveSmallIntegerField(default=0)
    state = models.JSONField(default=dict)
    status = models.CharField(max_length=16, default="active")
    customer = models.ForeignKey(
        Customer, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reservation_draft = models.ForeignKey(
        ReservationDraft, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    hahitantsoa_event_draft = models.ForeignKey(
        "hahitantsoa.HahitantsoaEventDraft",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    discharge = models.ForeignKey(
        "documents.DocumentInstance",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    proforma = models.ForeignKey(
        "documents.DocumentInstance",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    proforma_write_fingerprint = models.CharField(
        max_length=64, blank=True, default="", editable=False
    )
    discharge_fingerprint = models.CharField(max_length=64, blank=True, default="", editable=False)
    draft_creation_fingerprint = models.CharField(
        max_length=64, blank=True, default="", editable=False
    )
    creation_fingerprint = models.CharField(max_length=64, editable=False)
    last_write_fingerprint = models.CharField(max_length=64, blank=True, default="", editable=False)

    class Meta:
        ordering = ["-updated_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "client_key"], name="wizard_owner_client_key_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1), name="wizard_version_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(schema_version=1), name="wizard_schema_supported"
            ),
            models.CheckConstraint(condition=models.Q(step__lte=9), name="wizard_step_allowed"),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "completed"]), name="wizard_status_allowed"
            ),
            models.CheckConstraint(
                condition=models.Q(domain__in=["", "titan", "hahitantsoa"]),
                name="wizard_domain_allowed",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(reservation_draft__isnull=True)
                    | models.Q(domain="titan", hahitantsoa_event_draft__isnull=True)
                ),
                name="wizard_titan_link_scope",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(hahitantsoa_event_draft__isnull=True)
                    | models.Q(domain="hahitantsoa", reservation_draft__isnull=True)
                ),
                name="wizard_hahitantsoa_link_scope",
            ),
        ]


def reservation_wizard_file_path(instance, filename):
    from pathlib import Path

    suffix = Path(filename).suffix.lower()
    return f"private_attachments/wizard_sessions/{instance.session_id}/{uuid.uuid4().hex}{suffix}"


class ReservationWizardFile(UUIDModel, TimestampedModel):
    session = models.ForeignKey(
        ReservationWizardSession, on_delete=models.PROTECT, related_name="files"
    )
    client_file_key = models.UUIDField()
    category = models.CharField(max_length=80)
    label = models.CharField(max_length=255, blank=True, default="")
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)
    size_bytes = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    file = models.FileField(upload_to=reservation_wizard_file_path, max_length=512)
    is_deleted = models.BooleanField(default=False)
    promoted_attachment = models.ForeignKey(
        "documents.UploadedAttachment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    promotion_target = models.CharField(max_length=16, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "client_file_key"], name="wizard_file_operation_unique"
            ),
        ]


class ReservationWizardProformaOperation(UUIDModel, TimestampedModel):
    """One explicitly requested proforma revision per private operation key."""

    session = models.ForeignKey(
        ReservationWizardSession, on_delete=models.PROTECT, related_name="proforma_operations"
    )
    client_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64, editable=False)
    document = models.ForeignKey(
        "documents.DocumentInstance", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "client_key"], name="wizard_proforma_operation_unique"
            )
        ]

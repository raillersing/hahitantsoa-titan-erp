from __future__ import annotations

from django.db import models

from apps.common.models import AuditableModel, TimestampedModel, UUIDModel


class MaterialPackage(UUIDModel, TimestampedModel, AuditableModel):
    """A predefined bundle of inventory items that can be added to a reservation
    or event as a single unit."""

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    image_url = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Material Package"
        verbose_name_plural = "Material Packages"

    def __str__(self) -> str:
        status = "active" if self.is_active else "inactive"
        return f"{self.name} ({status})"


class MaterialPackageLine(UUIDModel, TimestampedModel):
    """A single line inside a material package, referencing an inventory item
    and a quantity."""

    package = models.ForeignKey(
        MaterialPackage,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    inventory_item = models.ForeignKey(
        "inventory.InventoryItem",
        on_delete=models.PROTECT,
        related_name="material_package_lines",
    )
    quantity = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="material_package_line_quantity_positive"
            ),
            models.UniqueConstraint(
                fields=("package", "inventory_item"), name="material_package_line_item_unique"
            ),
        ]
        verbose_name = "Material Package Line"
        verbose_name_plural = "Material Package Lines"

    def __str__(self) -> str:
        return f"{self.package} - {self.inventory_item} x {self.quantity}"


class DossierPackageSelection(UUIDModel):
    """A dossier's pack identity and composition captured at selection time."""

    reservation_draft = models.ForeignKey(
        "reservations.ReservationDraft",
        on_delete=models.CASCADE,
        null=True,
        related_name="package_selections",
    )
    hahitantsoa_event_draft = models.ForeignKey(
        "hahitantsoa.HahitantsoaEventDraft",
        on_delete=models.CASCADE,
        null=True,
        related_name="package_selections",
    )
    package = models.ForeignKey(MaterialPackage, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    composition = models.JSONField()
    package_name = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(reservation_draft__isnull=False, hahitantsoa_event_draft__isnull=True)
                    | models.Q(
                        reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=False
                    )
                ),
                name="dossier_package_selection_single_owner",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="dossier_package_quantity_positive"
            ),
            models.UniqueConstraint(
                fields=("reservation_draft", "package"), name="titan_dossier_package_unique"
            ),
            models.UniqueConstraint(
                fields=("hahitantsoa_event_draft", "package"),
                name="hahitantsoa_dossier_package_unique",
            ),
        ]

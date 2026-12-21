from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.inventory.models import InventoryItem
from apps.inventory.scope import InventoryItemKind

FIXTURE_ITEM_NAME = "E2E Titan matériel disponible"


class Command(BaseCommand):
    help = "Seed one deterministic, available Titan item for browser acceptance."

    def handle(self, *args, **options) -> None:
        if not settings.DEBUG:
            self.stdout.write(
                self.style.WARNING("Refusing to seed browser acceptance data when DEBUG is False.")
            )
            return

        self.seed_item(FIXTURE_ITEM_NAME, "E2E-TITAN-AVAILABLE", 1)
        self.seed_item("E2E-STOCK-SYNC-500", "E2E-STOCK-SYNC-500", 500)

    def seed_item(self, name, code, quantity):
        item, created = InventoryItem.objects.get_or_create(
            name=name,
            defaults={"kind": InventoryItemKind.MATERIAL.value},
        )
        item.kind = InventoryItemKind.MATERIAL.value
        item.description = "Fixture éphémère de recette navigateur Titan."
        item.code = code
        item.unit = "unité"
        item.rental_price = Decimal("100000.00")
        item.breakage_price = Decimal("200000.00")
        item.reported_inventory_quantity = quantity
        item.reported_damaged_quantity = 0
        item.is_active = True
        item.is_deleted = False
        item.deleted_at = None
        item.full_clean()
        item.save()

        action = "created" if created else "updated"
        self.stdout.write(
            self.style.SUCCESS(f"Browser acceptance Titan fixture {action}: {item.id}.")
        )

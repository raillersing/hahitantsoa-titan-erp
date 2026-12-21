from uuid import UUID

from django.db import transaction
from django.db.models import Prefetch
from rest_framework import serializers

from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.inventory.models import INVENTORY_ITEM_KIND_VALUES, InventoryItem
from apps.material_package.models import (
    DossierPackageSelection,
    MaterialPackage,
    MaterialPackageLine,
)
from apps.reservations.models import ReservationDraft


@transaction.atomic
def save_material_package(*, attributes, lines, instance=None):
    """Replace a composition atomically after checking the locked inventory."""
    if instance is not None:
        instance = MaterialPackage.objects.select_for_update().get(pk=instance.pk)
    activating = (
        instance is not None and not instance.is_active and attributes.get("is_active", False)
    )
    if lines is not None:
        lines = [dict(line, quantity=line.get("quantity", 1)) for line in lines]
        checked_lines = lines
    elif activating:
        checked_lines = list(instance.lines.select_related("inventory_item"))
        checked_lines = [
            {"inventory_item": line.inventory_item, "quantity": line.quantity}
            for line in checked_lines
        ]
    else:
        # Historical compositions remain maintainable without making an inactive
        # inventory reference admissible for a new composition or reactivation.
        checked_lines = []

    item_ids = [line["inventory_item"].pk for line in checked_lines]
    if len(item_ids) != len(set(item_ids)):
        raise serializers.ValidationError({"lines": "Un article ne peut figurer qu'une fois."})
    eligible_ids = set(
        InventoryItem.objects.select_for_update()
        .filter(
            pk__in=item_ids,
            is_active=True,
            is_deleted=False,
            kind__in=INVENTORY_ITEM_KIND_VALUES,
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if eligible_ids != set(item_ids):
        raise serializers.ValidationError(
            {"lines": "Sélectionnez uniquement des articles actifs de l'inventaire."}
        )
    if any(type(line["quantity"]) is not int or line["quantity"] < 1 for line in checked_lines):
        raise serializers.ValidationError({"lines": "Les quantités doivent être positives."})

    if instance is None:
        instance = MaterialPackage.objects.create(**attributes)
    else:
        for name, value in attributes.items():
            setattr(instance, name, value)
        instance.save()
    if lines is not None:
        instance.lines.all().delete()
        MaterialPackageLine.objects.bulk_create(
            MaterialPackageLine(package=instance, **line) for line in lines
        )
    return instance


@transaction.atomic
def replace_dossier_package_selections(*, dossier, quantities):
    """Persist selections for an editable dossier; callers own authorization and charges.

    Quantities is a mapping of package UUIDs to positive integers. Retained packs
    keep their frozen composition and price, including when only quantity changes.
    """
    owner_fields = {
        ReservationDraft: "reservation_draft",
        HahitantsoaEventDraft: "hahitantsoa_event_draft",
    }
    owner_field = owner_fields.get(type(dossier))
    if owner_field is None:
        raise serializers.ValidationError("Type de dossier incompatible.")
    locked = type(dossier).objects.select_for_update().get(pk=dossier.pk)
    if locked.status != "draft" or locked.is_deleted or locked.contract_signed_at is not None:
        raise serializers.ValidationError("Seul un brouillon actif non signé peut être modifié.")

    normalized = {}
    for key, quantity in quantities.items():
        try:
            package_id = UUID(str(key))
        except ValueError as error:
            raise serializers.ValidationError("Identifiant de pack invalide.") from error
        if package_id in normalized or type(quantity) is not int or not 1 <= quantity <= 2147483647:
            raise serializers.ValidationError("Sélection de pack en double ou quantité invalide.")
        normalized[package_id] = quantity

    owner = {owner_field: locked}
    selections = DossierPackageSelection.objects.filter(**owner)
    existing = {selection.package_id: selection for selection in selections}
    missing_ids = normalized.keys() - existing.keys()
    packs = {
        pack.pk: pack
        for pack in MaterialPackage.objects.select_for_update()
        .filter(pk__in=missing_ids, is_active=True)
        .order_by("pk")
        .prefetch_related(
            Prefetch(
                "lines",
                queryset=MaterialPackageLine.objects.select_related("inventory_item").order_by(
                    "inventory_item_id"
                ),
            )
        )
    }
    if packs.keys() != missing_ids:
        raise serializers.ValidationError("Un pack sélectionné est absent ou inactif.")

    rows = []
    for package_id, quantity in normalized.items():
        if package_id in existing:
            row = existing[package_id]
            if row.quantity != quantity:
                row.quantity = quantity
                row.save(update_fields=["quantity"])
        else:
            pack = packs[package_id]
            lines = list(pack.lines.all())
            if not lines or any(
                line.inventory_item.is_deleted or not line.inventory_item.is_active
                for line in lines
            ):
                raise serializers.ValidationError(
                    "La composition du pack contient un article indisponible."
                )
            row = DossierPackageSelection.objects.create(
                **owner,
                package=pack,
                quantity=quantity,
                unit_price=pack.price,
                package_name=pack.name,
                composition=[
                    {"inventory_item": str(line.inventory_item_id), "quantity": line.quantity}
                    for line in lines
                ],
            )
        rows.append(row)
    selections.exclude(package_id__in=normalized).delete()
    return rows


@transaction.atomic
def apply_dossier_package_selections_and_lines(
    *, dossier, package_quantities: dict, individual_lines_data: list[dict], actor
):
    """Freeze packs and materialize aggregated operational lines under the dossier lock.

    `individual_lines_data` represents complementary individual items NOT already
    counted inside the selected packs. Shared components are aggregated into one
    operational line per InventoryItem without double billing.
    """
    from django.utils import timezone

    from apps.material_package.projection import project_package_selections
    from apps.reservations.commercial import snapshot_inventory_rental_price

    if isinstance(dossier, ReservationDraft):
        owner_field = "reservation_draft"
    elif isinstance(dossier, HahitantsoaEventDraft):
        owner_field = "event_draft"
    else:
        raise serializers.ValidationError("Type de dossier incompatible.")

    selections = replace_dossier_package_selections(dossier=dossier, quantities=package_quantities)
    individual_by_item = {}
    individual_notes = {}
    for row in individual_lines_data:
        item = row["inventory_item"]
        individual_by_item[item.pk] = individual_by_item.get(item.pk, 0) + int(row["quantity"])
        if row.get("notes"):
            individual_notes[item.pk] = row["notes"]

    projection = project_package_selections(
        selections=selections, individual_quantities=individual_by_item
    )
    operational = projection.operational_quantities
    if not operational:
        return selections, []

    items = {
        item.pk: item
        for item in InventoryItem.objects.select_for_update()
        .filter(pk__in=operational, is_active=True, is_deleted=False)
        .order_by("pk")
    }
    if set(items) != set(operational):
        raise serializers.ValidationError("Un article composant un pack est indisponible.")

    existing_by_item = {
        line.inventory_item_id: line
        for line in dossier.lines.select_for_update().order_by("created_at", "id")
    }
    now = timezone.now()
    dossier.lines.filter(is_deleted=False).exclude(inventory_item_id__in=operational).update(
        is_deleted=True, deleted_at=now, updated_by=actor, updated_at=now
    )
    materialized = []
    for item_id, quantity in sorted(operational.items(), key=lambda pair: str(pair[0])):
        item = items[item_id]
        existing = existing_by_item.get(item_id)
        price = (
            existing.unit_rental_price
            if existing is not None
            else snapshot_inventory_rental_price(inventory_item=item)
        )
        notes = individual_notes.get(item_id, existing.notes if existing is not None else "")
        if existing is None:
            line = dossier.lines.model.objects.create(
                **{owner_field: dossier},
                inventory_item=item,
                quantity=quantity,
                unit_rental_price=price,
                notes=notes,
                created_by=actor,
                updated_by=actor,
            )
        else:
            existing.quantity = quantity
            existing.unit_rental_price = price
            existing.notes = notes
            existing.is_deleted = False
            existing.deleted_at = None
            existing.updated_by = actor
            existing.save(
                update_fields=[
                    "quantity",
                    "unit_rental_price",
                    "notes",
                    "is_deleted",
                    "deleted_at",
                    "updated_by",
                    "updated_at",
                ]
            )
            line = existing
        materialized.append(line)
    return selections, materialized

from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.common.catalog_images import validate_catalog_image_url
from apps.customers.models import Customer
from apps.documents.serializers import (
    DocumentInstanceCreateSerializer,
    DocumentInstanceGenerateSerializer,
    DocumentInstanceSerializer,
)
from apps.hahitantsoa.commercial_terms import (
    calculate_space_rental_amount,
    default_deposit_amount,
    get_hahitantsoa_commercial_terms,
    get_hahitantsoa_payment_schedule,
    recalculate_hahitantsoa_event_draft_totals,
)
from apps.hahitantsoa.models import (
    HahitantsoaCommercialTerms,
    HahitantsoaDurationOption,
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequest,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
    HahitantsoaEventType,
    HahitantsoaService,
    HahitantsoaVenue,
)
from apps.hahitantsoa.scope import assert_hahitantsoa_shared_inventory_item_kind
from apps.hahitantsoa.services import (
    HahitantsoaEventDraftAmendmentPreflight,
    HahitantsoaEventDraftAmendmentRequestAvailabilityPreview,
    HahitantsoaEventDraftAmendmentRequestResult,
    HahitantsoaEventDraftAvailabilityPreview,
    HahitantsoaEventDraftConfirmationPreflight,
    HahitantsoaEventDraftConfirmationResult,
    HahitantsoaEventDraftPrerequisiteStatus,
    HahitantsoaEventDraftPrerequisiteStatusItem,
    HahitantsoaSharedAvailabilityItemPreview,
    assert_hahitantsoa_event_draft_mutable,
    create_hahitantsoa_event_draft_amendment_request,
    get_hahitantsoa_event_draft_amendment_preflight,
    get_hahitantsoa_event_draft_amendment_request_availability_preview,
    get_hahitantsoa_event_draft_availability_preview,
    get_hahitantsoa_event_draft_confirmation_preflight,
    get_hahitantsoa_event_draft_prerequisite_status,
    get_hahitantsoa_shared_availability_item_previews,
)
from apps.inventory.models import InventoryItem
from apps.reservations.confirmation import ReservationLifecycleStateError
from apps.reservations.periods import validate_reservation_period
from apps.reservations.serializers import ReservationAvailabilityPreviewRequestSerializer


class HahitantsoaDiscoveryItemSerializer(serializers.Serializer):
    concept = serializers.CharField()
    label = serializers.CharField()


class HahitantsoaSharedAvailabilityItemPreviewSerializer(serializers.Serializer):
    inventory_item_id = serializers.UUIDField()
    inventory_item_name = serializers.CharField()
    inventory_item_description = serializers.CharField()
    inventory_item_kind = serializers.CharField()
    start_at = serializers.DateTimeField()
    end_at = serializers.DateTimeField()
    status = serializers.CharField()
    available_quantity = serializers.IntegerField(required=False, min_value=0)

    @classmethod
    def from_preview(cls, preview: HahitantsoaSharedAvailabilityItemPreview):
        return cls(
            {
                "inventory_item_id": preview.inventory_item.id,
                "inventory_item_name": preview.inventory_item.name,
                "inventory_item_description": preview.inventory_item.description,
                "inventory_item_kind": preview.inventory_item.kind,
                "start_at": preview.period.start_at,
                "end_at": preview.period.end_at,
                "status": preview.status,
                **(
                    {"available_quantity": preview.available_quantity}
                    if preview.available_quantity is not None
                    else {}
                ),
            }
        )

    @classmethod
    def many_from_period(cls, *, start_at, end_at):
        previews = get_hahitantsoa_shared_availability_item_previews(
            start_at=start_at,
            end_at=end_at,
        )
        return cls(
            [
                {
                    "inventory_item_id": preview.inventory_item.id,
                    "inventory_item_name": preview.inventory_item.name,
                    "inventory_item_description": preview.inventory_item.description,
                    "inventory_item_kind": preview.inventory_item.kind,
                    "start_at": preview.period.start_at,
                    "end_at": preview.period.end_at,
                    "status": preview.status,
                    **(
                        {"available_quantity": preview.available_quantity}
                        if preview.available_quantity is not None
                        else {}
                    ),
                }
                for preview in previews
            ],
            many=True,
        )


class HahitantsoaSharedAvailabilityResponseSerializer(serializers.Serializer):
    items = HahitantsoaSharedAvailabilityItemPreviewSerializer(many=True)
    count = serializers.IntegerField()

    @classmethod
    def from_period(cls, *, start_at, end_at):
        item_serializer = HahitantsoaSharedAvailabilityItemPreviewSerializer.many_from_period(
            start_at=start_at,
            end_at=end_at,
        )
        return cls(
            {
                "items": item_serializer.data,
                "count": len(item_serializer.data),
            }
        )


class HahitantsoaVenueOccupancySerializer(serializers.Serializer):
    public_reference = serializers.CharField()
    venue_name = serializers.CharField()
    start_at = serializers.DateTimeField()
    end_at = serializers.DateTimeField()
    occupancy_status = serializers.ChoiceField(choices=("option", "reserved"))

    @classmethod
    def from_event_drafts(cls, event_drafts):
        return cls(
            [
                {
                    "public_reference": event_draft.public_reference,
                    "venue_name": event_draft.venue_name,
                    "start_at": event_draft.start_at,
                    "end_at": event_draft.end_at,
                    "occupancy_status": (
                        "reserved" if event_draft.status == "confirmed" else "option"
                    ),
                }
                for event_draft in event_drafts
            ],
            many=True,
        )


class HahitantsoaVenueOccupancyRequestSerializer(ReservationAvailabilityPreviewRequestSerializer):
    """Calendar period with an optional venue label resolved server-side."""

    venue_name = serializers.CharField(required=False, allow_blank=True, max_length=255)


class HahitantsoaVenueOccupancyResponseSerializer(serializers.Serializer):
    items = HahitantsoaVenueOccupancySerializer(many=True)
    count = serializers.IntegerField()

    @classmethod
    def from_period(cls, *, start_at, end_at, venue_key=None):
        from apps.hahitantsoa.selectors import list_hahitantsoa_venue_occupancies_for_period

        item_serializer = HahitantsoaVenueOccupancySerializer.from_event_drafts(
            list_hahitantsoa_venue_occupancies_for_period(
                start_at=start_at,
                end_at=end_at,
                venue_key=venue_key,
            )
        )
        return cls({"items": item_serializer.data, "count": len(item_serializer.data)})


class HahitantsoaEventDraftAvailabilityLinePreviewSerializer(serializers.Serializer):
    event_draft_line_id = serializers.UUIDField()
    quantity = serializers.IntegerField()
    inventory_item_id = serializers.UUIDField()
    inventory_item_name = serializers.CharField()
    inventory_item_kind = serializers.CharField()
    status = serializers.CharField()
    conflict_count = serializers.IntegerField()


class HahitantsoaEventDraftAvailabilityPreviewSerializer(serializers.Serializer):
    event_draft_id = serializers.UUIDField()
    public_reference = serializers.CharField()
    start_at = serializers.DateTimeField()
    end_at = serializers.DateTimeField()
    line_count = serializers.IntegerField()
    available_line_count = serializers.IntegerField()
    unavailable_line_count = serializers.IntegerField()
    lines = HahitantsoaEventDraftAvailabilityLinePreviewSerializer(many=True)

    @classmethod
    def from_preview(cls, preview: HahitantsoaEventDraftAvailabilityPreview):
        return cls(
            {
                "event_draft_id": preview.event_draft_id,
                "public_reference": preview.public_reference,
                "start_at": preview.start_at,
                "end_at": preview.end_at,
                "line_count": preview.line_count,
                "available_line_count": preview.available_line_count,
                "unavailable_line_count": preview.unavailable_line_count,
                "lines": [
                    {
                        "event_draft_line_id": line.event_draft_line_id,
                        "quantity": line.quantity,
                        "inventory_item_id": line.inventory_item_id,
                        "inventory_item_name": line.inventory_item_name,
                        "inventory_item_kind": line.inventory_item_kind,
                        "status": line.status,
                        "conflict_count": line.conflict_count,
                    }
                    for line in preview.lines
                ],
            }
        )

    @classmethod
    def from_event_draft(cls, *, event_draft: HahitantsoaEventDraft):
        return cls.from_preview(
            get_hahitantsoa_event_draft_availability_preview(event_draft=event_draft)
        )


class HahitantsoaEventDraftPrerequisiteStatusItemSerializer(serializers.Serializer):
    status = serializers.CharField()
    label = serializers.CharField()
    truth_present = serializers.BooleanField()
    marker_present = serializers.BooleanField()
    source_id = serializers.UUIDField(allow_null=True)
    recorded_at = serializers.DateTimeField(allow_null=True)

    @classmethod
    def from_status(cls, status_item: HahitantsoaEventDraftPrerequisiteStatusItem):
        return cls(status_item)


class HahitantsoaEventDraftPrerequisiteStatusSerializer(serializers.Serializer):
    contract = HahitantsoaEventDraftPrerequisiteStatusItemSerializer()
    deposit = HahitantsoaEventDraftPrerequisiteStatusItemSerializer()
    ready_for_confirmation = serializers.BooleanField()

    @classmethod
    def from_status(cls, status_value: HahitantsoaEventDraftPrerequisiteStatus):
        return cls(status_value)


class HahitantsoaEventDraftConfirmationPreflightSerializer(serializers.Serializer):
    event_draft_id = serializers.UUIDField()
    public_reference = serializers.CharField()
    status = serializers.CharField()
    can_confirm = serializers.BooleanField()
    blockers = serializers.ListField(child=serializers.CharField())
    active_line_count = serializers.IntegerField()
    unavailable_line_count = serializers.IntegerField()
    prerequisite_status = serializers.SerializerMethodField()

    @extend_schema_field(HahitantsoaEventDraftPrerequisiteStatusSerializer)
    def get_prerequisite_status(self, obj):
        return HahitantsoaEventDraftPrerequisiteStatusSerializer.from_status(
            obj["prerequisite_status"]
        ).data

    @classmethod
    def from_preflight(
        cls,
        preflight: HahitantsoaEventDraftConfirmationPreflight,
        *,
        event_draft: HahitantsoaEventDraft,
    ):
        return cls(
            {
                "event_draft_id": preflight.event_draft_id,
                "public_reference": preflight.public_reference,
                "status": preflight.status,
                "can_confirm": preflight.can_confirm,
                "blockers": list(preflight.blockers),
                "active_line_count": preflight.active_line_count,
                "unavailable_line_count": preflight.unavailable_line_count,
                "prerequisite_status": get_hahitantsoa_event_draft_prerequisite_status(
                    event_draft=event_draft
                ),
            }
        )

    @classmethod
    def from_event_draft(cls, *, event_draft: HahitantsoaEventDraft):
        return cls.from_preflight(
            get_hahitantsoa_event_draft_confirmation_preflight(event_draft=event_draft),
            event_draft=event_draft,
        )


class HahitantsoaEventDraftDocumentInstanceCreateSerializer(DocumentInstanceCreateSerializer):
    template_key = serializers.ChoiceField(
        choices=(
            ("hahitantsoa.proforma.v1", "hahitantsoa.proforma.v1"),
            ("hahitantsoa.contract.v1", "hahitantsoa.contract.v1"),
            ("hahitantsoa.invoice.v1", "hahitantsoa.invoice.v1"),
            ("hahitantsoa.liability_release.v1", "hahitantsoa.liability_release.v1"),
            ("hahitantsoa.delivery_note.v1", "hahitantsoa.delivery_note.v1"),
            ("hahitantsoa.preparation_sheet.v1", "hahitantsoa.preparation_sheet.v1"),
        )
    )


class HahitantsoaEventDraftDocumentInstanceSerializer(DocumentInstanceSerializer):
    pass


class HahitantsoaEventDraftDocumentInstanceGenerateSerializer(DocumentInstanceGenerateSerializer):
    pass


class HahitantsoaEventCloseoutSummarySerializer(serializers.Serializer):
    event_draft_id = serializers.UUIDField()
    status = serializers.CharField()
    confirmed = serializers.BooleanField()
    billing_invoice_count = serializers.IntegerField()
    open_invoice_count = serializers.IntegerField()
    payment_count = serializers.IntegerField()
    unreconciled_external_payment_count = serializers.IntegerField()
    logistics_event_count = serializers.IntegerField()
    incomplete_logistics_event_count = serializers.IntegerField()
    return_count = serializers.IntegerField()
    unresolved_return_count = serializers.IntegerField()
    signature_exception_required = serializers.BooleanField()
    signature_exception_reason = serializers.CharField(allow_blank=True)
    closeout_id = serializers.UUIDField(allow_null=True)
    closeout_status = serializers.CharField()
    closed_at = serializers.DateTimeField(allow_null=True)
    replayed = serializers.BooleanField()


class HahitantsoaEventCloseoutExecuteSerializer(serializers.Serializer):
    signature_exception_reason = serializers.CharField(required=False, allow_blank=True)


class HahitantsoaEventDraftAmendmentPreflightSerializer(serializers.Serializer):
    event_draft_id = serializers.UUIDField()
    public_reference = serializers.CharField()
    status = serializers.CharField()
    can_amend = serializers.BooleanField()
    blockers = serializers.ListField(child=serializers.CharField())
    active_line_count = serializers.IntegerField()

    @classmethod
    def from_preflight(cls, preflight: HahitantsoaEventDraftAmendmentPreflight):
        return cls(
            {
                "event_draft_id": preflight.event_draft_id,
                "public_reference": preflight.public_reference,
                "status": preflight.status,
                "can_amend": preflight.can_amend,
                "blockers": list(preflight.blockers),
                "active_line_count": preflight.active_line_count,
            }
        )

    @classmethod
    def from_event_draft(cls, *, event_draft: HahitantsoaEventDraft):
        return cls.from_preflight(
            get_hahitantsoa_event_draft_amendment_preflight(event_draft=event_draft)
        )


class HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreviewSerializer(
    serializers.Serializer
):
    amendment_request_line_id = serializers.UUIDField()
    quantity = serializers.IntegerField()
    inventory_item_id = serializers.UUIDField()
    inventory_item_name = serializers.CharField()
    inventory_item_kind = serializers.CharField()
    status = serializers.CharField()
    conflict_count = serializers.IntegerField()


class HahitantsoaEventDraftAmendmentRequestAvailabilityPreviewSerializer(serializers.Serializer):
    amendment_request_id = serializers.UUIDField()
    event_draft_id = serializers.UUIDField()
    public_reference = serializers.CharField()
    status = serializers.CharField()
    start_at = serializers.DateTimeField()
    end_at = serializers.DateTimeField()
    line_count = serializers.IntegerField()
    available_line_count = serializers.IntegerField()
    unavailable_line_count = serializers.IntegerField()
    lines = HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreviewSerializer(many=True)

    @classmethod
    def from_preflight(cls, preflight: HahitantsoaEventDraftAmendmentRequestAvailabilityPreview):
        return cls(
            {
                "amendment_request_id": preflight.amendment_request_id,
                "event_draft_id": preflight.event_draft_id,
                "public_reference": preflight.public_reference,
                "status": preflight.status,
                "start_at": preflight.start_at,
                "end_at": preflight.end_at,
                "line_count": preflight.line_count,
                "available_line_count": preflight.available_line_count,
                "unavailable_line_count": preflight.unavailable_line_count,
                "lines": [
                    {
                        "amendment_request_line_id": line.amendment_request_line_id,
                        "quantity": line.quantity,
                        "inventory_item_id": line.inventory_item_id,
                        "inventory_item_name": line.inventory_item_name,
                        "inventory_item_kind": line.inventory_item_kind,
                        "status": line.status,
                        "conflict_count": line.conflict_count,
                    }
                    for line in preflight.lines
                ],
            }
        )

    @classmethod
    def from_amendment_request(cls, *, amendment_request: HahitantsoaEventDraftAmendmentRequest):
        return cls.from_preflight(
            get_hahitantsoa_event_draft_amendment_request_availability_preview(
                amendment_request=amendment_request
            )
        )


class HahitantsoaEventDraftAmendmentRequestSerializer(serializers.ModelSerializer):
    event_draft_id = serializers.UUIDField(source="event_draft.id", read_only=True)
    lines = serializers.SerializerMethodField()

    def get_lines(self, amendment_request: HahitantsoaEventDraftAmendmentRequest):
        lines = amendment_request.lines.filter(is_deleted=False).select_related("inventory_item")
        return HahitantsoaEventDraftAmendmentRequestLineSerializer(lines, many=True).data

    class Meta:
        model = HahitantsoaEventDraftAmendmentRequest
        fields = (
            "id",
            "event_draft_id",
            "status",
            "reason",
            "notes",
            "changed_start_at",
            "changed_end_at",
            "changed_event_name",
            "changed_event_type",
            "changed_rental_type",
            "changed_guest_count",
            "changed_space_rental_amount",
            "changed_venue_name",
            "changed_location_details",
            "changed_service_notes",
            "changed_notes",
            "lines",
            "amendment_sequence",
            "document_instance_id",
            "source_contract_document_id",
            "applied_at",
            "applied_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "event_draft_id",
            "status",
            "lines",
            "amendment_sequence",
            "document_instance_id",
            "source_contract_document_id",
            "applied_at",
            "applied_by",
            "created_at",
            "updated_at",
        )


class HahitantsoaEventDraftAmendmentRequestLineSerializer(serializers.ModelSerializer):
    inventory_item_id = serializers.UUIDField(source="inventory_item.id", read_only=True)
    inventory_item_name = serializers.CharField(source="inventory_item.name", read_only=True)
    inventory_item_kind = serializers.CharField(source="inventory_item.kind", read_only=True)

    class Meta:
        model = HahitantsoaEventDraftAmendmentRequestLine
        fields = (
            "id",
            "inventory_item_id",
            "inventory_item_name",
            "inventory_item_kind",
            "quantity",
            "notes",
        )
        read_only_fields = fields


class HahitantsoaEventDraftAmendmentRequestLineCreateSerializer(serializers.Serializer):
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source="inventory_item",
        queryset=InventoryItem.objects.filter(is_active=True, is_deleted=False),
    )
    quantity = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate_inventory_item_id(self, inventory_item: InventoryItem) -> InventoryItem:
        try:
            assert_hahitantsoa_shared_inventory_item_kind(inventory_item.kind)
        except ValueError as error:
            raise serializers.ValidationError(
                "Inventory item kind is not allowed for Hahitantsoa amendment request lines."
            ) from error

        if not inventory_item.is_active or inventory_item.is_deleted:
            raise serializers.ValidationError("Inventory item must be active.")

        return inventory_item

    def create(self, validated_data):
        amendment_request = self.context["amendment_request"]
        actor = self.context["actor"]
        if amendment_request.status != "draft":
            raise serializers.ValidationError("An applied amendment request is immutable.")
        if amendment_request.changed_rental_type == "bare":
            raise serializers.ValidationError(
                "Location nue ne peut contenir aucun article ni pack."
            )
        inventory_item = validated_data["inventory_item"]

        with transaction.atomic():
            existing_line = (
                HahitantsoaEventDraftAmendmentRequestLine.objects.select_for_update()
                .filter(
                    amendment_request=amendment_request,
                    inventory_item=inventory_item,
                )
                .first()
            )

            if existing_line is not None:
                existing_line.quantity = validated_data["quantity"]
                existing_line.notes = validated_data.get("notes", "")
                existing_line.is_deleted = False
                existing_line.deleted_at = None
                existing_line.updated_by = actor
                existing_line.full_clean()
                existing_line.save()
                return existing_line

            line = HahitantsoaEventDraftAmendmentRequestLine(
                amendment_request=amendment_request,
                inventory_item=inventory_item,
                quantity=validated_data["quantity"],
                notes=validated_data.get("notes", ""),
                created_by=actor,
                updated_by=actor,
            )
            line.full_clean()
            line.save()
            return line


class HahitantsoaEventDraftAmendmentRequestLineUpdateSerializer(serializers.ModelSerializer):
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source="inventory_item",
        queryset=InventoryItem.objects.filter(is_active=True, is_deleted=False),
        required=False,
    )

    class Meta:
        model = HahitantsoaEventDraftAmendmentRequestLine
        fields = (
            "inventory_item_id",
            "quantity",
            "notes",
        )

    def validate_inventory_item_id(self, inventory_item: InventoryItem) -> InventoryItem:
        try:
            assert_hahitantsoa_shared_inventory_item_kind(inventory_item.kind)
        except ValueError as error:
            raise serializers.ValidationError(
                "Inventory item kind is not allowed for Hahitantsoa amendment request lines."
            ) from error

        if not inventory_item.is_active or inventory_item.is_deleted:
            raise serializers.ValidationError("Inventory item must be active.")

        return inventory_item

    def update(self, instance, validated_data):
        if instance.amendment_request.status != "draft":
            raise serializers.ValidationError("An applied amendment request is immutable.")
        for field in ("inventory_item", "quantity", "notes"):
            if field in validated_data:
                setattr(instance, field, validated_data[field])

        instance.full_clean()
        instance.save()
        return instance


class HahitantsoaEventDraftAmendmentRequestCreateSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255)
    notes = serializers.CharField(required=False, allow_blank=True)
    changed_start_at = serializers.DateTimeField(required=False, allow_null=True)
    changed_end_at = serializers.DateTimeField(required=False, allow_null=True)
    changed_event_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    changed_event_type = serializers.ChoiceField(
        choices=HahitantsoaEventType.choices,
        required=False,
        allow_blank=True,
    )
    changed_rental_type = serializers.CharField(required=False, allow_blank=True, max_length=16)
    changed_duration_option = serializers.ChoiceField(
        choices=HahitantsoaDurationOption.choices, required=False, allow_blank=True
    )
    changed_guest_count = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    changed_space_rental_amount = serializers.DecimalField(
        required=False, allow_null=True, max_digits=14, decimal_places=2, min_value=Decimal("0.00")
    )
    changed_venue_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    changed_location_details = serializers.CharField(required=False, allow_blank=True)
    changed_service_notes = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    changed_notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs.get("changed_start_at") is not None or attrs.get("changed_end_at") is not None:
            raise serializers.ValidationError(
                {"date": "Les dates du dossier ne peuvent pas être modifiées par avenant."}
            )
        return attrs

    def create(self, validated_data):
        event_draft = self.context["event_draft"]
        actor = self.context["actor"]
        result = create_hahitantsoa_event_draft_amendment_request(
            event_draft=event_draft,
            actor=actor,
            reason=validated_data.get("reason", ""),
            notes=validated_data.get("notes", ""),
            changed_start_at=validated_data.get("changed_start_at"),
            changed_end_at=validated_data.get("changed_end_at"),
            changed_event_name=validated_data.get("changed_event_name", ""),
            changed_event_type=validated_data.get("changed_event_type", ""),
            changed_rental_type=validated_data.get("changed_rental_type", ""),
            changed_duration_option=validated_data.get("changed_duration_option", ""),
            changed_guest_count=validated_data.get("changed_guest_count"),
            changed_space_rental_amount=validated_data.get("changed_space_rental_amount"),
            changed_venue_name=validated_data.get("changed_venue_name", ""),
            changed_location_details=validated_data.get("changed_location_details", ""),
            changed_service_notes=validated_data.get("changed_service_notes"),
            changed_notes=validated_data.get("changed_notes", ""),
            corrective=bool(self.context.get("corrective", False)),
        )
        self.context["result"] = result
        return result.amendment_request


class HahitantsoaEventDraftAmendmentRequestUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = HahitantsoaEventDraftAmendmentRequest
        fields = (
            "reason",
            "notes",
            "changed_event_name",
            "changed_event_type",
            "changed_rental_type",
            "changed_duration_option",
            "changed_guest_count",
            "changed_space_rental_amount",
            "changed_venue_name",
            "changed_location_details",
            "changed_service_notes",
            "changed_notes",
        )

    def validate(self, attrs):
        if self.instance.status != "draft":
            raise serializers.ValidationError("An applied amendment request is immutable.")
        if (
            attrs.get("changed_rental_type") == "bare"
            and self.instance.lines.filter(is_deleted=False).exists()
        ):
            raise serializers.ValidationError(
                {"changed_rental_type": "Location nue ne peut contenir aucun article ni pack."}
            )
        return attrs


class HahitantsoaEventDraftAmendmentRequestResultSerializer(serializers.Serializer):
    amendment_request = HahitantsoaEventDraftAmendmentRequestSerializer()

    @classmethod
    def from_result(cls, result: HahitantsoaEventDraftAmendmentRequestResult):
        return cls(
            {
                "amendment_request": result.amendment_request,
            }
        )


class HahitantsoaEventDraftAmendmentRequestApplySerializer(serializers.Serializer):
    amendment_request = HahitantsoaEventDraftAmendmentRequestSerializer()


class HahitantsoaEventDraftLineSerializer(serializers.ModelSerializer):
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source="inventory_item",
        queryset=InventoryItem.objects.filter(is_active=True, is_deleted=False),
    )
    inventory_item_name = serializers.CharField(source="inventory_item.name", read_only=True)
    inventory_item_kind = serializers.CharField(source="inventory_item.kind", read_only=True)

    class Meta:
        model = HahitantsoaEventDraftLine
        fields = (
            "id",
            "inventory_item_id",
            "inventory_item_name",
            "inventory_item_kind",
            "quantity",
            "unit_rental_price",
            "notes",
        )
        read_only_fields = ("id", "inventory_item_name", "inventory_item_kind", "unit_rental_price")

    def validate_inventory_item_id(self, inventory_item: InventoryItem) -> InventoryItem:
        try:
            assert_hahitantsoa_shared_inventory_item_kind(inventory_item.kind)
        except ValueError as error:
            raise serializers.ValidationError(
                "Inventory item kind is not allowed for Hahitantsoa shared event drafts."
            ) from error

        if not inventory_item.is_active or inventory_item.is_deleted:
            raise serializers.ValidationError("Inventory item must be active.")

        return inventory_item

    def validate_quantity(self, quantity: int) -> int:
        if quantity < 1:
            raise serializers.ValidationError("Quantity must be greater than zero.")

        return quantity


class BareRentalCompositionField(serializers.JSONField):
    def to_internal_value(self, data):
        from django.core.exceptions import ValidationError

        from apps.hahitantsoa.composition import validate_bare_rental_composition

        value = super().to_internal_value(data)
        try:
            validate_bare_rental_composition(value)
        except ValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        return [{"label": row["label"].strip(), "quantity": row["quantity"]} for row in value]


class HahitantsoaCommercialTermsSerializer(serializers.ModelSerializer):
    bare_rental_composition = BareRentalCompositionField(required=False)

    class Meta:
        model = HahitantsoaCommercialTerms
        fields = (
            "base_space_rental_amount",
            "bare_rental_composition",
            "included_guest_count",
            "excess_guest_amount",
            "bare_deposit_amount",
            "logistics_deposit_amount",
            "night_option_1_amount",
            "night_option_2_amount",
            "night_security_amount",
            "caution_amount",
            "contract_validity_days",
            "updated_at",
        )
        read_only_fields = ("updated_at",)


class HahitantsoaPaymentScheduleSerializer(serializers.Serializer):
    space_rental_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    logistics_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    total_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    deposit_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    remaining_after_deposit = serializers.DecimalField(max_digits=14, decimal_places=2)
    first_installment_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    second_installment_amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    first_installment_due_on = serializers.DateField()
    second_installment_due_on = serializers.DateField()
    night_security_amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )


class HahitantsoaEventDraftUpdateReferenceSerializer(serializers.Serializer):
    public_reference = serializers.CharField(max_length=32, required=True)

    def validate_public_reference(self, value):
        val = str(value).strip()
        if not val:
            raise serializers.ValidationError("La référence ne peut pas être vide.")
        return val


class HahitantsoaEventDraftCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=True,
        min_length=15,
        allow_blank=False,
        help_text="Motif détaillé d'annulation en cas de force majeure (minimum 15 caractères).",
    )
    cancelled_by_provider = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Force majeure Prestataire (Article 10 al. 3) — réservé au superadmin.",
    )


def _validate_event_draft_model(instance, **kwargs):
    """Translate only draft/line model validation at this API input boundary."""
    try:
        instance.full_clean(**kwargs)
    except DjangoValidationError as error:
        raise serializers.ValidationError(
            error.message_dict if hasattr(error, "message_dict") else error.messages
        ) from error


def _recalculate_event_draft_totals(event_draft):
    try:
        recalculate_hahitantsoa_event_draft_totals(event_draft=event_draft)
    except DjangoValidationError as error:
        raise serializers.ValidationError(
            error.message_dict if hasattr(error, "message_dict") else error.messages
        ) from error


class HahitantsoaEventDraftSerializer(serializers.ModelSerializer):
    commercial_status = serializers.SerializerMethodField()

    def get_commercial_status(self, obj) -> str:
        from apps.common.dossier_lifecycle import commercial_status

        return commercial_status(obj)

    bare_rental_composition = BareRentalCompositionField(required=False)

    def validate_bare_rental_composition(self, value):
        if self.instance is not None and (
            self.instance.status != "draft" or self.instance.contract_signed_at is not None
        ):
            raise serializers.ValidationError(
                "La composition ne peut être modifiée que sur un brouillon."
            )
        return value

    public_reference = serializers.CharField(max_length=32, required=False, allow_blank=True)
    customer_id = serializers.PrimaryKeyRelatedField(
        source="customer",
        queryset=Customer.objects.filter(is_active=True, is_deleted=False),
    )
    customer_display_name = serializers.CharField(source="customer.display_name", read_only=True)
    created_by_id = serializers.UUIDField(source="created_by.id", read_only=True, allow_null=True)
    created_by_username = serializers.CharField(
        source="created_by.username", read_only=True, allow_null=True
    )
    created_by_display_name = serializers.SerializerMethodField()

    def get_created_by_display_name(self, obj) -> str | None:
        user = getattr(obj, "created_by", None)
        if user is None:
            return None
        get_full_name = getattr(user, "get_full_name", None)
        full_name = get_full_name().strip() if callable(get_full_name) else ""
        return full_name or getattr(user, "username", None) or str(getattr(user, "pk", ""))

    lines = HahitantsoaEventDraftLineSerializer(many=True)
    prerequisite_status = serializers.SerializerMethodField()
    payment_schedule = serializers.SerializerMethodField()
    night_security_amount = serializers.SerializerMethodField()
    event_type = serializers.CharField(
        required=False,
        allow_blank=True,
        default=HahitantsoaEventType.OTHER,
    )
    package_selections = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = HahitantsoaEventDraft
        fields = (
            "id",
            "public_reference",
            "status",
            "commercial_status",
            "proforma_requested_at",
            "contract_signed_at",
            "confirmed_at",
            "cancellation_reason",
            "cancelled_at",
            "cancelled_by",
            "customer_id",
            "customer_display_name",
            "event_name",
            "event_type",
            "rental_type",
            "bare_rental_composition",
            "duration_option",
            "guest_count",
            "space_rental_amount",
            "logistics_amount",
            "total_amount",
            "required_deposit_amount",
            "night_security_amount",
            "venue_name",
            "location_details",
            "service_notes",
            "start_at",
            "end_at",
            "notes",
            "lines",
            "package_selections",
            "prerequisite_status",
            "payment_schedule",
            "created_at",
            "updated_at",
            "created_by_id",
            "created_by_username",
            "created_by_display_name",
        )
        read_only_fields = (
            "id",
            "status",
            "contract_signed_at",
            "confirmed_at",
            "cancellation_reason",
            "cancelled_at",
            "cancelled_by",
            "customer_display_name",
            "night_security_amount",
            "created_at",
            "updated_at",
            "payment_schedule",
            "created_by_id",
            "created_by_username",
            "created_by_display_name",
        )

    def validate_public_reference(self, value):
        if not value:
            return ""
        val = str(value).strip()
        if not val:
            return ""
        qs = HahitantsoaEventDraft.objects.filter(public_reference=val, is_deleted=False)
        if self.instance is not None:
            qs = qs.exclude(id=self.instance.id)
        if qs.exists():
            raise serializers.ValidationError(
                f"La référence '{val}' est déjà utilisée par un autre événement."
            )
        return val

    def validate_event_type(self, value):
        if not value:
            return HahitantsoaEventType.OTHER
        val = str(value).strip().lower()
        for choice_key, choice_label in HahitantsoaEventType.choices:
            if val == choice_key.lower() or val == choice_label.lower():
                return choice_key
        return HahitantsoaEventType.OTHER

    def validate(self, attrs):
        start_at = attrs.get("start_at", getattr(self.instance, "start_at", None))
        end_at = attrs.get("end_at", getattr(self.instance, "end_at", None))
        try:
            validate_reservation_period(start_at=start_at, end_at=end_at)
        except ValueError as error:
            raise serializers.ValidationError({"detail": str(error)}) from error

        should_validate_lines = (
            self.instance is None
            or "lines" in attrs
            or "rental_type" in attrs
            or "package_selections" in attrs
        )
        if should_validate_lines:
            if "lines" in attrs:
                lines = attrs.get("lines") or []
            elif self.instance is not None:
                lines = list(self.instance.lines.filter(is_deleted=False))
            else:
                lines = []
            package_selections = attrs.get("package_selections")
            inventory_item_ids = [
                line["inventory_item"].id if isinstance(line, dict) else line.inventory_item_id
                for line in lines
            ]
            if len(inventory_item_ids) != len(set(inventory_item_ids)):
                raise serializers.ValidationError(
                    {"lines": "Each inventory item can appear only once per event draft."}
                )
            if package_selections is not None:
                seen_packages = set()
                for entry in package_selections:
                    if not isinstance(entry, dict) or set(entry) != {"package_id", "quantity"}:
                        raise serializers.ValidationError(
                            {"package_selections": "Chaque pack exige package_id et quantity."}
                        )
                    pkg_id = str(entry["package_id"])
                    qty = entry["quantity"]
                    if pkg_id in seen_packages or type(qty) is not int or qty < 1:
                        raise serializers.ValidationError(
                            {"package_selections": "Pack en double ou quantité invalide."}
                        )
                    seen_packages.add(pkg_id)
            rental_type = attrs.get("rental_type", getattr(self.instance, "rental_type", "bare"))
            has_packages = bool(package_selections)
            if self.instance is not None and package_selections is None:
                has_packages = self.instance.package_selections.exists()
            if rental_type == "bare" and (lines or has_packages):
                raise serializers.ValidationError(
                    {"lines": "Location nue ne peut contenir aucun article ni pack."}
                )

        return attrs

    @extend_schema_field(HahitantsoaPaymentScheduleSerializer)
    def get_payment_schedule(self, instance):
        return HahitantsoaPaymentScheduleSerializer(
            get_hahitantsoa_payment_schedule(event_draft=instance)
        ).data

    def get_night_security_amount(self, instance) -> str:
        if instance.duration_option == HahitantsoaDurationOption.NIGHT_2:
            terms = get_hahitantsoa_commercial_terms()
            return str(terms.night_security_amount)
        return "0.00"

    @transaction.atomic
    def create(self, validated_data):
        lines_data = validated_data.pop("lines", [])
        package_selections_data = validated_data.pop("package_selections", None)
        if "public_reference" in validated_data and not validated_data["public_reference"]:
            validated_data.pop("public_reference")
        terms = get_hahitantsoa_commercial_terms()
        validated_data.setdefault("bare_rental_composition", terms.bare_rental_composition)
        validated_data["space_rental_amount"] = calculate_space_rental_amount(
            terms=terms,
            guest_count=validated_data.get("guest_count", 0),
            duration_option=validated_data.get("duration_option", HahitantsoaDurationOption.DAY),
        )
        expected_deposit = default_deposit_amount(
            terms=terms,
            rental_type=validated_data.get("rental_type", "bare"),
        )
        if (
            "required_deposit_amount" in validated_data
            and validated_data["required_deposit_amount"] != expected_deposit
        ):
            raise serializers.ValidationError(
                {
                    "required_deposit_amount": (
                        "Le versement contractuel requis doit correspondre aux "
                        "paramètres commerciaux applicables."
                    )
                }
            )
        validated_data["required_deposit_amount"] = expected_deposit
        event_draft = HahitantsoaEventDraft(**validated_data)
        _validate_event_draft_model(event_draft)
        event_draft.save()

        if package_selections_data is not None:
            from apps.material_package.services import apply_dossier_package_selections_and_lines

            apply_dossier_package_selections_and_lines(
                dossier=event_draft,
                package_quantities={
                    entry["package_id"]: entry["quantity"] for entry in package_selections_data
                },
                individual_lines_data=lines_data,
                actor=event_draft.created_by,
            )
        else:
            for line_data in lines_data:
                line_data.setdefault(
                    "unit_rental_price", line_data["inventory_item"].rental_price or 0
                )
                line = HahitantsoaEventDraftLine(
                    event_draft=event_draft,
                    created_by=event_draft.created_by,
                    **line_data,
                )
                _validate_event_draft_model(line)
                line.save()

        _recalculate_event_draft_totals(event_draft)

        from apps.documents.services import create_document_instance_from_hahitantsoa_event_draft

        create_document_instance_from_hahitantsoa_event_draft(
            event_draft=event_draft,
            template_key="hahitantsoa.proforma.v1",
            actor=event_draft.created_by,
        )

        return event_draft

    def to_representation(self, instance):
        from apps.material_package.projection import serialize_dossier_package_selections

        representation = super().to_representation(instance)
        representation["lines"] = HahitantsoaEventDraftLineSerializer(
            instance.lines.filter(is_deleted=False).select_related("inventory_item"),
            many=True,
        ).data
        representation["package_selections"] = serialize_dossier_package_selections(instance)
        representation["prerequisite_status"] = self.get_prerequisite_status(instance)
        return representation

    @extend_schema_field(HahitantsoaEventDraftPrerequisiteStatusSerializer)
    def get_prerequisite_status(self, instance):
        return HahitantsoaEventDraftPrerequisiteStatusSerializer.from_status(
            get_hahitantsoa_event_draft_prerequisite_status(event_draft=instance)
        ).data

    @transaction.atomic
    def update(self, instance, validated_data):
        instance = HahitantsoaEventDraft.objects.select_for_update().get(pk=instance.pk)
        try:
            assert_hahitantsoa_event_draft_mutable(event_draft=instance)
        except ReservationLifecycleStateError as error:
            raise serializers.ValidationError({"detail": str(error), "code": error.code}) from error
        signed = instance.contract_signed_at is not None
        signed_commercial_fields = (
            "customer",
            "event_name",
            "event_type",
            "start_at",
            "end_at",
            "venue_name",
            "location_details",
            "rental_type",
            "duration_option",
            "guest_count",
            "space_rental_amount",
            "logistics_amount",
            "total_amount",
            "required_deposit_amount",
            "service_notes",
        )
        if signed:
            changed = {
                field: "Une modification des conditions signées exige un avenant."
                for field in signed_commercial_fields
                if field in validated_data and validated_data[field] != getattr(instance, field)
            }
            if changed:
                raise serializers.ValidationError(changed)
            for field in signed_commercial_fields:
                validated_data.pop(field, None)
        if (
            "lines" in validated_data or "package_selections" in validated_data
        ) and instance.contract_signed_at is not None:
            raise serializers.ValidationError(
                {"lines": "Les articles d’un contrat signé doivent être modifiés par avenant."}
            )
        if "bare_rental_composition" in validated_data:
            if instance.status != "draft" or instance.contract_signed_at is not None:
                raise serializers.ValidationError(
                    {
                        "bare_rental_composition": (
                            "La composition ne peut être modifiée que sur un brouillon non signé."
                        )
                    }
                )
        lines_data = validated_data.pop("lines", None)
        package_selections_data = validated_data.pop("package_selections", None)
        new_reference = validated_data.pop("public_reference", None)
        old_reference = instance.public_reference

        old_rental_type = instance.rental_type
        requested_deposit_present = "required_deposit_amount" in validated_data
        requested_deposit = validated_data.get("required_deposit_amount")
        for field, value in validated_data.items():
            setattr(instance, field, value)
        terms = None
        if not signed and ("duration_option" in validated_data or "guest_count" in validated_data):
            terms = get_hahitantsoa_commercial_terms()
            instance.space_rental_amount = calculate_space_rental_amount(
                terms=terms,
                guest_count=instance.guest_count,
                duration_option=instance.duration_option,
            )
        if not signed and (
            requested_deposit_present
            or ("rental_type" in validated_data and instance.rental_type != old_rental_type)
        ):
            terms = terms or get_hahitantsoa_commercial_terms()
            expected_deposit = default_deposit_amount(
                terms=terms,
                rental_type=instance.rental_type,
            )
            if requested_deposit_present and requested_deposit != expected_deposit:
                raise serializers.ValidationError(
                    {
                        "required_deposit_amount": (
                            "Le versement contractuel requis doit correspondre aux "
                            "paramètres commerciaux applicables."
                        )
                    }
                )
            instance.required_deposit_amount = expected_deposit
        _validate_event_draft_model(instance)
        instance.save()

        if new_reference and new_reference != old_reference:
            from apps.hahitantsoa.reference_update import (
                update_hahitantsoa_event_draft_public_reference,
            )

            update_hahitantsoa_event_draft_public_reference(
                event_draft=instance,
                new_public_reference=new_reference,
                actor=instance.updated_by,
            )

        if package_selections_data is not None:
            from apps.material_package.services import apply_dossier_package_selections_and_lines

            apply_dossier_package_selections_and_lines(
                dossier=instance,
                package_quantities={
                    entry["package_id"]: entry["quantity"] for entry in package_selections_data
                },
                individual_lines_data=lines_data if lines_data is not None else [],
                actor=instance.updated_by,
            )
        elif lines_data is not None:
            if instance.package_selections.exists():
                raise serializers.ValidationError(
                    {
                        "package_selections": (
                            "Ce dossier contient des packs : transmettez package_selections "
                            "avec lines pour éviter de désynchroniser les composants."
                        )
                    }
                )
            event_draft_lines = HahitantsoaEventDraftLine.objects.filter(event_draft=instance)
            acting_user = instance.updated_by
            updated_at = timezone.now()
            requested_item_ids = {str(line_data["inventory_item"].id) for line_data in lines_data}
            event_draft_lines.filter(is_deleted=False).exclude(
                inventory_item_id__in=requested_item_ids
            ).update(
                is_deleted=True,
                deleted_at=updated_at,
                updated_by=acting_user,
                updated_at=updated_at,
            )

            existing_lines_by_item_id = {
                str(line.inventory_item_id): line
                for line in event_draft_lines.select_related("inventory_item").order_by(
                    "created_at", "id"
                )
            }
            for line_data in lines_data:
                inventory_item = line_data["inventory_item"]
                line = existing_lines_by_item_id.get(str(inventory_item.id))

                if line is None:
                    line_data.setdefault("unit_rental_price", inventory_item.rental_price or 0)
                    line = HahitantsoaEventDraftLine(
                        event_draft=instance,
                        created_by=acting_user,
                        updated_by=acting_user,
                        **line_data,
                    )
                    _validate_event_draft_model(line)
                    line.save()
                else:
                    line.quantity = line_data["quantity"]
                    line.notes = line_data.get("notes", "")
                    line.is_deleted = False
                    line.deleted_at = None
                    line.updated_by = acting_user
                    _validate_event_draft_model(
                        line, validate_unique=False, validate_constraints=False
                    )
                    line.save(
                        update_fields=[
                            "quantity",
                            "notes",
                            "is_deleted",
                            "deleted_at",
                            "updated_by",
                            "updated_at",
                        ]
                    )

        if not signed:
            _recalculate_event_draft_totals(instance)
        return instance


class HahitantsoaEventDraftConfirmationResultSerializer(serializers.Serializer):
    status = serializers.CharField()
    public_reference = serializers.CharField()
    blocked_item_count = serializers.IntegerField()
    event_draft = HahitantsoaEventDraftSerializer()

    @classmethod
    def from_result(cls, result: HahitantsoaEventDraftConfirmationResult):
        return cls(
            {
                "status": "confirmed",
                "public_reference": result.event_draft.public_reference,
                "blocked_item_count": result.blocked_item_count,
                "event_draft": result.event_draft,
            }
        )


class HahitantsoaVenueSerializer(serializers.ModelSerializer):
    class Meta:
        model = HahitantsoaVenue
        fields = (
            "id",
            "name",
            "type",
            "capacity",
            "active",
            "note",
            "price",
            "usage",
            "volet",
            "is_default",
        )
        read_only_fields = ("id",)


class HahitantsoaVenueCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = HahitantsoaVenue
        fields = (
            "id",
            "name",
            "type",
            "capacity",
            "active",
            "note",
            "price",
            "usage",
            "volet",
            "is_default",
        )
        read_only_fields = ("id",)


class HahitantsoaServiceSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source="get_category_display", read_only=True)
    pricing_type_display = serializers.CharField(source="get_pricing_type_display", read_only=True)

    class Meta:
        model = HahitantsoaService
        fields = (
            "id",
            "name",
            "category",
            "category_display",
            "pricing_type",
            "pricing_type_display",
            "desc",
            "price",
            "unit_label",
            "image_url",
            "features",
            "is_external_fee",
            "active",
        )
        read_only_fields = ("id", "category_display", "pricing_type_display")


class HahitantsoaServiceCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = HahitantsoaService
        fields = (
            "id",
            "name",
            "category",
            "pricing_type",
            "desc",
            "price",
            "unit_label",
            "image_url",
            "features",
            "is_external_fee",
            "active",
        )
        read_only_fields = ("id",)

    def validate_image_url(self, value: str) -> str:
        try:
            return validate_catalog_image_url(value)
        except ValueError as error:
            raise serializers.ValidationError(str(error)) from error


__all__ = [
    "HahitantsoaDiscoveryItemSerializer",
    "HahitantsoaEventDraftAmendmentRequestCreateSerializer",
    "HahitantsoaEventDraftAmendmentRequestAvailabilityPreviewSerializer",
    "HahitantsoaEventDraftAmendmentRequestLineSerializer",
    "HahitantsoaEventDraftAmendmentRequestLineCreateSerializer",
    "HahitantsoaEventDraftAmendmentRequestLineUpdateSerializer",
    "HahitantsoaEventDraftAmendmentRequestResultSerializer",
    "HahitantsoaEventDraftAmendmentRequestSerializer",
    "HahitantsoaEventDraftAmendmentRequestUpdateSerializer",
    "HahitantsoaSharedAvailabilityItemPreviewSerializer",
    "HahitantsoaSharedAvailabilityResponseSerializer",
    "HahitantsoaVenueOccupancyRequestSerializer",
    "HahitantsoaEventDraftAvailabilityLinePreviewSerializer",
    "HahitantsoaEventDraftAvailabilityPreviewSerializer",
    "HahitantsoaEventDraftAmendmentPreflightSerializer",
    "HahitantsoaEventDraftConfirmationPreflightSerializer",
    "HahitantsoaEventDraftConfirmationResultSerializer",
    "HahitantsoaEventCloseoutExecuteSerializer",
    "HahitantsoaEventCloseoutSummarySerializer",
    "HahitantsoaEventDraftLineSerializer",
    "HahitantsoaEventDraftSerializer",
    "ReservationAvailabilityPreviewRequestSerializer",
]

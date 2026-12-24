from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import generics, serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record_audit_event_on_commit
from apps.documents.models import DocumentInstance
from apps.documents.pdf import DocumentPDFGenerationError
from apps.documents.runtime import (
    HAHITANTSOA_EVENT_DRAFT_PREVIEW_TEMPLATE_KEYS,
    DocumentRuntimeGenerationError,
    preview_hahitantsoa_event_draft_document_html,
)
from apps.documents.selectors import list_document_instances_for_hahitantsoa_event_draft
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    generate_hahitantsoa_event_draft_document_instance_html,
    get_hahitantsoa_event_draft_document_instance_or_404,
)
from apps.hahitantsoa.commercial_terms import get_hahitantsoa_commercial_terms
from apps.hahitantsoa.models import (
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequest,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
    HahitantsoaService,
    HahitantsoaVenue,
    normalize_hahitantsoa_venue_key,
)
from apps.hahitantsoa.permissions import IsAuthenticatedHahitantsoaEventDraftBoundary
from apps.hahitantsoa.selectors import list_hahitantsoa_discovery_items
from apps.hahitantsoa.serializers import (
    HahitantsoaCommercialTermsSerializer,
    HahitantsoaDiscoveryItemSerializer,
    HahitantsoaEventCloseoutExecuteSerializer,
    HahitantsoaEventCloseoutSummarySerializer,
    HahitantsoaEventDraftAmendmentPreflightSerializer,
    HahitantsoaEventDraftAmendmentRequestApplySerializer,
    HahitantsoaEventDraftAmendmentRequestAvailabilityPreviewSerializer,
    HahitantsoaEventDraftAmendmentRequestCreateSerializer,
    HahitantsoaEventDraftAmendmentRequestLineCreateSerializer,
    HahitantsoaEventDraftAmendmentRequestLineSerializer,
    HahitantsoaEventDraftAmendmentRequestLineUpdateSerializer,
    HahitantsoaEventDraftAmendmentRequestResultSerializer,
    HahitantsoaEventDraftAmendmentRequestSerializer,
    HahitantsoaEventDraftAmendmentRequestUpdateSerializer,
    HahitantsoaEventDraftAvailabilityPreviewSerializer,
    HahitantsoaEventDraftCancelSerializer,
    HahitantsoaEventDraftConfirmationPreflightSerializer,
    HahitantsoaEventDraftConfirmationResultSerializer,
    HahitantsoaEventDraftDocumentInstanceCreateSerializer,
    HahitantsoaEventDraftDocumentInstanceGenerateSerializer,
    HahitantsoaEventDraftDocumentInstanceSerializer,
    HahitantsoaEventDraftSerializer,
    HahitantsoaEventDraftUpdateReferenceSerializer,
    HahitantsoaSharedAvailabilityResponseSerializer,
    HahitantsoaVenueOccupancyRequestSerializer,
    HahitantsoaVenueOccupancyResponseSerializer,
    ReservationAvailabilityPreviewRequestSerializer,
)
from apps.hahitantsoa.services import (
    apply_hahitantsoa_event_draft_amendment_request,
    assert_hahitantsoa_event_draft_mutable,
    cancel_hahitantsoa_event,
    confirm_hahitantsoa_event_draft,
    mark_hahitantsoa_event_draft_contract_signed,
    mark_hahitantsoa_event_draft_required_deposit_received,
    resume_hahitantsoa_event_draft,
)
from apps.identity.permissions import (
    HasCommercialTermsSettingsAccess,
    HasInventoryManagementAccess,
    HasLogisticsOperationAccess,
    HasReservationSensitiveAccess,
    HasSuperAdminAccess,
)
from apps.inventory.services import InventoryStockMovementError
from apps.reservations.confirmation import (
    ReservationConfirmationPreflightError,
    ReservationLifecycleError,
    ReservationLifecycleStateError,
)
from apps.reservations.periods import validate_reservation_period
from apps.reservations.serializers import LifecycleSummarySerializer


class HahitantsoaDiscoveryItemsAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=inline_serializer(
            name="HahitantsoaDiscoveryItemsResponse",
            fields={
                "items": HahitantsoaDiscoveryItemSerializer(many=True),
                "count": serializers.IntegerField(),
            },
        )
    )
    def get(self, request):
        items = list_hahitantsoa_discovery_items()
        serialized_items = HahitantsoaDiscoveryItemSerializer(items, many=True).data

        return Response(
            {
                "items": serialized_items,
                "count": len(serialized_items),
            }
        )


class HahitantsoaSharedAvailabilityAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=inline_serializer(
            name="HahitantsoaSharedAvailabilityResponse",
            fields={
                "items": HahitantsoaSharedAvailabilityResponseSerializer().fields["items"],
                "count": serializers.IntegerField(),
            },
        )
    )
    def get(self, request):
        request_serializer = ReservationAvailabilityPreviewRequestSerializer(
            data=request.query_params
        )
        request_serializer.is_valid(raise_exception=True)

        start_at = request_serializer.validated_data["start_at"]
        end_at = request_serializer.validated_data["end_at"]

        try:
            validate_reservation_period(start_at=start_at, end_at=end_at)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

        response_serializer = HahitantsoaSharedAvailabilityResponseSerializer.from_period(
            start_at=start_at,
            end_at=end_at,
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaVenueOccupancyAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        parameters=[
            OpenApiParameter("start_at", str, OpenApiParameter.QUERY, required=True),
            OpenApiParameter("end_at", str, OpenApiParameter.QUERY, required=True),
            OpenApiParameter("venue_name", str, OpenApiParameter.QUERY, required=False),
        ],
        responses=HahitantsoaVenueOccupancyResponseSerializer,
    )
    def get(self, request):
        request_serializer = HahitantsoaVenueOccupancyRequestSerializer(data=request.query_params)
        request_serializer.is_valid(raise_exception=True)

        start_at = request_serializer.validated_data["start_at"]
        end_at = request_serializer.validated_data["end_at"]
        venue_name = request_serializer.validated_data.get("venue_name")

        try:
            validate_reservation_period(start_at=start_at, end_at=end_at)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

        response_serializer = HahitantsoaVenueOccupancyResponseSerializer.from_period(
            start_at=start_at,
            end_at=end_at,
            venue_key=(
                normalize_hahitantsoa_venue_key(venue_name) if venue_name is not None else None
            ),
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaCommercialTermsAPIView(APIView):
    http_method_names = ["get", "put", "patch", "head", "options"]

    def get_permissions(self):
        if self.request.method in {"PUT", "PATCH"}:
            return [HasCommercialTermsSettingsAccess()]
        return [IsAuthenticated()]

    @extend_schema(responses=HahitantsoaCommercialTermsSerializer)
    def get(self, request):
        terms = get_hahitantsoa_commercial_terms()
        return Response(HahitantsoaCommercialTermsSerializer(terms).data)

    @extend_schema(
        request=HahitantsoaCommercialTermsSerializer,
        responses=HahitantsoaCommercialTermsSerializer,
    )
    @transaction.atomic
    def patch(self, request):
        terms = get_hahitantsoa_commercial_terms()
        serializer = HahitantsoaCommercialTermsSerializer(terms, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save(updated_by=request.user)
        record_audit_event_on_commit(
            actor=request.user,
            action="commercial_terms.updated",
            target_type="commercial_terms",
            target_id=str(instance.id),
            metadata={
                field: str(serializer.validated_data[field])
                if isinstance(serializer.validated_data[field], Decimal)
                else serializer.validated_data[field]
                for field in serializer.validated_data
            },
        )
        return Response(serializer.data)

    put = patch


def active_hahitantsoa_event_drafts():
    return (
        HahitantsoaEventDraft.objects.filter(is_deleted=False)
        .select_related("customer")
        .prefetch_related(
            Prefetch(
                "lines",
                queryset=HahitantsoaEventDraftLine.objects.filter(is_deleted=False).select_related(
                    "inventory_item"
                ),
            )
        )
        .order_by("-created_at", "public_reference")
    )


def visible_hahitantsoa_event_drafts(*, user):
    """Return active event drafts visible to the requesting user.

    All authenticated users sharing the Hahitantsoa event draft boundary permission
    can consult and update active dossiers (R8), preserving created_by for audit.
    Unauthenticated callers see none.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return active_hahitantsoa_event_drafts().none()
    return active_hahitantsoa_event_drafts()


class HahitantsoaEventDraftProformaRequestAPIView(APIView):
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    http_method_names = ["post", "options"]

    @extend_schema(request=None, responses={200: HahitantsoaEventDraftSerializer})
    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        from apps.common.proforma_requests import ProformaRequestError, register_proforma_request

        draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        try:
            draft = register_proforma_request(draft=draft, actor=request.user)
        except ProformaRequestError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(HahitantsoaEventDraftSerializer(draft, context={"request": request}).data)


class HahitantsoaEventDraftListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    serializer_class = HahitantsoaEventDraftSerializer

    def get_queryset(self):
        qs = visible_hahitantsoa_event_drafts(user=self.request.user).prefetch_related(
            "document_instances"
        )
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        customer = self.request.query_params.get("customer")
        if customer:
            qs = qs.filter(customer=customer)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class HahitantsoaEventDraftAvailabilityPreviewAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftAvailabilityPreviewSerializer)
    def get(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        response_serializer = HahitantsoaEventDraftAvailabilityPreviewSerializer.from_event_draft(
            event_draft=event_draft
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftConfirmationPreflightAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftConfirmationPreflightSerializer)
    def get(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        response_serializer = HahitantsoaEventDraftConfirmationPreflightSerializer.from_event_draft(
            event_draft=event_draft
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftAmendmentPreflightAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftAmendmentPreflightSerializer)
    def get(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        response_serializer = HahitantsoaEventDraftAmendmentPreflightSerializer.from_event_draft(
            event_draft=event_draft
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftAmendmentRequestListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    def _get_event_draft(self):
        from django.shortcuts import get_object_or_404

        return get_object_or_404(
            visible_hahitantsoa_event_drafts(user=self.request.user),
            pk=self.kwargs["event_draft_pk"],
        )

    def get_queryset(self):
        event_draft = self._get_event_draft()
        return (
            HahitantsoaEventDraftAmendmentRequest.objects.filter(event_draft=event_draft)
            .select_related("event_draft")
            .prefetch_related("lines__inventory_item")
            .order_by("created_at", "id")
        )

    def get_serializer_class(self):
        if self.request.method == "POST":
            return HahitantsoaEventDraftAmendmentRequestCreateSerializer
        return HahitantsoaEventDraftAmendmentRequestSerializer

    @extend_schema(
        responses={
            200: HahitantsoaEventDraftAmendmentRequestSerializer(many=True),
            201: HahitantsoaEventDraftAmendmentRequestResultSerializer,
        }
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=HahitantsoaEventDraftAmendmentRequestCreateSerializer,
        responses={201: HahitantsoaEventDraftAmendmentRequestResultSerializer},
    )
    def post(self, request, *args, **kwargs):
        event_draft = self._get_event_draft()
        serializer = self.get_serializer(
            data=request.data,
            context={
                "event_draft": event_draft,
                "actor": request.user,
            },
        )
        serializer.is_valid(raise_exception=True)

        try:
            amendment_request = serializer.save()
        except PermissionError as error:
            return Response(
                {"detail": str(error)},
                status=status.HTTP_403_FORBIDDEN,
            )
        except ReservationLifecycleStateError as error:
            return Response(
                {
                    "detail": str(error),
                    "code": getattr(error, "code", None),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = serializer.context["result"]
        payload = HahitantsoaEventDraftAmendmentRequestResultSerializer.from_result(result)
        headers = self.get_success_headers(
            HahitantsoaEventDraftAmendmentRequestSerializer(amendment_request).data
        )
        return Response(payload.data, status=status.HTTP_201_CREATED, headers=headers)


class HahitantsoaEventDraftAmendmentRequestRetrieveUpdateAPIView(generics.RetrieveUpdateAPIView):
    http_method_names = ["get", "put", "patch", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    lookup_field = "pk"

    def get_serializer_class(self):
        if self.request.method in {"PUT", "PATCH"}:
            return HahitantsoaEventDraftAmendmentRequestUpdateSerializer
        return HahitantsoaEventDraftAmendmentRequestSerializer

    def get_queryset(self):
        return (
            HahitantsoaEventDraftAmendmentRequest.objects.filter(
                event_draft__in=visible_hahitantsoa_event_drafts(user=self.request.user),
                event_draft_id=self.kwargs["event_draft_pk"],
            )
            .select_related("event_draft")
            .prefetch_related("lines__inventory_item")
            .order_by("created_at", "id")
        )

    @extend_schema(
        request=HahitantsoaEventDraftAmendmentRequestUpdateSerializer,
        responses={200: HahitantsoaEventDraftAmendmentRequestSerializer},
    )
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        payload = HahitantsoaEventDraftAmendmentRequestSerializer(serializer.instance)
        return Response(payload.data, status=status.HTTP_200_OK)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class HahitantsoaEventDraftAmendmentRequestApplyAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftAmendmentRequestApplySerializer)
    def post(self, request, event_draft_pk, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(
            visible_hahitantsoa_event_drafts(user=request.user), pk=event_draft_pk
        )
        amendment_request = get_object_or_404(
            HahitantsoaEventDraftAmendmentRequest.objects.filter(
                event_draft=event_draft
            ).prefetch_related("lines__inventory_item"),
            pk=pk,
        )
        try:
            result = apply_hahitantsoa_event_draft_amendment_request(
                event_draft=event_draft,
                amendment_request=amendment_request,
                actor=request.user,
            )
        except PermissionError as error:
            return Response({"detail": str(error)}, status=status.HTTP_403_FORBIDDEN)
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {"detail": str(error), "code": getattr(error, "code", None)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except (DocumentRuntimeGenerationError, DocumentPDFGenerationError) as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            HahitantsoaEventDraftAmendmentRequestApplySerializer(
                {"amendment_request": result.amendment_request}
            ).data,
            status=status.HTTP_200_OK,
        )


class HahitantsoaEventDraftAmendmentRequestLineListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    def _get_amendment_request(self):
        from django.shortcuts import get_object_or_404

        return get_object_or_404(
            HahitantsoaEventDraftAmendmentRequest.objects.filter(
                event_draft__in=visible_hahitantsoa_event_drafts(user=self.request.user),
                event_draft_id=self.kwargs["event_draft_pk"],
            ),
            pk=self.kwargs["amendment_request_pk"],
        )

    def get_queryset(self):
        amendment_request = self._get_amendment_request()
        return (
            HahitantsoaEventDraftAmendmentRequestLine.objects.filter(
                amendment_request=amendment_request,
                is_deleted=False,
            )
            .select_related("inventory_item", "amendment_request")
            .order_by("created_at", "id")
        )

    def get_serializer_class(self):
        if self.request.method == "POST":
            return HahitantsoaEventDraftAmendmentRequestLineCreateSerializer
        return HahitantsoaEventDraftAmendmentRequestLineSerializer

    @extend_schema(
        responses={
            200: HahitantsoaEventDraftAmendmentRequestLineSerializer(many=True),
            201: HahitantsoaEventDraftAmendmentRequestLineSerializer,
        }
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=HahitantsoaEventDraftAmendmentRequestLineCreateSerializer,
        responses={201: HahitantsoaEventDraftAmendmentRequestLineSerializer},
    )
    def post(self, request, *args, **kwargs):
        amendment_request = self._get_amendment_request()
        serializer = self.get_serializer(
            data=request.data,
            context={
                "amendment_request": amendment_request,
                "actor": request.user,
            },
        )
        serializer.is_valid(raise_exception=True)
        line = serializer.save()
        payload = HahitantsoaEventDraftAmendmentRequestLineSerializer(line)
        return Response(payload.data, status=status.HTTP_201_CREATED)


class HahitantsoaEventDraftAmendmentRequestAvailabilityPreflightAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftAmendmentRequestAvailabilityPreviewSerializer)
    def get(self, request, event_draft_pk, amendment_request_pk):
        from django.shortcuts import get_object_or_404

        amendment_request = get_object_or_404(
            HahitantsoaEventDraftAmendmentRequest.objects.filter(
                event_draft__in=visible_hahitantsoa_event_drafts(user=request.user),
                event_draft_id=event_draft_pk,
            ).select_related("event_draft"),
            pk=amendment_request_pk,
        )
        serializer_class = HahitantsoaEventDraftAmendmentRequestAvailabilityPreviewSerializer
        response_serializer = serializer_class.from_amendment_request(
            amendment_request=amendment_request
        )
        return Response(response_serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftAmendmentRequestLineRetrieveUpdateDestroyAPIView(
    generics.RetrieveUpdateDestroyAPIView
):
    http_method_names = ["get", "put", "patch", "delete", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    lookup_field = "pk"

    def get_queryset(self):
        return (
            HahitantsoaEventDraftAmendmentRequestLine.objects.filter(
                amendment_request__event_draft__in=visible_hahitantsoa_event_drafts(
                    user=self.request.user
                ),
                amendment_request__event_draft_id=self.kwargs["event_draft_pk"],
                amendment_request_id=self.kwargs["amendment_request_pk"],
                is_deleted=False,
            )
            .select_related("inventory_item", "amendment_request")
            .order_by("created_at", "id")
        )

    def get_serializer_class(self):
        if self.request.method in {"PUT", "PATCH"}:
            return HahitantsoaEventDraftAmendmentRequestLineUpdateSerializer
        return HahitantsoaEventDraftAmendmentRequestLineSerializer

    @extend_schema(
        request=HahitantsoaEventDraftAmendmentRequestLineUpdateSerializer,
        responses={200: HahitantsoaEventDraftAmendmentRequestLineSerializer},
    )
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        payload = HahitantsoaEventDraftAmendmentRequestLineSerializer(serializer.instance)
        return Response(payload.data, status=status.HTTP_200_OK)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    def perform_destroy(self, instance):
        if instance.amendment_request.status != "draft":
            from rest_framework.exceptions import ValidationError

            raise ValidationError("An applied amendment request is immutable.")
        instance.is_deleted = True
        instance.deleted_at = timezone.now()
        instance.updated_by = self.request.user
        instance.save(update_fields=["is_deleted", "deleted_at", "updated_by", "updated_at"])


class HahitantsoaEventDraftConfirmAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(responses=HahitantsoaEventDraftConfirmationResultSerializer)
    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)

        try:
            result = confirm_hahitantsoa_event_draft(event_draft=event_draft, actor=request.user)
        except PermissionError as error:
            return Response(
                {"detail": str(error)},
                status=status.HTTP_403_FORBIDDEN,
            )
        except ReservationConfirmationPreflightError as error:
            return Response(
                {
                    "detail": str(error),
                    "code": error.code,
                    "blockers": error.blockers,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {
                    "detail": str(error),
                    "code": getattr(error, "code", None),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        payload = HahitantsoaEventDraftConfirmationResultSerializer.from_result(result)
        return Response(payload.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftCancelAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        request=HahitantsoaEventDraftCancelSerializer,
        responses={
            200: HahitantsoaEventDraftSerializer,
            400: serializers.Serializer,
            403: serializers.Serializer,
            404: serializers.Serializer,
        },
    )
    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(active_hahitantsoa_event_drafts(), pk=pk)
        serializer = HahitantsoaEventDraftCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            cancelled_event = cancel_hahitantsoa_event(
                event_draft=event_draft,
                actor=request.user,
                reason=serializer.validated_data["reason"],
                cancelled_by_provider=serializer.validated_data.get("cancelled_by_provider", False),
            )
        except PermissionError as error:
            return Response({"detail": str(error)}, status=status.HTTP_403_FORBIDDEN)
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {"detail": str(error), "code": getattr(error, "code", None)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            HahitantsoaEventDraftSerializer(cancelled_event).data,
            status=status.HTTP_200_OK,
        )


class HahitantsoaEventDraftResumeAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        responses={
            200: HahitantsoaEventDraftSerializer,
            400: serializers.Serializer,
            403: serializers.Serializer,
            404: serializers.Serializer,
        },
    )
    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(active_hahitantsoa_event_drafts(), pk=pk)

        try:
            resumed_event = resume_hahitantsoa_event_draft(
                event_draft=event_draft,
                actor=request.user,
            )
        except PermissionError as error:
            return Response({"detail": str(error)}, status=status.HTTP_403_FORBIDDEN)
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {"detail": str(error), "code": getattr(error, "code", None)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            HahitantsoaEventDraftSerializer(resumed_event).data,
            status=status.HTTP_200_OK,
        )


class HahitantsoaEventDraftMarkRequiredDepositReceivedAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        try:
            marked_draft = mark_hahitantsoa_event_draft_required_deposit_received(
                event_draft=event_draft,
                actor=request.user,
                auto_confirm=True,
            )
        except PermissionError as error:
            return Response({"detail": str(error)}, status=status.HTTP_403_FORBIDDEN)
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {"detail": str(error), "code": getattr(error, "code", None)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "status": marked_draft.status,
                "public_reference": marked_draft.public_reference,
                "event_draft": HahitantsoaEventDraftSerializer(marked_draft).data,
            },
            status=status.HTTP_200_OK,
        )


class HahitantsoaEventDraftMarkContractSignedAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    def post(self, request, pk):
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        try:
            marked_draft = mark_hahitantsoa_event_draft_contract_signed(
                event_draft=event_draft,
                actor=request.user,
            )
        except PermissionError as error:
            return Response({"detail": str(error)}, status=status.HTTP_403_FORBIDDEN)
        except (ReservationLifecycleStateError, ReservationLifecycleError) as error:
            return Response(
                {"detail": str(error), "code": getattr(error, "code", None)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "status": marked_draft.status,
                "public_reference": marked_draft.public_reference,
                "event_draft": HahitantsoaEventDraftSerializer(marked_draft).data,
            },
            status=status.HTTP_200_OK,
        )


class HahitantsoaEventDraftCloseoutSummaryAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(responses=HahitantsoaEventCloseoutSummarySerializer)
    def get(self, request, pk):
        from dataclasses import asdict

        from django.shortcuts import get_object_or_404

        from apps.hahitantsoa.closeout import get_hahitantsoa_closeout_summary

        event_draft = get_object_or_404(active_hahitantsoa_event_drafts(), pk=pk)
        summary = get_hahitantsoa_closeout_summary(event_draft_id=str(event_draft.id))
        if summary is None:
            return Response(
                {"detail": "Hahitantsoa event draft not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(HahitantsoaEventCloseoutSummarySerializer(asdict(summary)).data)


class HahitantsoaEventDraftLifecycleAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(responses=LifecycleSummarySerializer)
    def get(self, request, pk):
        from dataclasses import asdict

        from django.shortcuts import get_object_or_404

        from apps.hahitantsoa.lifecycle import get_hahitantsoa_lifecycle_summary

        event_draft = get_object_or_404(active_hahitantsoa_event_drafts(), pk=pk)
        return Response(
            LifecycleSummarySerializer(
                asdict(get_hahitantsoa_lifecycle_summary(event_draft=event_draft))
            ).data
        )


class HahitantsoaEventDraftCloseoutExecuteAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        request=HahitantsoaEventCloseoutExecuteSerializer,
        responses={
            200: HahitantsoaEventCloseoutSummarySerializer,
            400: serializers.Serializer,
            404: serializers.Serializer,
        },
    )
    def post(self, request, pk):
        from dataclasses import asdict

        from django.shortcuts import get_object_or_404

        from apps.hahitantsoa.closeout import (
            HahitantsoaCloseoutValidationError,
            closeout_hahitantsoa_event_draft,
        )

        event_draft = get_object_or_404(active_hahitantsoa_event_drafts(), pk=pk)
        request_serializer = HahitantsoaEventCloseoutExecuteSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)
        try:
            summary = closeout_hahitantsoa_event_draft(
                event_draft=event_draft,
                actor=request.user,
                idempotency_key=request.headers.get("Idempotency-Key", ""),
                signature_exception_reason=request_serializer.validated_data.get(
                    "signature_exception_reason", ""
                ),
            )
        except HahitantsoaCloseoutValidationError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=(
                    status.HTTP_409_CONFLICT
                    if error.code == "closeout_idempotency_key_mismatch"
                    else status.HTTP_400_BAD_REQUEST
                ),
            )
        return Response(HahitantsoaEventCloseoutSummarySerializer(asdict(summary)).data)


class HahitantsoaEventDraftDocumentInstanceListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    def get_serializer_class(self):
        if self.request.method.lower() == "post":
            return HahitantsoaEventDraftDocumentInstanceCreateSerializer
        return HahitantsoaEventDraftDocumentInstanceSerializer

    def get_event_draft(self) -> HahitantsoaEventDraft:
        from django.shortcuts import get_object_or_404

        return get_object_or_404(
            visible_hahitantsoa_event_drafts(user=self.request.user),
            pk=self.kwargs["pk"],
        )

    def get_queryset(self):
        return list_document_instances_for_hahitantsoa_event_draft(
            hahitantsoa_event_draft=self.get_event_draft()
        )

    @extend_schema(
        responses=HahitantsoaEventDraftDocumentInstanceSerializer(many=True),
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=HahitantsoaEventDraftDocumentInstanceCreateSerializer,
        responses={201: HahitantsoaEventDraftDocumentInstanceSerializer},
    )
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        event_draft = self.get_event_draft()
        from apps.documents.commercial import CommercialDocumentContextError

        try:
            with transaction.atomic():
                from apps.documents.contract_workflow import (
                    requires_bound_contract_generation_for_template,
                )

                template_key = serializer.validated_data["template_key"]
                locked_draft = event_draft.__class__.objects.select_for_update().get(
                    pk=event_draft.pk
                )
                if requires_bound_contract_generation_for_template(
                    template_key=template_key,
                    draft=locked_draft,
                ):
                    return Response(
                        {
                            "detail": "Le contrat doit être généré par le parcours versionné.",
                            "code": "bound_contract_generation_required",
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                instance = create_document_instance_from_hahitantsoa_event_draft(
                    event_draft=locked_draft,
                    template_key=template_key,
                    actor=request.user,
                    notes=serializer.validated_data.get("notes", ""),
                    proforma_validity_days=serializer.validated_data.get("proforma_validity_days"),
                    bank_profile=serializer.validated_data.get("bank_profile"),
                    document_date=serializer.validated_data.get("document_date"),
                )
                if serializer.validated_data["template_key"] == "hahitantsoa.delivery_note.v1":
                    checklist_exists = DocumentInstance.objects.filter(
                        hahitantsoa_event_draft=event_draft,
                        template_key="hahitantsoa.preparation_sheet.v1",
                        effective_contract_application_id=instance.effective_contract_application_id,
                        status__in=("prepared", "generated", "issued"),
                    ).exists()
                    if not checklist_exists:
                        create_document_instance_from_hahitantsoa_event_draft(
                            event_draft=event_draft,
                            template_key="hahitantsoa.preparation_sheet.v1",
                            actor=request.user,
                            notes="Checklist manuelle Hahitantsoa associée au bon de livraison.",
                            bank_profile=serializer.validated_data.get("bank_profile"),
                        )
        except CommercialDocumentContextError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            HahitantsoaEventDraftDocumentInstanceSerializer(instance).data,
            status=status.HTTP_201_CREATED,
        )


class HahitantsoaEventDraftDocumentPreviewAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="template_key",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
            )
        ],
        responses={200: str, 400: serializers.Serializer},
    )
    def get(self, request, pk):
        template_key = request.query_params.get("template_key", "")
        if template_key not in HAHITANTSOA_EVENT_DRAFT_PREVIEW_TEMPLATE_KEYS:
            return Response(
                {
                    "detail": "template_key is not available for Hahitantsoa draft preview.",
                    "code": "hahitantsoa_document_preview_template_not_supported",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        from apps.documents.authorization import DOCUMENT_BLOCKER_MESSAGES, document_action_blocker

        blocker = document_action_blocker(event_draft, template_key)
        if blocker:
            return Response(
                {"detail": DOCUMENT_BLOCKER_MESSAGES[blocker], "code": blocker},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            html_content = preview_hahitantsoa_event_draft_document_html(
                event_draft=event_draft,
                template_key=template_key,
            )
        except DocumentRuntimeGenerationError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return HttpResponse(
            html_content,
            content_type="text/html; charset=utf-8",
            headers={"Cache-Control": "private, no-store, no-transform"},
        )


class HahitantsoaEventDraftDocumentInstanceRetrieveAPIView(generics.RetrieveAPIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    serializer_class = HahitantsoaEventDraftDocumentInstanceSerializer
    lookup_field = "id"

    def get_object(self):
        from django.http import Http404
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(
            visible_hahitantsoa_event_drafts(user=self.request.user),
            pk=self.kwargs["pk"],
        )
        try:
            return get_hahitantsoa_event_draft_document_instance_or_404(
                event_draft=event_draft,
                document_instance_id=self.kwargs["id"],
            )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")


class HahitantsoaEventDraftDocumentInstanceGenerateAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]

    @extend_schema(
        request=None,
        responses={
            200: HahitantsoaEventDraftDocumentInstanceGenerateSerializer,
            400: serializers.Serializer,
        },
    )
    def post(self, request, pk, id):
        from django.http import Http404
        from django.shortcuts import get_object_or_404

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        try:
            instance = generate_hahitantsoa_event_draft_document_instance_html(
                event_draft=event_draft,
                document_instance_id=id,
                actor=request.user,
            )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except DocumentRuntimeGenerationError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = HahitantsoaEventDraftDocumentInstanceGenerateSerializer(
            {
                "id": instance.id,
                "status": instance.status,
                "content_checksum": instance.content_checksum,
                "storage_path": instance.storage_path,
                "generated_content_size_bytes": instance.generated_content_size_bytes,
            }
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftDocumentInstanceGeneratePdfAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasLogisticsOperationAccess]

    @transaction.atomic
    def post(self, request, pk, id):
        from django.http import Http404
        from django.shortcuts import get_object_or_404

        from apps.documents.pdf import DocumentPDFGenerationError
        from apps.documents.serializers import DocumentInstancePDFSerializer
        from apps.documents.services import (
            ensure_hahitantsoa_preparation_document,
            generate_document_instance_pdf,
            get_hahitantsoa_event_draft_document_instance_or_404,
        )
        from apps.inventory.services import issue_delivery_note_stock

        event_draft = get_object_or_404(visible_hahitantsoa_event_drafts(user=request.user), pk=pk)
        try:
            instance = get_hahitantsoa_event_draft_document_instance_or_404(
                event_draft=event_draft,
                document_instance_id=id,
            )
            from apps.documents.services import require_private_document_actor

            require_private_document_actor(actor=request.user, document_instance=instance)
            instance = generate_document_instance_pdf(
                document_instance=instance,
                actor=request.user,
            )
            if instance.template_key == "hahitantsoa.delivery_note.v1":
                ensure_hahitantsoa_preparation_document(
                    event_draft=event_draft,
                    actor=request.user,
                )
                issue_delivery_note_stock(document_instance=instance, actor=request.user)
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except DocumentPDFGenerationError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except InventoryStockMovementError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = DocumentInstancePDFSerializer(
            {
                "id": instance.id,
                "status": instance.status,
                "pdf_storage_path": instance.pdf_storage_path,
                "pdf_generated_at": instance.pdf_generated_at,
                "pdf_content_checksum": instance.pdf_content_checksum,
            }
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


class HahitantsoaEventDraftRetrieveUpdateAPIView(generics.RetrieveUpdateDestroyAPIView):
    http_method_names = ["get", "put", "patch", "delete", "head", "options"]
    permission_classes = [IsAuthenticatedHahitantsoaEventDraftBoundary]
    serializer_class = HahitantsoaEventDraftSerializer
    lookup_field = "pk"

    def get_permissions(self):
        if self.request.method == "DELETE":
            return [HasSuperAdminAccess()]
        return [IsAuthenticatedHahitantsoaEventDraftBoundary()]

    def get_queryset(self):
        return visible_hahitantsoa_event_drafts(user=self.request.user)

    def _lifecycle_error_response(self, error: ReservationLifecycleStateError) -> Response:
        return Response(
            {
                "detail": str(error),
                "code": getattr(error, "code", None),
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    def update(self, request, *args, **kwargs):
        instance = self.get_object()

        try:
            assert_hahitantsoa_event_draft_mutable(event_draft=instance)
        except ReservationLifecycleStateError as error:
            return self._lifecycle_error_response(error)

        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    @extend_schema(responses={204: None})
    def delete(self, request, *args, **kwargs):
        return self.destroy(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()

        try:
            assert_hahitantsoa_event_draft_mutable(event_draft=instance)
        except ReservationLifecycleStateError as error:
            return self._lifecycle_error_response(error)

        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @transaction.atomic
    def perform_destroy(self, instance):
        deleted_at = timezone.now()
        instance.lines.filter(is_deleted=False).update(
            is_deleted=True,
            deleted_at=deleted_at,
            updated_by=self.request.user,
            updated_at=deleted_at,
        )
        instance.is_deleted = True
        instance.deleted_at = deleted_at
        instance.updated_by = self.request.user
        instance.save(update_fields=["is_deleted", "deleted_at", "updated_by", "updated_at"])


class HahitantsoaEventDraftUpdateReferenceAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["post", "head", "options"]

    @extend_schema(
        request=HahitantsoaEventDraftUpdateReferenceSerializer,
        responses={200: HahitantsoaEventDraftSerializer},
    )
    def post(self, request, pk):
        from django.core.exceptions import ValidationError
        from django.shortcuts import get_object_or_404

        from apps.hahitantsoa.reference_update import (
            update_hahitantsoa_event_draft_public_reference,
        )

        event_draft = get_object_or_404(
            visible_hahitantsoa_event_drafts(user=request.user),
            pk=pk,
        )
        serializer = HahitantsoaEventDraftUpdateReferenceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated_event = update_hahitantsoa_event_draft_public_reference(
                event_draft=event_draft,
                new_public_reference=serializer.validated_data["public_reference"],
                actor=request.user,
            )
        except ValidationError as error:
            message = error.message if hasattr(error, "message") else str(error)
            return Response({"detail": message}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            HahitantsoaEventDraftSerializer(updated_event).data, status=status.HTTP_200_OK
        )


class HahitantsoaVenueListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        if self.request.method.lower() == "post":
            return [HasInventoryManagementAccess()]
        return super().get_permissions()

    def get_serializer_class(self):
        if self.request.method.lower() == "post":
            from apps.hahitantsoa.serializers import HahitantsoaVenueCreateSerializer

            return HahitantsoaVenueCreateSerializer
        from apps.hahitantsoa.serializers import HahitantsoaVenueSerializer

        return HahitantsoaVenueSerializer

    def get_queryset(self):
        return HahitantsoaVenue.objects.all()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)


class HahitantsoaVenueRetrieveUpdateAPIView(generics.RetrieveUpdateAPIView):
    http_method_names = ["get", "patch", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        if self.request.method.lower() == "patch":
            return [HasInventoryManagementAccess()]
        return super().get_permissions()

    lookup_field = "pk"

    def get_serializer_class(self):
        if self.request.method.lower() == "patch":
            from apps.hahitantsoa.serializers import HahitantsoaVenueCreateSerializer

            return HahitantsoaVenueCreateSerializer
        from apps.hahitantsoa.serializers import HahitantsoaVenueSerializer

        return HahitantsoaVenueSerializer

    def get_queryset(self):
        return HahitantsoaVenue.objects.all()

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class HahitantsoaServiceListCreateAPIView(generics.ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        if self.request.method.lower() == "post":
            return [HasInventoryManagementAccess()]
        return super().get_permissions()

    def get_serializer_class(self):
        if self.request.method.lower() == "post":
            from apps.hahitantsoa.serializers import HahitantsoaServiceCreateSerializer

            return HahitantsoaServiceCreateSerializer
        from apps.hahitantsoa.serializers import HahitantsoaServiceSerializer

        return HahitantsoaServiceSerializer

    def get_queryset(self):
        queryset = HahitantsoaService.objects.all()
        category = self.request.query_params.get("category")
        if category:
            queryset = queryset.filter(category=category)
        active = self.request.query_params.get("active")
        if active is not None:
            queryset = queryset.filter(active=active.lower() in ("true", "1"))
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)


class HahitantsoaServiceRetrieveUpdateDestroyAPIView(generics.RetrieveUpdateDestroyAPIView):
    http_method_names = ["get", "patch", "delete", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        if self.request.method.lower() in ("patch", "delete"):
            return [HasInventoryManagementAccess()]
        return super().get_permissions()

    lookup_field = "pk"

    def get_serializer_class(self):
        if self.request.method.lower() == "patch":
            from apps.hahitantsoa.serializers import HahitantsoaServiceCreateSerializer

            return HahitantsoaServiceCreateSerializer
        from apps.hahitantsoa.serializers import HahitantsoaServiceSerializer

        return HahitantsoaServiceSerializer

    def get_queryset(self):
        return HahitantsoaService.objects.all()

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

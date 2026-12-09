import logging

from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record_audit_event_on_commit
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.permissions import (
    HasReservationSensitiveAccess,
    HasSupportManagementAccess,
)
from apps.notifications.models import BugReport, PaymentReminderDispatch
from apps.notifications.selectors import visible_bug_reports, visible_notifications
from apps.notifications.serializers import (
    BugReportSerializer,
    BugReportStatusSerializer,
    PaymentReminderDispatchCreateSerializer,
    PaymentReminderDispatchSerializer,
    SystemNotificationMarkReadSerializer,
    SystemNotificationSerializer,
)
from apps.notifications.services import (
    build_payment_reminder_for_dispatch,
    prepare_payment_reminder_dispatch,
)
from apps.reservations.models import ReservationDraft

logger = logging.getLogger(__name__)


class SystemNotificationListAPIView(generics.ListAPIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]
    serializer_class = SystemNotificationSerializer

    def get_queryset(self):
        qs = visible_notifications(actor=self.request.user)
        unread_only = self.request.query_params.get("unread_only")
        if unread_only == "true":
            qs = qs.filter(is_read=False)
        return qs


class BugReportListCreateAPIView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = BugReportSerializer

    def get_queryset(self):
        return visible_bug_reports(actor=self.request.user)

    def perform_create(self, serializer):
        report = serializer.save(reporter=self.request.user)
        logger.info(
            "bug_report_created report_id=%s reporter_id=%s severity=%s correlation_id=%s",
            report.id,
            self.request.user.id,
            report.severity,
            report.correlation_id or "-",
        )


class BugReportStatusAPIView(APIView):
    http_method_names = ["patch", "head", "options"]
    permission_classes = [IsAuthenticated, HasSupportManagementAccess]

    def patch(self, request, id):
        report = get_object_or_404(BugReport.objects.select_related("reporter"), pk=id)
        serializer = BugReportStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        report.status = serializer.validated_data["status"]
        report.save(update_fields=["status", "updated_at"])
        logger.info(
            "bug_report_status_updated report_id=%s updated_by_id=%s status=%s",
            report.id,
            request.user.id,
            report.status,
        )
        record_audit_event_on_commit(
            actor=request.user,
            action="bug_report.status_updated",
            target_type="BugReport",
            target_id=str(report.id),
            metadata={"status": report.status},
        )
        return Response(BugReportSerializer(report).data)


class SystemNotificationMarkReadAPIView(APIView):
    http_method_names = ["patch", "head", "options"]
    permission_classes = [IsAuthenticated]

    def patch(self, request, id):
        from django.shortcuts import get_object_or_404

        notification = get_object_or_404(
            visible_notifications(actor=request.user),
            pk=id,
        )
        serializer = SystemNotificationMarkReadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        notification.is_read = serializer.validated_data["is_read"]
        notification.save(update_fields=["is_read", "updated_at"])
        return Response(SystemNotificationSerializer(notification).data)


class SystemNotificationMarkAllReadAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        count = visible_notifications(actor=request.user).filter(is_read=False).update(is_read=True)
        return Response({"marked_read": count}, status=status.HTTP_200_OK)


class PaymentReminderDispatchCreateAPIView(APIView):
    """Prepare an auditable reminder draft; never sends an external message."""

    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    def post(self, request):
        serializer = PaymentReminderDispatchCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation_id = serializer.validated_data.get("reservation_draft_id")
        hahitantsoa_id = serializer.validated_data.get("hahitantsoa_event_draft_id")
        if bool(reservation_id) == bool(hahitantsoa_id):
            return Response(
                {"detail": "Provide exactly one business draft.", "code": "single_draft_required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        reservation = (
            ReservationDraft.objects.select_related("customer")
            .filter(id=reservation_id, is_deleted=False, customer__is_deleted=False)
            .first()
            if reservation_id
            else None
        )
        event = (
            HahitantsoaEventDraft.objects.select_related("customer")
            .filter(id=hahitantsoa_id, is_deleted=False, customer__is_deleted=False)
            .first()
            if hahitantsoa_id
            else None
        )
        if reservation is None and event is None:
            return Response(
                {"detail": "Business draft not found."}, status=status.HTTP_404_NOT_FOUND
            )
        dispatch = prepare_payment_reminder_dispatch(
            actor=request.user,
            reservation_draft=reservation,
            hahitantsoa_event_draft=event,
            reminder_key=serializer.validated_data["reminder_key"],
        )
        return self._response(dispatch, status_code=status.HTTP_201_CREATED)

    @staticmethod
    def _response(dispatch, *, status_code=status.HTTP_200_OK):
        # Reload to avoid returning an old customer or payment snapshot after preparation.
        dispatch.refresh_from_db()
        draft = dispatch.reservation_draft or dispatch.hahitantsoa_event_draft
        if draft.is_deleted or draft.customer.is_deleted:
            return Response(
                {"detail": "Business draft not found."}, status=status.HTTP_404_NOT_FOUND
            )
        reminder = build_payment_reminder_for_dispatch(dispatch=dispatch)
        current_url = reminder.whatsapp_url or ""
        if dispatch.message != reminder.message or dispatch.whatsapp_url != current_url:
            return Response(
                {
                    "detail": (
                        "Ce rappel n'est plus à jour. Préparez un nouveau rappel "
                        "depuis le dossier avant tout envoi."
                    ),
                    "code": "payment_reminder_stale",
                },
                status=status.HTTP_409_CONFLICT,
            )
        payload = {
            **PaymentReminderDispatchSerializer(dispatch).data,
            "reminder": {
                "business_scope": reminder.business_scope,
                "draft_id": reminder.draft_id,
                "reference": reminder.reference,
                "customer_name": reminder.customer_name,
                "customer_phone": reminder.customer_phone,
                "event_label": reminder.event_label,
                "start_at": reminder.start_at,
                "end_at": reminder.end_at,
                "confirmed_payment_count": reminder.confirmed_payment_count,
                "confirmed_amount": str(reminder.confirmed_amount),
                "refunded_amount": str(reminder.refunded_amount),
                "net_amount": str(reminder.net_amount),
                "payments": reminder.payments,
                "message": reminder.message,
                "whatsapp_url": reminder.whatsapp_url,
                "whatsapp_available": reminder.whatsapp_url is not None,
            },
        }
        return Response(payload, status=status_code)


class PaymentReminderDispatchDetailAPIView(APIView):
    """Read one operator-prepared reminder draft for an authorized actor."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    def get(self, request, id):
        dispatch = get_object_or_404(
            PaymentReminderDispatch.objects.select_related(
                "reservation_draft",
                "hahitantsoa_event_draft",
                "prepared_by",
            ),
            pk=id,
        )
        return PaymentReminderDispatchCreateAPIView._response(dispatch)

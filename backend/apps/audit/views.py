from math import ceil

from rest_framework import generics
from rest_framework.response import Response

from apps.identity.permissions import HasReservationSensitiveAccess

from .models import AuditEvent
from .selectors import filter_audit_events
from .serializers import AuditEventSerializer

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


def _parse_positive_int(raw: str | None, *, default: int, maximum: int | None = None) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except TypeError, ValueError:
        return default
    if value < 1:
        return default
    if maximum is not None and value > maximum:
        return maximum
    return value


class AuditEventListAPIView(generics.ListAPIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]
    serializer_class = AuditEventSerializer

    def get_queryset(self):
        return filter_audit_events(
            action=self.request.query_params.get("action"),
            target_type=self.request.query_params.get("target_type"),
            target_id=self.request.query_params.get("target_id"),
            actor_id=self.request.query_params.get("actor_id"),
            created_after=self.request.query_params.get("created_after"),
            created_before=self.request.query_params.get("created_before"),
            search=self.request.query_params.get("search"),
        )

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        # Opt-in pagination keeps existing unpaginated API callers backwards-compatible.
        if "page" in request.query_params or "page_size" in request.query_params:
            page_size = _parse_positive_int(
                request.query_params.get("page_size"),
                default=_DEFAULT_PAGE_SIZE,
                maximum=_MAX_PAGE_SIZE,
            )
            page = _parse_positive_int(request.query_params.get("page"), default=1)
            total = queryset.count()
            total_pages = max(1, ceil(total / page_size))
            if page > total_pages:
                page = total_pages
            offset = (page - 1) * page_size
            serializer = self.get_serializer(queryset[offset : offset + page_size], many=True)
            return Response(
                {
                    "count": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                    "results": serializer.data,
                }
            )
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)


class AuditEventRetrieveAPIView(generics.RetrieveAPIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]
    serializer_class = AuditEventSerializer
    lookup_field = "id"

    def get_queryset(self):
        return AuditEvent.objects.select_related("actor").order_by("-created_at", "-id")

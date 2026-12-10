"""Feature-gated, role-restricted current contract financial read API."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.billing.current_contract_finance import get_current_contract_finance
from apps.billing.financial_snapshot import FinancialSnapshotUnavailable
from apps.identity.permissions import (
    HasFinancialOperationAccess,
    HasReservationSensitiveAccess,
)


class CommercialLedgerCreditNoteSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.CharField()
    amount = serializers.CharField()
    document_id = serializers.UUIDField(allow_null=True)
    application_id = serializers.UUIDField(allow_null=True)


class CommercialLedgerInvoiceSerializer(CommercialLedgerCreditNoteSerializer):
    corrected_invoice_id = serializers.UUIDField(allow_null=True)
    credit_notes = CommercialLedgerCreditNoteSerializer(many=True)


class CommercialLedgerSerializer(serializers.Serializer):
    requires_review = serializers.BooleanField()
    invoices = CommercialLedgerInvoiceSerializer(many=True)


class CurrentContractFinanceSerializer(serializers.Serializer):
    scope = serializers.ChoiceField(choices=["titan", "hahitantsoa"])
    dossier_id = serializers.UUIDField()
    application_id = serializers.UUIDField(allow_null=True)
    revision = serializers.IntegerField(allow_null=True)
    state = serializers.ChoiceField(choices=["available", "unversioned", "requires_review"])
    effective_contract_total = serializers.CharField(allow_null=True)
    commercial_received = serializers.CharField(allow_null=True)
    executed_commercial_refunds = serializers.CharField(allow_null=True)
    pending_billing_refunds = serializers.CharField(allow_null=True)
    commercial_net = serializers.CharField(allow_null=True)
    remaining_due = serializers.CharField(allow_null=True)
    overpayment = serializers.CharField(allow_null=True)
    caution_received = serializers.CharField(allow_null=True)
    night_security_received = serializers.CharField(allow_null=True)
    accounting_ledger = CommercialLedgerSerializer()


class CurrentContractFinanceAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess, HasFinancialOperationAccess]
    http_method_names = ["get", "head", "options"]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    @extend_schema(responses=CurrentContractFinanceSerializer)
    def get(self, request, scope, dossier_id):
        if (
            getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True
            or scope not in {"titan", "hahitantsoa"}
        ):
            raise Http404()
        try:
            payload = get_current_contract_finance(
                scope=scope, dossier_id=dossier_id, actor=request.user
            )
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return Response(status=status.HTTP_403_FORBIDDEN)
        except FinancialSnapshotUnavailable:
            return Response(
                {"detail": "Lecture financière cohérente indisponible."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except (ValueError, ArithmeticError, KeyError, IndexError, TypeError):
            return Response(
                {"detail": "Position commerciale non vérifiable."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(CurrentContractFinanceSerializer(payload).data)

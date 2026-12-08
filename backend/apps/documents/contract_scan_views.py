"""Staff-only paper scan qualification API; disabled until explicit deployment approval."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.documents.contract_initial_application import apply_initial_approved_paper_contract
from apps.documents.contract_scan_review import (
    inspect_paper_scan_for_review,
    list_paper_scan_targets,
    review_paper_contract_scan,
)
from apps.identity.permissions import HasReservationSensitiveAccess


class ContractScanReviewInputSerializer(serializers.Serializer):
    expected_scan_sha256 = serializers.RegexField(r"^[0-9a-f]{64}$")
    expected_proposal_sha256 = serializers.RegexField(r"^[0-9a-f]{64}$")
    approved = serializers.BooleanField()
    compared_all_pages = serializers.BooleanField()
    signer_identity_checked = serializers.BooleanField()
    review_note = serializers.CharField(max_length=2000, allow_blank=False)


class ContractScanReviewResultSerializer(serializers.Serializer):
    proposal_id = serializers.UUIDField()
    revision = serializers.IntegerField()
    proposal_sha256 = serializers.CharField()
    unsigned_document_id = serializers.UUIDField()
    unsigned_pdf_sha256 = serializers.CharField()
    attachment_id = serializers.UUIDField()
    scan_sha256 = serializers.CharField()
    scan_size_bytes = serializers.IntegerField()
    can_review = serializers.BooleanField()
    review_id = serializers.UUIDField(allow_null=True)
    review_status = serializers.ChoiceField(choices=["pending", "approved", "rejected"])
    can_apply_initial = serializers.BooleanField()
    application_receipt_id = serializers.UUIDField(allow_null=True)


class ContractScanReviewAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["get", "post", "head", "options"]

    def _scope_args(self, request, scope, dossier_id, proposal_id, attachment_id):
        if getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True:
            raise Http404()
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        return {
            "scope": scope,
            "dossier_id": dossier_id,
            "proposal_id": proposal_id,
            "attachment_id": attachment_id,
            "actor": request.user,
        }

    def _response(self, payload, status_code=status.HTTP_200_OK):
        response = Response(payload, status=status_code)
        response["Cache-Control"] = "private, no-store"
        return response

    @extend_schema(responses=ContractScanReviewResultSerializer)
    def get(self, request, scope, dossier_id, proposal_id, attachment_id):
        args = self._scope_args(request, scope, dossier_id, proposal_id, attachment_id)
        try:
            result = inspect_paper_scan_for_review(**args)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return self._response({"detail": "Accès refusé."}, status.HTTP_403_FORBIDDEN)
        except ValueError, OSError:
            message = {"detail": "Document ou version non vérifiable."}
            return self._response(message, status.HTTP_409_CONFLICT)
        return self._response(result)

    @extend_schema(
        request=ContractScanReviewInputSerializer,
        responses={201: ContractScanReviewResultSerializer},
    )
    def post(self, request, scope, dossier_id, proposal_id, attachment_id):
        args = self._scope_args(request, scope, dossier_id, proposal_id, attachment_id)
        serializer = ContractScanReviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                review_paper_contract_scan(**args, **serializer.validated_data)
                result = inspect_paper_scan_for_review(**args)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return self._response({"detail": "Accès refusé."}, status.HTTP_403_FORBIDDEN)
        except ValueError, OSError, IntegrityError:
            message = {"detail": "Revue refusée : document ou décision incompatible."}
            return self._response(message, status.HTTP_409_CONFLICT)
        return self._response(result, status.HTTP_201_CREATED)


class ContractScanTargetSerializer(serializers.Serializer):
    proposal_id = serializers.UUIDField()
    revision = serializers.IntegerField()
    document_reference = serializers.CharField()


class ContractScanTargetsAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["get", "head", "options"]

    @extend_schema(responses=ContractScanTargetSerializer(many=True))
    def get(self, request, scope, dossier_id):
        if getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True:
            raise Http404()
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        try:
            items = list_paper_scan_targets(scope=scope, dossier_id=dossier_id, actor=request.user)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return Response(status=status.HTTP_403_FORBIDDEN)
        response = Response(items)
        response["Cache-Control"] = "private, no-store"
        return response


class InitialPaperApplicationInputSerializer(serializers.Serializer):
    operation_id = serializers.UUIDField()
    review_id = serializers.UUIDField()


class InitialPaperApplicationResultSerializer(serializers.Serializer):
    receipt_id = serializers.UUIDField()
    proposal_id = serializers.UUIDField()
    revision = serializers.IntegerField()
    status = serializers.ChoiceField(choices=["contract_applied"])


class InitialPaperApplicationAPIView(APIView):
    """Explicit staff operation, separately gated from scan review."""

    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["post", "options"]

    @extend_schema(
        request=InitialPaperApplicationInputSerializer,
        responses=InitialPaperApplicationResultSerializer,
    )
    def post(self, request, scope, dossier_id, proposal_id):
        if getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True:
            raise Http404()
        if getattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", False) is not True:
            raise Http404()
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        serializer = InitialPaperApplicationInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            receipt = apply_initial_approved_paper_contract(
                scope=scope,
                dossier_id=dossier_id,
                proposal_id=proposal_id,
                actor=request.user,
                **serializer.validated_data,
            )
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return Response(status=status.HTTP_403_FORBIDDEN)
        except ValueError, ValidationError, OSError, IntegrityError:
            message = {"detail": "Contrat non appliqué : dossier ou preuve incompatible."}
            return Response(message, status=status.HTTP_409_CONFLICT)
        response = Response(
            {
                "receipt_id": str(receipt.pk),
                "proposal_id": str(receipt.proposal_id),
                "revision": receipt.revision_number,
                "status": "contract_applied",
            }
        )
        response["Cache-Control"] = "private, no-store"
        return response

"""Staff-only paper scan qualification API; disabled until explicit deployment approval."""

import hashlib
import json
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.documents.contract_hahitantsoa_amendment import (
    apply_hahitantsoa_approved_amendment,
    prepare_hahitantsoa_signed_amendment,
)
from apps.documents.contract_initial_application import apply_initial_approved_paper_contract
from apps.documents.contract_revision_binding import prepare_initial_contract_proposal
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.contract_scan_review import (
    inspect_paper_scan_for_review,
    list_paper_scan_targets,
    review_paper_contract_scan,
)
from apps.documents.contract_titan_amendment import (
    apply_titan_approved_amendment,
    prepare_titan_signed_amendment,
)
from apps.documents.contract_workflow import get_contract_workflow
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.hahitantsoa.serializers import (
    HahitantsoaEventDraftAmendmentRequestCreateSerializer,
    HahitantsoaEventDraftAmendmentRequestLineCreateSerializer,
)
from apps.identity.authorization import require_reservation_sensitive_actor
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
    can_apply_amendment = serializers.BooleanField()
    application_receipt_id = serializers.UUIDField(allow_null=True)
    financial_projection = serializers.DictField(allow_null=True)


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
    can_request_initial_replacement = serializers.BooleanField(required=False)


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

    activation_setting = "CONTRACT_INITIAL_APPLICATION_API_ENABLED"

    def apply_contract(self, *, scope, **kwargs):
        return apply_initial_approved_paper_contract(scope=scope, **kwargs)

    @extend_schema(
        request=InitialPaperApplicationInputSerializer,
        responses=InitialPaperApplicationResultSerializer,
    )
    def post(self, request, scope, dossier_id, proposal_id):
        if getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True:
            raise Http404()
        if getattr(settings, self.activation_setting, False) is not True:
            raise Http404()
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        serializer = InitialPaperApplicationInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            receipt = self.apply_contract(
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


class AmendmentPaperApplicationAPIView(InitialPaperApplicationAPIView):
    activation_setting = "CONTRACT_AMENDMENT_API_ENABLED"

    def apply_contract(self, *, scope, **kwargs):
        services = {
            "titan": apply_titan_approved_amendment,
            "hahitantsoa": apply_hahitantsoa_approved_amendment,
        }
        service = services[scope]
        return service(**kwargs)


class InitialProposalInputSerializer(serializers.Serializer):
    document_id = serializers.UUIDField(required=False)
    proforma_id = serializers.UUIDField(required=False)
    replace_proposal_id = serializers.UUIDField(required=False)
    replacement_reason = serializers.CharField(required=False, max_length=2000)

    def validate(self, attrs):
        if "document_id" in attrs and "proforma_id" in attrs:
            raise serializers.ValidationError("Choose a contract or a proforma.")
        if ("replace_proposal_id" in attrs) != ("replacement_reason" in attrs):
            raise serializers.ValidationError("Replacement requires a proposal and reason.")
        if "replace_proposal_id" in attrs and "proforma_id" in attrs:
            raise serializers.ValidationError("Replacement requires a fresh contract.")
        return attrs


class AmendmentLineInputSerializer(serializers.Serializer):
    inventory_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=1000000)
    notes = serializers.CharField(max_length=5000, allow_blank=True)


class TitanAmendmentInputSerializer(serializers.Serializer):
    operation_id = serializers.UUIDField(required=False)
    reason = serializers.CharField(max_length=255)
    notes = serializers.CharField(max_length=5000, allow_blank=True)
    lines = AmendmentLineInputSerializer(many=True, allow_empty=False, max_length=500)
    corrective = serializers.BooleanField(required=False, default=False)


class HahitantsoaAmendmentInputSerializer(serializers.Serializer):
    operation_id = serializers.UUIDField(required=False)
    request_id = serializers.UUIDField(required=False)
    request = HahitantsoaEventDraftAmendmentRequestCreateSerializer(required=False)
    lines = HahitantsoaEventDraftAmendmentRequestLineCreateSerializer(
        many=True, required=False, max_length=500
    )
    corrective = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        existing = "request_id" in attrs
        new = "request" in attrs and "lines" in attrs
        non_flag_keys = set(attrs) - {"corrective", "operation_id"}
        if existing == new or (existing and non_flag_keys != {"request_id"}):
            raise serializers.ValidationError("Supply an existing or complete new request.")
        if new:
            ids = [line["inventory_item"].pk for line in attrs["lines"]]
            if len(ids) != len(set(ids)):
                raise serializers.ValidationError("Duplicate amendment items.")
        return attrs


class ContractProposalResultSerializer(serializers.Serializer):
    proposal_id = serializers.UUIDField()
    revision = serializers.IntegerField()
    proposal_sha256 = serializers.CharField()


class InitialContractProposalAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["post", "options"]
    activation_setting = "CONTRACT_INITIAL_APPLICATION_API_ENABLED"

    def prepare(self, *, scope, dossier_id, request):
        serializer = InitialProposalInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return prepare_initial_contract_proposal(
            scope=scope,
            dossier_id=dossier_id,
            actor=request.user,
            **serializer.validated_data,
        )

    @extend_schema(
        request=InitialProposalInputSerializer,
        responses={201: ContractProposalResultSerializer},
    )
    def post(self, request, scope, dossier_id):
        if getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is not True:
            raise Http404()
        if getattr(settings, self.activation_setting, False) is not True:
            raise Http404()
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        try:
            proposal = self.prepare(scope=scope, dossier_id=dossier_id, request=request)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return Response(status=status.HTTP_403_FORBIDDEN)
        except ValueError, ValidationError, OSError, IntegrityError:
            message = {"detail": "Proposition non créée : dossier ou demande incompatible."}
            return Response(message, status=status.HTTP_409_CONFLICT)
        response = Response(
            {
                "proposal_id": str(proposal.pk),
                "revision": proposal.revision_number,
                "proposal_sha256": proposal.content_sha256,
            },
            status=status.HTTP_201_CREATED,
        )
        response["Cache-Control"] = "private, no-store"
        return response


class AmendmentContractProposalAPIView(InitialContractProposalAPIView):
    activation_setting = "CONTRACT_AMENDMENT_API_ENABLED"

    @transaction.atomic
    def prepare(self, *, scope, dossier_id, request):
        require_reservation_sensitive_actor(actor=request.user)
        if not isinstance(request.data, dict):
            raise serializers.ValidationError("A JSON object is required.")
        payload = dict(request.data)
        operation_id = payload.pop("operation_id", None)
        operation = None
        if operation_id is not None:
            try:
                key = str(UUID(str(operation_id)))
                encoded = json.dumps(
                    payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            except (TypeError, ValueError) as error:
                raise serializers.ValidationError("Invalid preparation operation.") from error
            operation = {"id": key, "request_sha256": hashlib.sha256(encoded).hexdigest()}
            model, _ = _scope_model(scope)
            draft = model.objects.select_for_update().get(pk=dossier_id)
            if draft.is_deleted or draft.status in {"cancelled", "archived"}:
                raise ValueError("Inactive dossier.")
            matches = []
            for proposal in draft.contract_revision_proposals.filter(revision_number__gt=1):
                content = json.loads(bytes(proposal.canonical_content))["content"]
                recorded = content.get("preparation_operation")
                if recorded is not None and recorded.get("id") == key:
                    verified = read_proposal_chain(
                        scope=scope, dossier_id=draft.pk, proposal=proposal
                    )[-1]["content"]["preparation_operation"]
                    if verified != operation or proposal.created_by_id != request.user.pk:
                        raise ValueError("Conflicting preparation operation.")
                    matches.append(proposal)
            if len(matches) > 1:
                raise ValueError("Ambiguous preparation operation.")
            if matches:
                return matches[0]
        if scope == "titan":
            serializer = TitanAmendmentInputSerializer(data=payload)
            serializer.is_valid(raise_exception=True)
            validated = dict(serializer.validated_data)
            corrective = bool(validated.pop("corrective", False))
            return prepare_titan_signed_amendment(
                dossier_id=dossier_id,
                request=validated,
                actor=request.user,
                corrective=corrective,
                preparation_operation=operation,
            )
        serializer = HahitantsoaAmendmentInputSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        corrective = bool(data.get("corrective", False))
        if "request_id" in data:
            return prepare_hahitantsoa_signed_amendment(
                dossier_id=dossier_id,
                request_id=data["request_id"],
                actor=request.user,
                corrective=corrective,
                preparation_operation=operation,
            )
        with transaction.atomic():
            draft = HahitantsoaEventDraft.objects.select_for_update().get(pk=dossier_id)
            rental_type = data["request"].get("changed_rental_type") or draft.rental_type
            if (rental_type == "logistics" and not data["lines"]) or (
                rental_type == "bare" and data["lines"]
            ):
                raise serializers.ValidationError("Material lines do not match the rental type.")
            creator = HahitantsoaEventDraftAmendmentRequestCreateSerializer(
                context={"event_draft": draft, "actor": request.user, "corrective": corrective}
            )
            amendment = creator.create(data["request"])
            line_creator = HahitantsoaEventDraftAmendmentRequestLineCreateSerializer(
                context={"amendment_request": amendment, "actor": request.user}
            )
            for line in data["lines"]:
                line_creator.create(line)
            return prepare_hahitantsoa_signed_amendment(
                dossier_id=dossier_id,
                request_id=amendment.pk,
                actor=request.user,
                corrective=corrective,
                preparation_operation=operation,
            )

    @extend_schema(
        request=PolymorphicProxySerializer(
            component_name="AmendmentContractProposalInput",
            serializers=[TitanAmendmentInputSerializer, HahitantsoaAmendmentInputSerializer],
            resource_type_field_name=None,
        ),
        responses={201: ContractProposalResultSerializer},
    )
    def post(self, request, scope, dossier_id):
        return super().post(request, scope, dossier_id)


class ContractWorkflowSerializer(serializers.Serializer):
    amendment_mode = serializers.ChoiceField(choices=["legacy", "versioned", "blocked"])
    initial_proposal_enabled = serializers.BooleanField()
    has_bound_contract = serializers.BooleanField()
    effective_revision = serializers.IntegerField(allow_null=True)


class ContractWorkflowAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["get", "head", "options"]

    @extend_schema(responses=ContractWorkflowSerializer)
    def get(self, request, scope, dossier_id):
        if scope not in {"titan", "hahitantsoa"}:
            raise Http404()
        try:
            workflow = get_contract_workflow(scope=scope, dossier_id=dossier_id)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        response = Response(workflow)
        response["Cache-Control"] = "private, no-store"
        return response

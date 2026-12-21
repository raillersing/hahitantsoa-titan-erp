"""Access to preconfirmation proposals from the two dossier pages."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.http import Http404, HttpResponse
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.documents.contract_revision_binding import INITIAL_KEYS
from apps.documents.contract_revision_proposals import _scope_model
from apps.documents.models import PreconfirmationContractRevision
from apps.documents.pdf import MockPDFGenerator, get_pdf_generator
from apps.documents.preconfirmation_revision import (
    abandon_preconfirmation_revision,
    propose_preconfirmation_revision,
)
from apps.identity.permissions import HasReservationSensitiveAccess


class ProposalLineInput(serializers.Serializer):
    item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=2_147_483_647)


class ProposalInput(serializers.Serializer):
    operation_id = serializers.UUIDField()
    previous_document_id = serializers.UUIDField()
    reason = serializers.CharField(max_length=1000)
    lines = ProposalLineInput(many=True, allow_empty=False)
    replaces_id = serializers.UUIDField(required=False)

    def validate_lines(self, lines):
        quantities = {line["item_id"]: line["quantity"] for line in lines}
        if len(quantities) != len(lines):
            raise serializers.ValidationError("Chaque article doit apparaître une seule fois.")
        return quantities


class AbandonInput(serializers.Serializer):
    reason = serializers.CharField(max_length=1000)


def _proposal_payload(proposal):
    closure = getattr(proposal, "closure", None)
    state = "active"
    if closure:
        state = "replaced" if closure.replacement_id else "abandoned"
    return {
        "id": proposal.pk,
        "previous_document_id": proposal.predecessor_document_id,
        "state": state,
        "reason": proposal.reason,
        "requested_lines": proposal.requested_lines,
        "previous_terms": proposal.previous_terms,
        "proposed_terms": proposal.proposed_terms,
        "has_preview": bool(proposal.preview_html),
        "created_at": proposal.created_at,
        "replacement_id": closure.replacement_id if closure else None,
    }


class PreconfirmationRevisionAPIView(APIView):
    permission_classes = [HasReservationSensitiveAccess]
    http_method_names = ["get", "post", "head", "options"]

    def initial(self, request, *args, **kwargs):
        if kwargs["scope"] not in INITIAL_KEYS:
            raise Http404()
        super().initial(request, *args, **kwargs)

    @staticmethod
    def response(data, *, status=200):
        return Response(data, status=status, headers={"Cache-Control": "private, no-store"})

    def get(self, request, scope, dossier_id, proposal_id=None):
        if proposal_id is not None:
            raise Http404()
        model, owner_field = _scope_model(scope)
        try:
            draft = model.objects.get(pk=dossier_id, is_deleted=False)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        latest = (
            draft.document_instances.filter(
                template_key=INITIAL_KEYS[scope], status__in=("generated", "issued")
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        proposals = (
            PreconfirmationContractRevision.objects.filter(
                **{f"predecessor_document__{owner_field}": dossier_id}
            )
            .select_related("closure")
            .order_by("-created_at", "-pk")
        )
        if not settings.PRECONFIRMATION_REVISION_ENABLED:
            proposals = proposals.filter(closure__isnull=True)
            if not proposals.exists():
                raise Http404()
        lines = draft.lines.filter(is_deleted=False).select_related("inventory_item").order_by("pk")
        quantities = {}
        names = {}
        for line in lines:
            item_id = str(line.inventory_item_id)
            quantities[item_id] = quantities.get(item_id, 0) + line.quantity
            names[item_id] = line.inventory_item.name
        eligible = bool(
            settings.PRECONFIRMATION_REVISION_ENABLED
            and latest
            and latest.pdf_generated_at
            and draft.contract_signed_at
            and draft.contract_signed_by_id
            and draft.status == "draft"
            and not draft.required_deposit_received_at
            and not draft.payments.exists()
            and not draft.billing_invoices.exists()
            and not draft.logistics_events.exists()
            and not draft.return_operations.exists()
        )
        return self.response(
            {
                "eligible": eligible,
                "previous_document_id": latest.pk if latest else None,
                "lines": [
                    {"item_id": item, "name": names[item], "quantity": quantity}
                    for item, quantity in quantities.items()
                ],
                "proposals": [_proposal_payload(row) for row in proposals],
            }
        )

    def post(self, request, scope, dossier_id, proposal_id=None):
        args = {"scope": scope, "dossier_id": dossier_id, "actor": request.user}
        try:
            if proposal_id is not None:
                serializer = AbandonInput(data=request.data)
                serializer.is_valid(raise_exception=True)
                closure = abandon_preconfirmation_revision(
                    **args, proposal_id=proposal_id, **serializer.validated_data
                )
                proposal = closure.proposal
            else:
                if not settings.PRECONFIRMATION_REVISION_ENABLED:
                    raise Http404()
                serializer = ProposalInput(data=request.data)
                serializer.is_valid(raise_exception=True)
                values = serializer.validated_data.copy()
                quantities = values.pop("lines")
                proposal = propose_preconfirmation_revision(**args, quantities=quantities, **values)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return self.response({"detail": "Accès refusé."}, status=403)
        except ValidationError as error:
            return self.response({"detail": " ".join(error.messages)}, status=400)
        except ValueError as error:
            return self.response({"detail": str(error)}, status=409)
        return self.response(_proposal_payload(proposal))


class PreconfirmationPreviewPDFAPIView(PreconfirmationRevisionAPIView):
    http_method_names = ["get", "head", "options"]

    def get(self, request, scope, dossier_id, proposal_id):
        model, owner_field = _scope_model(scope)
        if not model.objects.filter(pk=dossier_id, is_deleted=False).exists():
            raise Http404()
        proposal = PreconfirmationContractRevision.objects.filter(
            pk=proposal_id, **{f"predecessor_document__{owner_field}": dossier_id}
        ).first()
        if not proposal or not proposal.preview_html:
            raise Http404()
        try:
            engine = get_pdf_generator()
            if isinstance(engine, MockPDFGenerator):
                return self.response({"detail": "Générateur PDF indisponible."}, status=503)
            content = engine.generate_pdf(proposal.preview_html)
        except ValueError:
            return self.response({"detail": "Le projet PDF est indisponible."}, status=503)
        return HttpResponse(
            content,
            content_type="application/pdf",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="projet-revision-{proposal.pk}.pdf"',
                "X-Content-Type-Options": "nosniff",
            },
        )

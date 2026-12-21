"""Access to preconfirmation revision lifecycle from the two dossier pages."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.files.storage import default_storage
from django.db import connections
from django.http import Http404, HttpResponse
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.documents.contract_revision_binding import INITIAL_KEYS
from apps.documents.contract_revision_proposals import _scope_model
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_pdf_bytes,
)
from apps.documents.models import (
    PreconfirmationContractRevision,
    PreconfirmationRevisionIssuance,
)
from apps.documents.pdf import MockPDFGenerator, get_pdf_generator
from apps.documents.preconfirmation_revision import (
    _effective_signed_contract_qs,
    abandon_preconfirmation_revision,
    create_preconfirmation_titansign_request,
    issue_preconfirmation_revision,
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


def _titansign_request_meta(document_id):
    if not getattr(settings, "TITANSIGN_ENABLED", False):
        return None
    if connections["default"].vendor != "postgresql":
        return None
    try:
        from apps.signatures.erp_runtime_gateway import (
            _runtime_schema,
            _runtime_tenant_id,
            _titansign_search_path,
        )
        from apps.signatures.models import SignatureRequest

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        with _titansign_search_path(schema=schema, using="default"):
            with connections["default"].cursor() as cursor:
                cursor.execute(
                    f'SELECT revision_id FROM "{schema}"."titansign_operational_revision" '
                    "WHERE tenant_id = %s AND document_id = %s "
                    "ORDER BY created_at DESC LIMIT 1",
                    [tenant_id, document_id],
                )
                row = cursor.fetchone()
            if not row:
                return None
            req = (
                SignatureRequest.objects.filter(tenant_id=tenant_id, revision_id=row[0])
                .order_by("-created_at")
                .first()
            )
            if not req:
                return None
            return {
                "request_id": str(req.pk),
                "revision_id": str(req.revision_id),
                "state": req.state,
                "expires_at": req.expires_at.isoformat(),
            }
    except Exception:
        return None


def _proposal_payload(proposal):
    closure = getattr(proposal, "closure", None)
    application = getattr(proposal, "application", None)
    issuance = getattr(proposal, "issuance", None)
    state = "active"
    if application:
        state = "applied"
    elif closure:
        state = "replaced" if closure.replacement_id else "abandoned"
    elif issuance:
        state = "issued"
    issuance_payload = None
    if issuance is not None:
        issued_doc = issuance.issued_document
        titansign = _titansign_request_meta(issued_doc.pk)
        issuance_payload = {
            "id": str(issuance.pk),
            "document_id": str(issued_doc.pk),
            "document_reference": issued_doc.document_reference,
            "pdf_sha256": issuance.pdf_sha256,
            "snapshot_sha256": issuance.snapshot_sha256,
            "pdf_size_bytes": issuance.pdf_size_bytes,
            "valid_until": issued_doc.valid_until.isoformat() if issued_doc.valid_until else None,
            "issued_at": issuance.created_at,
            "titansign_request": titansign,
        }
    application_payload = None
    if application is not None:
        application_payload = {
            "id": str(application.pk),
            "operation_id": str(application.operation_id),
            "provider": application.provider,
            "proof_id": application.proof_id,
            "signed_pdf_sha256": application.signed_pdf_sha256,
            "previous_contract_sha256": application.previous_contract_sha256,
            "titansign_request_id": (
                str(application.titansign_request_id) if application.titansign_request_id else None
            ),
            "titansign_outbox_event_id": (
                str(application.titansign_outbox_event_id)
                if application.titansign_outbox_event_id
                else None
            ),
            "applied_at": application.created_at,
        }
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
        "issuance": issuance_payload,
        "application": application_payload,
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
        latest = _effective_signed_contract_qs(draft=draft, scope=scope, lock=False).first()
        proposals = (
            PreconfirmationContractRevision.objects.filter(
                **{f"predecessor_document__{owner_field}": dossier_id}
            )
            .select_related("closure", "issuance__issued_document", "application")
            .order_by("-created_at", "-pk")
        )
        if not settings.PRECONFIRMATION_REVISION_ENABLED:
            proposals = proposals.filter(closure__isnull=True, application__isnull=True)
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
                "titansign_enabled": bool(getattr(settings, "TITANSIGN_ENABLED", False)),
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
        proposal = PreconfirmationContractRevision.objects.select_related(
            "closure", "issuance__issued_document", "application"
        ).get(pk=proposal.pk)
        return self.response(_proposal_payload(proposal))


class PreconfirmationIssueAPIView(PreconfirmationRevisionAPIView):
    http_method_names = ["post", "options"]

    def post(self, request, scope, dossier_id, proposal_id):
        if not settings.PRECONFIRMATION_REVISION_ENABLED:
            raise Http404()
        try:
            issuance = issue_preconfirmation_revision(
                scope=scope, dossier_id=dossier_id, proposal_id=proposal_id, actor=request.user
            )
            proposal = PreconfirmationContractRevision.objects.select_related(
                "closure", "issuance__issued_document", "application"
            ).get(pk=issuance.proposal_id)
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return self.response({"detail": "Accès refusé."}, status=403)
        except ValidationError as error:
            return self.response({"detail": " ".join(error.messages)}, status=400)
        except ValueError as error:
            return self.response({"detail": str(error)}, status=409)
        return self.response(_proposal_payload(proposal))


class PreconfirmationTitanSignRequestAPIView(PreconfirmationRevisionAPIView):
    http_method_names = ["post", "options"]

    def post(self, request, scope, dossier_id, proposal_id):
        if not settings.PRECONFIRMATION_REVISION_ENABLED:
            raise Http404()
        try:
            payload = create_preconfirmation_titansign_request(
                scope=scope, dossier_id=dossier_id, proposal_id=proposal_id, actor=request.user
            )
        except ObjectDoesNotExist as error:
            raise Http404() from error
        except PermissionError:
            return self.response({"detail": "Accès refusé."}, status=403)
        except RuntimeError as error:
            return self.response({"detail": str(error)}, status=503)
        except ValueError as error:
            return self.response({"detail": str(error)}, status=409)
        return self.response(payload, status=201)


class PreconfirmationIssuedPDFAPIView(PreconfirmationRevisionAPIView):
    http_method_names = ["get", "head", "options"]

    def get(self, request, scope, dossier_id, proposal_id):
        model, owner_field = _scope_model(scope)
        if not model.objects.filter(pk=dossier_id, is_deleted=False).exists():
            raise Http404()
        issuance = (
            PreconfirmationRevisionIssuance.objects.select_related("issued_document")
            .filter(
                proposal_id=proposal_id,
                **{f"proposal__predecessor_document__{owner_field}": dossier_id},
            )
            .first()
        )
        if issuance is None or not issuance.issued_document.pdf_storage_path:
            raise Http404()
        try:
            content = read_contract_artifact(
                storage=default_storage, path=issuance.issued_document.pdf_storage_path
            )
            info = verify_contract_pdf_bytes(content)
        except OSError, ValueError:
            return self.response({"detail": "Le contrat révisé PDF est indisponible."}, status=503)
        if info["sha256"] != issuance.pdf_sha256:
            return self.response({"detail": "L’empreinte du contrat révisé diverge."}, status=409)
        return HttpResponse(
            content,
            content_type="application/pdf",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": (
                    f'attachment; filename="contrat-revise-{issuance.issued_document_id}.pdf"'
                ),
                "X-Content-Type-Options": "nosniff",
                "X-Document-SHA256": issuance.pdf_sha256,
            },
        )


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

from io import BytesIO

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    OpenApiTypes,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers, status
from rest_framework.generics import ListAPIView, ListCreateAPIView, RetrieveAPIView
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record_audit_event_on_commit
from apps.documents.commercial import CommercialDocumentContextError
from apps.documents.models import ContractScanReview, DocumentInstance, UploadedAttachment
from apps.documents.pdf import DocumentPDFGenerationError, get_pdf_generator
from apps.documents.registry import (
    get_document_template_definition,
    list_document_template_definitions,
)
from apps.documents.rendering import resolve_document_template_path
from apps.documents.runtime import DocumentRuntimeGenerationError
from apps.documents.selectors import (
    get_document_instance_by_id,
    list_all_document_instances,
    list_document_instances_for_reservation_draft,
)
from apps.documents.serializers import (
    DocumentInstanceCreateSerializer,
    DocumentInstanceGenerateSerializer,
    DocumentInstanceListSerializer,
    DocumentInstanceOverrideContentSerializer,
    DocumentInstancePDFSerializer,
    DocumentInstanceSerializer,
    DocumentTemplateDefinitionSerializer,
    TitanProformaDraftPreviewSerializer,
    UploadedAttachmentLibrarySerializer,
    UploadedAttachmentSerializer,
)
from apps.documents.services import (
    ProformaActionError,
    create_document_instance_from_reservation_draft,
    generate_document_instance_pdf,
    generate_reservation_draft_document_instance_html,
    get_reservation_draft_document_instance_or_404,
    get_titan_proforma_draft_preview_payload_service,
    override_document_instance_content,
    prepare_contract_from_proforma,
    require_private_document_actor,
    void_proforma,
)
from apps.identity.permissions import (
    HasPrivateDocumentAccess,
    HasReservationSensitiveAccess,
)
from apps.reservations.models import ReservationDraft


def runtime_document_scope_flags() -> dict[str, bool]:
    return {
        "pdf_runtime_generated": False,
        "reservation_confirmed": False,
        "inventory_blocked": False,
        "payment_created": False,
        "invoice_created": False,
        "contract_created": False,
    }


class UploadedAttachmentListCreateAPIView(APIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        queryset = UploadedAttachment.objects.filter(is_deleted=False)
        customer_id = self.request.query_params.get("customer_id")
        reservation_draft_id = self.request.query_params.get("reservation_draft_id")
        event_draft_id = self.request.query_params.get("hahitantsoa_event_draft_id")
        filters = [value for value in (customer_id, reservation_draft_id, event_draft_id) if value]
        if len(filters) != 1:
            return queryset.none()
        if customer_id:
            return queryset.filter(
                Q(customer_id=customer_id)
                | Q(reservation_draft__customer_id=customer_id)
                | Q(hahitantsoa_event_draft__customer_id=customer_id)
            )
        if reservation_draft_id:
            return queryset.filter(reservation_draft_id=reservation_draft_id)
        return queryset.filter(hahitantsoa_event_draft_id=event_draft_id)

    @extend_schema(responses=UploadedAttachmentSerializer(many=True))
    def get(self, request):
        return Response(UploadedAttachmentSerializer(self.get_queryset(), many=True).data)

    @extend_schema(
        request=UploadedAttachmentSerializer,
        responses={201: UploadedAttachmentSerializer},
    )
    def post(self, request):
        serializer = UploadedAttachmentSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            attachment = serializer.save()
            record_audit_event_on_commit(
                actor=request.user,
                action="documents.attachment_uploaded",
                target_type="uploaded_attachment",
                target_id=str(attachment.id),
                metadata={
                    "category": attachment.category,
                    "content_type": attachment.content_type,
                    "size_bytes": attachment.size_bytes,
                },
            )
        return Response(
            UploadedAttachmentSerializer(attachment).data,
            status=status.HTTP_201_CREATED,
        )


class AttachmentLibraryPagination(LimitOffsetPagination):
    default_limit = 25
    max_limit = 100


class UploadedAttachmentLibraryAPIView(ListAPIView):
    """Paginated private cross-dossier library; never expose raw storage paths."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]
    serializer_class = UploadedAttachmentLibrarySerializer
    pagination_class = AttachmentLibraryPagination

    def get_queryset(self):
        qs = (
            UploadedAttachment.objects.filter(is_deleted=False)
            .select_related(
                "customer",
                "reservation_draft__customer",
                "hahitantsoa_event_draft__customer",
            )
            .order_by("-created_at", "id")
        )
        scope = self.request.query_params.get("scope", "all")
        if scope == "titan":
            qs = qs.filter(reservation_draft__isnull=False)
        elif scope == "hahitantsoa":
            qs = qs.filter(hahitantsoa_event_draft__isnull=False)
        elif scope == "customer":
            qs = qs.filter(
                reservation_draft__isnull=True,
                hahitantsoa_event_draft__isnull=True,
                customer__isnull=False,
            )
        elif scope != "all":
            return qs.none()
        category = self.request.query_params.get("category", "").strip()
        if category:
            qs = qs.filter(category=category)
        search = self.request.query_params.get("search", "").strip()[:160]
        if search:
            qs = qs.filter(
                Q(original_name__icontains=search)
                | Q(label__icontains=search)
                | Q(category__icontains=search)
                | Q(customer__display_name__icontains=search)
                | Q(customer__public_reference__icontains=search)
                | Q(reservation_draft__public_reference__icontains=search)
                | Q(reservation_draft__customer__display_name__icontains=search)
                | Q(hahitantsoa_event_draft__public_reference__icontains=search)
                | Q(hahitantsoa_event_draft__customer__display_name__icontains=search)
            )
        return qs

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response


class UploadedAttachmentDetailAPIView(APIView):
    http_method_names = ["delete", "get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    def get_object(self):
        return get_object_or_404(
            UploadedAttachment.objects.filter(is_deleted=False),
            pk=self.kwargs["id"],
        )

    @extend_schema(responses=UploadedAttachmentSerializer)
    def get(self, request, id):
        attachment = self.get_object()
        return Response(UploadedAttachmentSerializer(attachment).data)

    def delete(self, request, id):
        with transaction.atomic():
            attachment = get_object_or_404(
                UploadedAttachment.objects.select_for_update().filter(is_deleted=False),
                pk=id,
            )
            if ContractScanReview.objects.filter(attachment=attachment).exists():
                return Response(
                    {"detail": "Une preuve contractuelle examinée doit être conservée."},
                    status=status.HTTP_409_CONFLICT,
                )
            attachment.is_deleted = True
            attachment.deleted_at = timezone.now()
            attachment.updated_by = request.user
            attachment.save(update_fields=["is_deleted", "deleted_at", "updated_by", "updated_at"])
            record_audit_event_on_commit(
                actor=request.user,
                action="documents.attachment_deleted",
                target_type="uploaded_attachment",
                target_id=str(attachment.id),
                metadata={"category": attachment.category},
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class UploadedAttachmentDownloadAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    def get(self, request, id):
        attachment = get_object_or_404(
            UploadedAttachment.objects.filter(is_deleted=False),
            pk=id,
        )
        try:
            attachment.file.open("rb")
        except FileNotFoundError, ValueError:
            raise Http404("Attachment file not found.")
        response = FileResponse(
            attachment.file,
            content_type=attachment.content_type,
            as_attachment=True,
            filename=attachment.original_name,
        )
        response["Cache-Control"] = "private, no-store, no-transform"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class DocumentTemplateRegistryAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=inline_serializer(
            name="DocumentTemplateRegistryResponse",
            fields={
                "items": DocumentTemplateDefinitionSerializer(many=True),
                "count": serializers.IntegerField(),
            },
        )
    )
    def get(self, request):
        templates = list_document_template_definitions()
        serialized_templates = DocumentTemplateDefinitionSerializer(
            templates,
            many=True,
        ).data

        return Response(
            {
                "items": serialized_templates,
                "count": len(serialized_templates),
            }
        )


class DocumentTemplateDefinitionAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=DocumentTemplateDefinitionSerializer)
    def get(self, request, template_key: str):
        template_definition = get_document_template_definition(template_key)
        if template_definition is None:
            raise Http404("Document template definition not found.")

        serializer = DocumentTemplateDefinitionSerializer(template_definition)
        return Response(serializer.data)


def _resolve_preview_template_path(template_key: str) -> str | None:
    return resolve_document_template_path(template_key)


def _build_mock_preview_context(template_definition, *, party_type: str = "individual") -> dict:
    """Build a blank, non-persistent context for a catalogue preview."""
    party_type = "company" if party_type == "company" else "individual"
    if party_type == "company":
        mock_customer = {
            "customer_id": "................",
            "public_reference": "................",
            "display_name": "........................",
            "party_type": "company",
            "email": "contact@entreprise.mg",
            "phone": "+261 34 00 000 00",
            "address": "Siège social ........................",
            "civilite": "",
            "birth_date": None,
            "birth_place": "",
            "id_type": "",
            "id_number": "",
            "id_issue_date": None,
            "id_issue_place": "",
            "id_duplicata_date": None,
            "id_duplicata_place": "",
            "nif": "................",
            "stat": "................",
            "rcs": "................",
            "representative_name": "........................",
            "representative_role": "Gérant(e)",
        }
    else:
        mock_customer = {
            "customer_id": "................",
            "public_reference": "................",
            "display_name": "........................",
            "party_type": "individual",
            "email": "client@example.com",
            "phone": "+261 34 00 000 00",
            "address": "Lot ................................",
            "civilite": "Madame/Monsieur",
            "birth_date": None,
            "birth_place": "................",
            "id_type": "Carte Nationale d’Identité/Passeport",
            "id_number": "................",
            "id_issue_date": None,
            "id_issue_place": "................",
            "id_duplicata_date": None,
            "id_duplicata_place": "",
            "nif": "",
            "stat": "",
            "rcs": "",
            "representative_name": "",
            "representative_role": "",
        }

    mock_lines: list[dict[str, object]] = []

    # Context for reservation-based templates (titan)
    reservation_context = {
        "template": {
            "label": template_definition.label,
            "key": template_definition.key,
            "template_path": template_definition.template_path,
            "preview_path": template_definition.preview_path,
        },
        "reservation_draft": {
            "public_reference": mock_customer["public_reference"],
            "customer": mock_customer,
            "customer_display_name": mock_customer["display_name"],
            "customer_email": mock_customer["email"],
            "customer_phone": mock_customer["phone"],
            "customer_address": mock_customer["address"],
            "customer_civilite": mock_customer["civilite"],
            "customer_birth_date": mock_customer["birth_date"],
            "customer_birth_place": mock_customer["birth_place"],
            "customer_id_type": mock_customer["id_type"],
            "customer_id_number": mock_customer["id_number"],
            "customer_id_issue_date": mock_customer["id_issue_date"],
            "customer_id_issue_place": mock_customer["id_issue_place"],
            "customer_id_duplicata_date": mock_customer["id_duplicata_date"],
            "customer_id_duplicata_place": mock_customer["id_duplicata_place"],
            "customer_nif": mock_customer["nif"],
            "customer_stat": mock_customer["stat"],
            "customer_rcs": mock_customer["rcs"],
            "customer_representative_name": mock_customer["representative_name"],
            "customer_representative_role": mock_customer["representative_role"],
            "party_type": party_type,
            "start_at": None,
            "end_at": None,
            "notes": "........................",
            "lines": mock_lines,
            "total_amount": "0,00",
            "total_amount_in_words": "Zéro Ariary",
            "sub_total": "0,00",
            "discount": "0,00",
            "caution_amount": "0,00",
            "remaining_due": "0,00",
            "due_date": None,
            "proforma_reference": "................",
        },
        "blank_preview": True,
    }

    # Context for event-based templates (hahitantsoa)
    event_context = {
        "template": {
            "label": template_definition.label,
            "key": template_definition.key,
        },
        "event_draft": {
            **mock_customer,
            "public_reference": mock_customer["public_reference"],
            "customer_display_name": mock_customer["display_name"],
            "customer_email": mock_customer["email"],
            "customer_phone": mock_customer["phone"],
            "customer_address": mock_customer["address"],
            "customer_civilite": mock_customer["civilite"],
            "customer_birth_date": mock_customer["birth_date"],
            "customer_birth_place": mock_customer["birth_place"],
            "customer_id_type": mock_customer["id_type"],
            "customer_id_number": mock_customer["id_number"],
            "customer_id_issue_date": mock_customer["id_issue_date"],
            "customer_id_issue_place": mock_customer["id_issue_place"],
            "customer_id_duplicata_date": mock_customer["id_duplicata_date"],
            "customer_id_duplicata_place": mock_customer["id_duplicata_place"],
            "customer_nif": mock_customer["nif"],
            "customer_stat": mock_customer["stat"],
            "customer_rcs": mock_customer["rcs"],
            "customer_representative_name": mock_customer["representative_name"],
            "customer_representative_role": mock_customer["representative_role"],
            "event_name": "........................",
            "event_type": "................",
            "venue_name": "........................",
            "location_details": "................................",
            "service_notes": "................................",
            "rental_type": "",
            "rental_type_display": "",
            "access_schedule": "",
            "duration_option": "",
            "guest_count": "................",
            "required_deposit_amount": "",
            "space_rental_amount": "0,00",
            "proforma_reference": "................",
            "start_at": None,
            "end_at": None,
            "notes": "........................",
            "lines": mock_lines,
            "total_amount": "0,00",
            "total_amount_in_words": "Zéro Ariary",
            "sub_total": "0,00",
            "discount": "0,00",
            "caution_amount": "0,00",
            "remaining_due": "0,00",
            "due_date": None,
        },
        "blank_preview": True,
    }

    # Payment receipt context
    payment_context = {
        "template": {
            "label": template_definition.label,
            "key": template_definition.key,
        },
        "payment": {
            "id": "................",
            "payment_id": "................",
            "receipt_reference": "................",
            "external_reference": "................",
            "amount": "................",
            "amount_label": "................",
            "amount_in_words": "................................",
            "currency": "........",
            "payment_kind": "................",
            "payment_method": "................",
            "payment_status": "................",
            "confirmed_at": None,
            "paid_at": None,
            "notes": "........................",
            "customer_display_name": mock_customer["display_name"],
            "customer_address": mock_customer["address"],
            "customer_phone": mock_customer["phone"],
            "customer_email": mock_customer["email"],
            "reservation_public_reference": "................",
            "reservation_draft": reservation_context["reservation_draft"],
            "customer": mock_customer,
            "event_date": None,
            "event_date_label": "................",
            "payment_date_label": "................",
            "payment_method_label": "................",
            "transaction_reference": "................",
            "history": [
                {
                    "date_label": "................",
                    "amount_label": "................",
                    "method_label": "................",
                }
            ],
            "total_deposit_label": "................",
            "proforma_reference": "................",
            "proforma_amount_label": "................",
            "remaining_balance_label": "................",
        },
        "blank_preview": True,
    }

    # Select context based on template key or business scope
    key_upper = template_definition.key.upper()
    if "PAYMENT" in key_upper or "RECET" in key_upper or "RECU" in key_upper:
        return payment_context
    elif template_definition.business_scope == "hahitantsoa":
        return event_context
    elif template_definition.business_scope == "titan":
        return reservation_context
    else:
        return reservation_context


def _build_preview_bank(template_definition) -> dict[str, str]:
    """Use the source document's bank identity in non-persistent previews."""

    if template_definition.business_scope == "titan":
        return {
            "name": "BMOI MADAGASCAR",
            "branch": "Antananarivo",
            "account_holder": "ERGON GROUP SARL",
            "account_number": "00004 00009 03319320102 33",
            "rib": "00004 00009 03319320102 33",
            "iban": "",
            "swift_bic": "",
            "nif": "6003298583",
            "stat": "77290 11 2019 010 215",
        }
    if template_definition.business_scope == "hahitantsoa":
        return {
            "name": "BMOI MADAGASCAR",
            "branch": "Antananarivo",
            "account_holder": "ERGON GROUP SARL",
            "account_number": "00004 00009 03319320103 30",
            "rib": "00004 00009 03319320103 30",
            "iban": "",
            "swift_bic": "",
            "nif": "6003298583",
            "stat": "77290 11 2019 010 215",
        }
    return {
        "name": "BMOI MADAGASCAR",
        "branch": "Antananarivo",
        "account_holder": "ERGON GROUP SARL",
        "account_number": "",
        "rib": "",
        "iban": "",
        "swift_bic": "",
        "nif": "",
        "stat": "",
    }


class DocumentTemplatePreviewAPIView(APIView):
    """Render a template with mock data for preview without persisting anything."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="show_variables",
                type=OpenApiTypes.BOOL,
                required=False,
                description="Show variable placeholders in their source positions.",
            ),
            OpenApiParameter(
                name="party_type",
                type=OpenApiTypes.STR,
                enum=["individual", "company"],
                required=False,
                description="Blank customer variant for the preview.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                description="Rendered HTML preview of the template.",
                response=OpenApiTypes.STR,
            ),
            404: OpenApiResponse(description="Template not found or no HTML template available."),
        },
    )
    def get(self, request, template_key: str):
        from django.http import HttpResponse
        from django.template.loader import render_to_string

        template_definition = get_document_template_definition(template_key)
        if template_definition is None:
            raise Http404("Document template definition not found.")

        # Map template key to the Django template path used for rendering
        template_path = _resolve_preview_template_path(template_key)
        if template_path is None:
            raise Http404(f"No HTML template available for preview of '{template_key}'.")

        party_type = request.query_params.get("party_type", "individual")
        mock_context = _build_mock_preview_context(template_definition, party_type=party_type)
        bank = _build_preview_bank(template_definition)
        show_variables = request.query_params.get("show_variables") == "1"

        html_content = render_to_string(
            template_path,
            {
                "context": mock_context,
                "bank": bank,
                "show_variables": show_variables,
                "blank_preview": True,
            },
        )

        return HttpResponse(
            html_content,
            content_type="text/html; charset=utf-8",
            headers={"Cache-Control": "private, no-store, no-transform"},
        )


class DocumentTemplatePreviewPDFAPIView(APIView):
    """Render a non-persistent template preview as a printable PDF."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="party_type",
                type=OpenApiTypes.STR,
                enum=["individual", "company"],
                required=False,
                description="Blank customer variant for the PDF preview.",
            ),
        ],
        responses={
            200: OpenApiResponse(description="Printable PDF preview of the template."),
            404: OpenApiResponse(description="Template not found or no HTML template available."),
            503: OpenApiResponse(description="PDF renderer unavailable."),
        },
    )
    def get(self, request, template_key: str):
        from django.template.loader import render_to_string

        template_definition = get_document_template_definition(template_key)
        if template_definition is None:
            raise Http404("Document template definition not found.")

        template_path = _resolve_preview_template_path(template_key)
        if template_path is None:
            raise Http404(f"No HTML template available for preview of '{template_key}'.")

        bank = _build_preview_bank(template_definition)
        party_type = request.query_params.get("party_type", "individual")
        html_content = render_to_string(
            template_path,
            {
                "context": _build_mock_preview_context(template_definition, party_type=party_type),
                "bank": bank,
                "show_variables": False,
                "blank_preview": True,
            },
        )

        try:
            pdf_content = get_pdf_generator().generate_pdf(html_content)
        except DocumentPDFGenerationError as error:
            return Response({"detail": str(error), "code": error.code}, status=503)

        response = FileResponse(
            BytesIO(pdf_content),
            content_type="application/pdf",
        )
        response["Content-Disposition"] = (
            f'inline; filename="{template_key.replace(".", "-")}-preview.pdf"'
        )
        return response


class TitanProformaDraftPreviewAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=TitanProformaDraftPreviewSerializer)
    def get(self, request, reservation_draft_id):
        try:
            payload = get_titan_proforma_draft_preview_payload_service(
                reservation_draft_id=reservation_draft_id,
            )
        except ReservationDraft.DoesNotExist:
            raise Http404("Reservation draft not found.")

        serializer = TitanProformaDraftPreviewSerializer(payload)
        return Response(serializer.data)


class DocumentInstancePrivateArtifactAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasPrivateDocumentAccess]

    @extend_schema(
        responses={
            200: OpenApiResponse(
                description="Raw stored HTML content of the document artifact.",
                response=OpenApiTypes.STR,
            )
        }
    )
    def get(self, request, id):
        from django.core.files.storage import default_storage
        from django.http import HttpResponse

        from apps.documents.models import DocumentInstanceStatus
        from apps.documents.selectors import get_document_instance_by_id

        instance = get_document_instance_by_id(document_instance_id=id)
        from apps.documents.services import require_private_document_actor

        if instance is not None:
            require_private_document_actor(actor=request.user, document_instance=instance)
            if instance.status == "voided":
                raise Http404("Document instance not found.")
        if instance is None or instance.status == DocumentInstanceStatus.VOIDED:
            raise Http404("Document instance not found.")

        from apps.documents.authorization import (
            DELIVERY_NOTE_KEYS,
            FINAL_INVOICE_KEYS,
            document_action_blocker,
        )

        is_final_document = instance.template_key in FINAL_INVOICE_KEYS | DELIVERY_NOTE_KEYS
        if is_final_document:
            # Preserve access to already-issued historical PDFs, but never turn a GET
            # into an unauthorized new invoice or delivery-note generation.
            has_issued_pdf = bool(
                instance.pdf_generated_at
                and instance.pdf_storage_path
                and instance.pdf_content_checksum
            )
            if not has_issued_pdf:
                dossier = instance.reservation_draft or instance.hahitantsoa_event_draft
                if dossier is None or document_action_blocker(dossier, instance.template_key):
                    raise Http404("Document artifact is not authorized.")

        if instance.status == DocumentInstanceStatus.PREPARED:
            from apps.documents.runtime import generate_document_instance_html

            try:
                generate_document_instance_html(document_instance=instance, actor=request.user)
                instance.refresh_from_db()
            except Exception:
                raise Http404("Failed to generate document artifact.")

        if instance.status not in (DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED):
            raise Http404("Document instance is not generated.")

        if not instance.storage_path or not default_storage.exists(instance.storage_path):
            if is_final_document and has_issued_pdf:
                raise Http404("Historical HTML artifact is missing; use the issued PDF.")
            from apps.documents.runtime import generate_document_instance_html

            try:
                generate_document_instance_html(
                    document_instance=instance, actor=request.user, force=True
                )
                instance.refresh_from_db()
            except Exception:
                pass

        if not instance.storage_path or not default_storage.exists(instance.storage_path):
            raise Http404("Artifact file does not exist.")

        try:
            with default_storage.open(instance.storage_path, "rb") as f:
                content = f.read()
        except Exception:
            raise Http404("Failed to read artifact from storage.")

        from apps.audit.services import record_audit_event_on_commit

        record_audit_event_on_commit(
            actor=request.user,
            action="document.artifact_accessed",
            target_type="document_instance",
            target_id=str(instance.id),
            metadata={
                "template_key": instance.template_key,
                "content_checksum": instance.content_checksum,
                "generated_content_size_bytes": instance.generated_content_size_bytes,
            },
        )

        return HttpResponse(
            content,
            content_type="text/html; charset=utf-8",
            headers={"Cache-Control": "private, no-store, no-transform"},
        )


def active_reservation_drafts_for_document_runtime():
    return (
        ReservationDraft.objects.filter(is_deleted=False)
        .select_related("customer")
        .prefetch_related("lines__inventory_item")
        .order_by("-created_at", "public_reference")
    )


class ReservationDraftDocumentInstanceListCreateAPIView(ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.request.method.lower() == "post":
            return DocumentInstanceCreateSerializer
        return DocumentInstanceSerializer

    def get_reservation_draft(self) -> ReservationDraft:
        return get_object_or_404(
            active_reservation_drafts_for_document_runtime(),
            pk=self.kwargs["reservation_draft_id"],
        )

    def get_queryset(self):
        reservation_draft = self.get_reservation_draft()
        return list_document_instances_for_reservation_draft(reservation_draft=reservation_draft)

    @extend_schema(
        responses=DocumentInstanceSerializer(many=True),
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        request=DocumentInstanceCreateSerializer,
        responses={201: DocumentInstanceSerializer},
    )
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation_draft = self.get_reservation_draft()
        template_key = serializer.validated_data["template_key"]

        try:
            with transaction.atomic():
                from apps.documents.contract_workflow import (
                    requires_bound_contract_generation_for_template,
                )

                locked_draft = reservation_draft.__class__.objects.select_for_update().get(
                    pk=reservation_draft.pk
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
                instance = create_document_instance_from_reservation_draft(
                    reservation_draft=locked_draft,
                    template_key=template_key,
                    actor=request.user,
                    notes=serializer.validated_data.get("notes", ""),
                    proforma_validity_days=serializer.validated_data.get("proforma_validity_days"),
                    bank_profile=serializer.validated_data.get("bank_profile"),
                    document_date=serializer.validated_data.get("document_date"),
                )
        except CommercialDocumentContextError as error:
            return Response(
                {"detail": str(error), "code": error.code},
                status=status.HTTP_400_BAD_REQUEST,
            )

        response_serializer = DocumentInstanceSerializer(instance)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)

    def get_permissions(self):
        if self.request.method.lower() == "post":
            return [HasReservationSensitiveAccess()]
        return [permission() for permission in self.permission_classes]


class ReservationDraftDocumentInstanceRetrieveAPIView(RetrieveAPIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasPrivateDocumentAccess]
    serializer_class = DocumentInstanceSerializer
    lookup_field = "id"

    def get_object(self):
        reservation_draft = get_object_or_404(
            active_reservation_drafts_for_document_runtime(),
            pk=self.kwargs["reservation_draft_id"],
        )
        try:
            instance = get_reservation_draft_document_instance_or_404(
                reservation_draft=reservation_draft,
                document_instance_id=self.kwargs["id"],
            )
            require_private_document_actor(actor=self.request.user, document_instance=instance)
            return instance
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")


class ReservationDraftDocumentInstanceGenerateAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        request=None,
        responses={
            200: DocumentInstanceGenerateSerializer,
            400: OpenApiResponse(description="Document instance is not in a generatable state."),
        },
    )
    def post(self, request, reservation_draft_id, id):
        reservation_draft = get_object_or_404(
            active_reservation_drafts_for_document_runtime(),
            pk=reservation_draft_id,
        )
        try:
            instance = generate_reservation_draft_document_instance_html(
                reservation_draft=reservation_draft,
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

        serializer = DocumentInstanceGenerateSerializer(
            {
                "id": instance.id,
                "status": instance.status,
                "content_checksum": instance.content_checksum,
                "storage_path": instance.storage_path,
                "generated_content_size_bytes": instance.generated_content_size_bytes,
            }
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


class ReservationDraftDocumentInstancePDFGenerateAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        request=None,
        responses={
            200: DocumentInstancePDFSerializer,
            400: OpenApiResponse(description="Document instance is not ready for PDF generation."),
        },
    )
    def post(self, request, reservation_draft_id, id):
        reservation_draft = get_object_or_404(
            active_reservation_drafts_for_document_runtime(),
            pk=reservation_draft_id,
        )
        try:
            instance = get_reservation_draft_document_instance_or_404(
                reservation_draft=reservation_draft,
                document_instance_id=id,
            )
            instance = generate_document_instance_pdf(
                document_instance=instance,
                actor=request.user,
            )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except DocumentPDFGenerationError as error:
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
                "issued_at": instance.issued_at,
                "valid_until": instance.valid_until,
            }
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


class DocumentInstancePDFRetrieveAPIView(APIView):
    http_method_names = ["get", "head", "options"]
    permission_classes = [HasPrivateDocumentAccess]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "history",
                OpenApiTypes.STR,
                description="Set to 1 for a verified historical contract or preparation PDF.",
            )
        ],
        responses={
            200: OpenApiTypes.BINARY,
            404: OpenApiResponse(description="PDF artifact not found."),
        },
    )
    def get(self, request, id):
        from django.core.files.storage import default_storage
        from django.http import FileResponse
        from django.http import Http404 as DjangoHttp404

        instance = get_document_instance_by_id(document_instance_id=id)
        from apps.documents.services import require_private_document_actor

        if instance is not None:
            require_private_document_actor(actor=request.user, document_instance=instance)
            if instance.status == "voided":
                if request.query_params.get("history") != "1":
                    raise Http404("Document instance not found.")
                from apps.documents.contract_revision_binding import read_retired_initial_pdf
                from apps.documents.contract_revision_render import read_contract_artifact
                from apps.documents.pdf import calculate_pdf_checksum

                scope = instance.business_scope
                dossier_id = (
                    instance.reservation_draft_id
                    if scope == "titan"
                    else instance.hahitantsoa_event_draft_id
                )
                filename = f"historical-contract-{id}.pdf"
                try:
                    if instance.effective_contract_application_id and instance.template_key in {
                        "shared.preparation_sheet.v1",
                        "hahitantsoa.preparation_sheet.v1",
                    }:
                        filename = f"historical-preparation-{id}.pdf"
                        data = read_contract_artifact(
                            storage=default_storage, path=instance.pdf_storage_path
                        )
                        if calculate_pdf_checksum(data) != instance.pdf_content_checksum:
                            raise ValueError("Historical preparation digest mismatch.")
                    else:
                        data = read_retired_initial_pdf(
                            scope=scope, dossier_id=dossier_id, document_id=id, actor=request.user
                        )
                except PermissionError:
                    return Response(status=status.HTTP_403_FORBIDDEN)
                except ObjectDoesNotExist, ValueError, OSError:
                    raise Http404("Historical PDF not available.") from None
                response = FileResponse(
                    BytesIO(data),
                    content_type="application/pdf",
                    as_attachment=True,
                    filename=filename,
                )
                response["Cache-Control"] = "private, no-store, no-transform"
                return response
        if instance is None or not instance.pdf_storage_path:
            raise DjangoHttp404("PDF artifact not found.")

        if not default_storage.exists(instance.pdf_storage_path):
            raise DjangoHttp404("PDF artifact file missing.")

        pdf_file = default_storage.open(instance.pdf_storage_path)
        response = FileResponse(pdf_file, content_type="application/pdf")
        response["Cache-Control"] = "private, no-store, no-transform"
        response["Content-Disposition"] = f'inline; filename="{instance.template_key}-{id}.pdf"'
        return response


class DocumentTemplateCRUDListCreateAPIView(ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        from apps.documents.serializers import DocumentTemplateCRUDSerializer

        return DocumentTemplateCRUDSerializer

    def get_queryset(self):
        from apps.documents.models import DocumentTemplate

        return DocumentTemplate.objects.all()

    def get_permissions(self):
        if self.request.method == "POST":
            return [HasReservationSensitiveAccess()]
        return super().get_permissions()

    def perform_create(self, serializer):
        from apps.documents.services import create_document_template_record

        serializer.instance = create_document_template_record(
            actor=self.request.user,
            validated_data=serializer.validated_data,
            version=False,
        )


class DocumentTemplateCRUDDestroyAPIView(APIView):
    http_method_names = ["delete", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        responses={
            204: OpenApiResponse(description="Template deleted."),
            403: OpenApiResponse(description="Unauthorized."),
            404: OpenApiResponse(description="Not found."),
        }
    )
    def delete(self, request, id):
        from apps.documents.models import DocumentTemplate

        template = DocumentTemplate.objects.filter(pk=id).first()
        if template is None:
            raise Http404("Document template not found.")
        template.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class DocumentTemplateVersionListCreateAPIView(ListCreateAPIView):
    http_method_names = ["get", "post", "head", "options"]
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        from apps.documents.serializers import DocumentTemplateVersionSerializer

        return DocumentTemplateVersionSerializer

    def get_queryset(self):
        from apps.documents.models import DocumentTemplateVersion

        qs = DocumentTemplateVersion.objects.all()
        template_id = self.request.query_params.get("template")
        if template_id:
            qs = qs.filter(template_id=template_id)
        return qs

    def get_permissions(self):
        if self.request.method == "POST":
            return [HasReservationSensitiveAccess()]
        return super().get_permissions()

    def perform_create(self, serializer):
        from apps.documents.services import create_document_template_record

        serializer.instance = create_document_template_record(
            actor=self.request.user,
            validated_data=serializer.validated_data,
            version=True,
        )


class DocumentTemplateVersionActivateAPIView(APIView):
    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    def post(self, request, id):
        from apps.documents.models import DocumentTemplateVersion
        from apps.documents.serializers import DocumentTemplateVersionSerializer
        from apps.documents.services import activate_document_template_version

        try:
            version = activate_document_template_version(actor=request.user, version_id=id)
        except DocumentTemplateVersion.DoesNotExist:
            raise Http404("Document template version not found.")
        return Response(DocumentTemplateVersionSerializer(version).data)


class DocumentInstanceConvertToContractAPIView(APIView):
    """Convert a proforma into a contract document instance."""

    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        responses={
            200: DocumentInstanceSerializer,
            201: DocumentInstanceSerializer,
            400: OpenApiResponse(
                description="Document is not a proforma, is expired, or already voided."
            ),
        }
    )
    def post(self, request, id):
        try:
            with transaction.atomic():
                from apps.documents.contract_workflow import (
                    requires_bound_contract_generation_for_template,
                )
                from apps.documents.services import _get_contract_template_key_for_proforma

                source = DocumentInstance.objects.select_related(
                    "reservation_draft", "hahitantsoa_event_draft"
                ).get(pk=id)
                contract_template_key = _get_contract_template_key_for_proforma(instance=source)
                owner = source.reservation_draft or source.hahitantsoa_event_draft
                if owner is not None:
                    locked_owner = owner.__class__.objects.select_for_update().get(pk=owner.pk)
                    if requires_bound_contract_generation_for_template(
                        template_key=contract_template_key,
                        draft=locked_owner,
                    ):
                        return Response(
                            {
                                "detail": "Le contrat doit être généré par le parcours versionné.",
                                "code": "bound_contract_generation_required",
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                contract, created = prepare_contract_from_proforma(
                    document_instance_id=id,
                    actor=request.user,
                )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except ProformaActionError as error:
            return Response(
                {"detail": str(error), "code": error.code}, status=status.HTTP_400_BAD_REQUEST
            )

        return Response(
            DocumentInstanceSerializer(contract).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class DocumentInstanceVoidAPIView(APIView):
    """Void a proforma document instance."""

    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        responses={
            200: DocumentInstanceSerializer,
            400: OpenApiResponse(description="Document is not a proforma or is already voided."),
        }
    )
    def post(self, request, id):
        try:
            instance = void_proforma(
                document_instance_id=id,
                actor=request.user,
                reason=request.data.get("reason", ""),
            )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except ProformaActionError as error:
            return Response(
                {"detail": str(error), "code": error.code}, status=status.HTTP_400_BAD_REQUEST
            )

        return Response(DocumentInstanceSerializer(instance).data, status=status.HTTP_200_OK)


class DocumentInstanceRetrieveAPIView(APIView):
    """Retrieve a document instance by its UUID."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [HasPrivateDocumentAccess]

    @extend_schema(responses={200: DocumentInstanceSerializer})
    def get(self, request, id):
        instance = get_document_instance_by_id(document_instance_id=id)
        if instance is None:
            raise Http404("Document instance not found.")
        require_private_document_actor(actor=request.user, document_instance=instance)
        return Response(DocumentInstanceSerializer(instance).data, status=status.HTTP_200_OK)


class DocumentInstanceOverrideContentAPIView(APIView):
    """Save directly edited HTML content for a preparation sheet document instance."""

    http_method_names = ["post", "head", "options"]
    permission_classes = [HasReservationSensitiveAccess]

    @extend_schema(
        request=DocumentInstanceOverrideContentSerializer,
        responses={
            200: DocumentInstanceSerializer,
            400: OpenApiResponse(
                description="Invalid HTML content or override not allowed for this document."
            ),
        },
    )
    def post(self, request, id):
        serializer = DocumentInstanceOverrideContentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        html_content = serializer.validated_data["html_content"]

        try:
            instance = override_document_instance_content(
                document_instance_id=id,
                html_content=html_content,
                actor=request.user,
            )
        except DocumentInstance.DoesNotExist:
            raise Http404("Document instance not found.")
        except DocumentRuntimeGenerationError as error:
            return Response(
                {
                    "detail": str(error),
                    "code": getattr(error, "code", "document_content_override_failed"),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(DocumentInstanceSerializer(instance).data, status=status.HTTP_200_OK)


class DocumentInstanceListAPIView(APIView):
    """Globally list document instances with optional filtering."""

    http_method_names = ["get", "head", "options"]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="document_type",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="business_scope",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="status",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="customer_id",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="date_from",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="date_to",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="search",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="ordering",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
        ],
        responses={
            200: DocumentInstanceListSerializer(many=True),
            403: OpenApiResponse(description="Unauthorized."),
        },
    )
    def get(self, request):
        qs = list_all_document_instances(
            document_type=request.query_params.get("document_type"),
            business_scope=request.query_params.get("business_scope"),
            status=request.query_params.get("status"),
            customer_id=request.query_params.get("customer_id"),
            date_from=request.query_params.get("date_from"),
            date_to=request.query_params.get("date_to"),
            search=request.query_params.get("search"),
            ordering=request.query_params.get("ordering", "-created_at"),
        )
        serializer = DocumentInstanceListSerializer(qs, many=True)
        return Response(serializer.data)

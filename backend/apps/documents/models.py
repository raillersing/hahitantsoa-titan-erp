from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.common.models import AuditableModel, SoftDeleteModel, TimestampedModel, UUIDModel
from apps.customers.models import Customer
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft


class DocumentInstanceStatus(models.TextChoices):
    PREPARED = "prepared", "prepared"
    GENERATED = "generated", "generated"
    ISSUED = "issued", "issued"
    VOIDED = "voided", "voided"


DOCUMENT_INSTANCE_STATUS_VALUES = [status.value for status in DocumentInstanceStatus]


class UploadedAttachmentCategory(models.TextChoices):
    CIN = "CIN", "CIN"
    PASSPORT = "Passeport", "Passeport"
    ADDRESS_PROOF = "Justificatif domicile", "Justificatif domicile"
    NIF = "NIF", "NIF"
    STAT = "STAT", "STAT"
    RCS = "RCS", "RCS"
    LOGO = "Logo", "Logo"
    EMAIL = "Pièce jointe email", "Pièce jointe email"
    PAYMENT_PROOF = "Justificatif paiement", "Justificatif paiement"
    PAYMENT_RECEIPT = "Reçu", "Reçu"
    PAYMENT_MOBILE = "Capture Mobile Money", "Capture Mobile Money"
    PAYMENT_CHEQUE = "Copie chèque", "Copie chèque"
    PAYMENT_TRANSFER = "Bordereau virement", "Bordereau virement"
    PAYMENT_CARD = "Preuve carte bancaire", "Preuve carte bancaire"
    OTHER = "Autre", "Autre"


def uploaded_attachment_path(instance, filename: str) -> str:
    if instance.customer_id:
        owner_reference = instance.customer.public_reference
        owner_folder = f"customers/{owner_reference}"
    elif instance.reservation_draft_id:
        owner_folder = f"reservations/{instance.reservation_draft.public_reference}"
    elif instance.hahitantsoa_event_draft_id:
        owner_folder = f"events/{instance.hahitantsoa_event_draft.public_reference}"
    else:
        owner_folder = "unassigned"
    return f"private_attachments/{owner_folder}/attachments/{instance.id}/{filename}"


class UploadedAttachment(UUIDModel, TimestampedModel, AuditableModel, SoftDeleteModel):
    customer = models.ForeignKey(
        Customer,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="uploaded_attachments",
    )
    reservation_draft = models.ForeignKey(
        ReservationDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="uploaded_attachments",
    )
    hahitantsoa_event_draft = models.ForeignKey(
        HahitantsoaEventDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="uploaded_attachments",
    )
    category = models.CharField(
        max_length=64,
        choices=UploadedAttachmentCategory.choices,
    )
    label = models.CharField(max_length=160, blank=True, default="")
    file = models.FileField(upload_to=uploaded_attachment_path, max_length=512)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=128)
    size_bytes = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)

    class Meta:
        ordering = ["-created_at", "id"]
        verbose_name = "Uploaded attachment"
        verbose_name_plural = "Uploaded attachments"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(customer__isnull=False)
                    | models.Q(reservation_draft__isnull=False)
                    | models.Q(hahitantsoa_event_draft__isnull=False)
                ),
                name="uploaded_attachment_has_owner",
            ),
            models.CheckConstraint(
                condition=~(
                    models.Q(reservation_draft__isnull=False)
                    & models.Q(hahitantsoa_event_draft__isnull=False)
                ),
                name="uploaded_attachment_single_reservation_scope",
            ),
        ]

    def clean(self) -> None:
        from django.core.exceptions import ValidationError

        if self.reservation_draft_id and self.customer_id:
            if self.reservation_draft.customer_id != self.customer_id:
                raise ValidationError("Attachment customer must match reservation customer.")
        if self.hahitantsoa_event_draft_id and self.customer_id:
            if self.hahitantsoa_event_draft.customer_id != self.customer_id:
                raise ValidationError("Attachment customer must match event customer.")
        if self.category in {
            UploadedAttachmentCategory.PAYMENT_PROOF,
            UploadedAttachmentCategory.PAYMENT_RECEIPT,
            UploadedAttachmentCategory.PAYMENT_MOBILE,
            UploadedAttachmentCategory.PAYMENT_CHEQUE,
            UploadedAttachmentCategory.PAYMENT_TRANSFER,
            UploadedAttachmentCategory.PAYMENT_CARD,
        }:
            if not self.reservation_draft_id and not self.hahitantsoa_event_draft_id:
                raise ValidationError("Payment attachments require a reservation scope.")


class DocumentInstance(UUIDModel, TimestampedModel):
    effective_contract_application = models.ForeignKey(
        "documents.ContractRevisionApplication",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="operational_documents",
    )
    bare_rental_composition_snapshot = models.JSONField(null=True, default=None, editable=False)
    event_period_snapshot = models.JSONField(null=True, default=None, editable=False)
    invoice_amount_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, editable=False
    )
    reservation_draft = models.ForeignKey(
        ReservationDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="document_instances",
    )
    hahitantsoa_event_draft = models.ForeignKey(
        HahitantsoaEventDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="document_instances",
    )
    customer = models.ForeignKey(
        Customer,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="document_instances",
    )
    template_key = models.CharField(max_length=128)
    template_version = models.CharField(max_length=32)
    template_label = models.CharField(max_length=255)
    business_scope = models.CharField(max_length=32)
    document_type = models.CharField(max_length=128)
    template_status = models.CharField(max_length=64)
    template_source_kind = models.CharField(max_length=64)
    template_source_reference = models.TextField()
    template_path = models.CharField(max_length=512)
    template_preview_path = models.CharField(max_length=512)
    template_validated_by_client = models.BooleanField(default=False)
    template_notes = models.TextField(blank=True)
    document_reference = models.CharField(max_length=64, blank=True, default="")
    reservation_public_reference = models.CharField(max_length=32)
    reservation_status = models.CharField(max_length=32)
    customer_display_name = models.CharField(max_length=255)
    customer_party_type = models.CharField(max_length=16, blank=True)
    customer_email = models.EmailField(blank=True)
    customer_phone = models.CharField(max_length=64, blank=True)
    customer_contact_points_snapshot = models.JSONField(default=list, blank=True)
    customer_address = models.TextField(blank=True)
    customer_civilite = models.CharField(max_length=16, blank=True)
    customer_birth_date = models.DateField(null=True, blank=True)
    customer_birth_place = models.CharField(max_length=255, blank=True)
    customer_id_type = models.CharField(max_length=32, blank=True)
    customer_id_number = models.CharField(max_length=128, blank=True)
    customer_id_issue_date = models.DateField(null=True, blank=True)
    customer_id_issue_place = models.CharField(max_length=255, blank=True)
    customer_id_duplicata_date = models.DateField(null=True, blank=True)
    customer_id_duplicata_place = models.CharField(max_length=255, blank=True)
    customer_nif = models.CharField(max_length=128, blank=True)
    customer_stat = models.CharField(max_length=128, blank=True)
    customer_rcs = models.CharField(max_length=128, blank=True)
    customer_representative_name = models.CharField(max_length=255, blank=True)
    customer_representative_role = models.CharField(max_length=255, blank=True)
    bank_profile = models.ForeignKey(
        "finance.FinanceBankProfile",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="document_instances",
    )
    bank_name = models.CharField(max_length=255, blank=True)
    bank_branch = models.CharField(max_length=255, blank=True)
    bank_account_holder = models.CharField(max_length=255, blank=True)
    bank_account_number = models.CharField(max_length=128, blank=True)
    bank_rib = models.CharField(max_length=128, blank=True)
    bank_iban = models.CharField(max_length=128, blank=True)
    bank_swift_bic = models.CharField(max_length=32, blank=True)
    status = models.CharField(
        max_length=32,
        choices=DocumentInstanceStatus.choices,
        default=DocumentInstanceStatus.PREPARED,
    )
    prepared_at = models.DateTimeField(default=timezone.now)
    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    void_reason = models.TextField(blank=True)
    content_checksum = models.CharField(max_length=128, null=True, blank=True)
    storage_path = models.CharField(max_length=512, null=True, blank=True)
    generated_content_size_bytes = models.PositiveIntegerField(null=True, blank=True)
    pdf_storage_path = models.CharField(max_length=512, null=True, blank=True)
    pdf_generated_at = models.DateTimeField(null=True, blank=True)
    pdf_content_checksum = models.CharField(max_length=128, null=True, blank=True)
    proforma_validity_days = models.PositiveSmallIntegerField(null=True, blank=True)
    document_date = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    amendment_sequence = models.PositiveSmallIntegerField(null=True, blank=True)
    amendment_source_document_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Document instance"
        verbose_name_plural = "Document instances"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=DOCUMENT_INSTANCE_STATUS_VALUES),
                name="document_instance_status_allowed",
            ),
            models.CheckConstraint(
                condition=(
                    ~(
                        models.Q(reservation_draft__isnull=False)
                        & models.Q(hahitantsoa_event_draft__isnull=False)
                    )
                ),
                name="document_instance_single_draft_link",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        ~models.Q(status=DocumentInstanceStatus.VOIDED)
                        & models.Q(voided_at__isnull=True)
                        & models.Q(voided_by__isnull=True)
                    )
                    | (
                        models.Q(status=DocumentInstanceStatus.VOIDED)
                        & models.Q(voided_at__isnull=False)
                        & models.Q(voided_by__isnull=False)
                    )
                ),
                name="document_instance_voided_marker_consistent",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.template_key} - {self.reservation_public_reference}"


class DocumentTemplateStatus(models.TextChoices):
    DRAFT = "draft", "draft"
    ACTIVE = "active", "active"
    ARCHIVED = "archived", "archived"


DOCUMENT_TEMPLATE_STATUS_VALUES = [s.value for s in DocumentTemplateStatus]


class DocumentTemplate(UUIDModel, TimestampedModel):
    code = models.CharField(max_length=128, unique=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    family = models.CharField(max_length=128, blank=True, default="")
    business_scope = models.CharField(max_length=32)
    document_type = models.CharField(max_length=128)
    status = models.CharField(
        max_length=32,
        choices=DocumentTemplateStatus.choices,
        default=DocumentTemplateStatus.DRAFT,
    )

    class Meta:
        ordering = ["code", "id"]
        verbose_name = "Document template"
        verbose_name_plural = "Document templates"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=DOCUMENT_TEMPLATE_STATUS_VALUES),
                name="document_template_status_allowed",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} ({self.name})"


class DocumentTemplateVersion(UUIDModel, TimestampedModel):
    template = models.ForeignKey(
        DocumentTemplate,
        on_delete=models.CASCADE,
        related_name="versions",
    )
    version = models.CharField(max_length=32)
    status = models.CharField(
        max_length=32,
        choices=DocumentTemplateStatus.choices,
        default=DocumentTemplateStatus.DRAFT,
    )
    body_html = models.TextField(blank=True, default="")
    header_html = models.TextField(blank=True, default="")
    footer_html = models.TextField(blank=True, default="")
    css = models.TextField(blank=True, default="")
    variables_schema = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["template", "version", "id"]
        verbose_name = "Document template version"
        verbose_name_plural = "Document template versions"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=DOCUMENT_TEMPLATE_STATUS_VALUES),
                name="document_template_version_status_allowed",
            ),
            models.UniqueConstraint(
                fields=["template", "version"],
                name="document_template_version_unique_per_template",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.template.code} v{self.version}"


class NumberingSequenceBrand(models.TextChoices):
    TITAN = "titan", "Titan"
    HAHITANTSOA = "hahitantsoa", "Hahitantsoa"


class NumberingSequenceType(models.TextChoices):
    PROFORMA = "proforma", "Proforma"
    INVOICE = "invoice", "Facture"
    DELIVERY_NOTE = "delivery_note", "Bon de sortie / livraison"


class NumberingSequence(UUIDModel, TimestampedModel, AuditableModel):
    brand = models.CharField(
        max_length=32,
        choices=NumberingSequenceBrand.choices,
    )
    sequence_type = models.CharField(
        max_length=32,
        choices=NumberingSequenceType.choices,
        default=NumberingSequenceType.PROFORMA,
    )
    year = models.PositiveIntegerField()
    prefix = models.CharField(max_length=16, blank=True, default="")
    next_number = models.PositiveIntegerField(default=1)
    padding = models.PositiveSmallIntegerField(default=3)
    suffix_template = models.CharField(max_length=32, default="/{year}")

    class Meta:
        ordering = ["brand", "sequence_type", "-year"]
        constraints = [
            models.UniqueConstraint(
                fields=["brand", "sequence_type", "year"],
                name="unique_brand_sequence_type_year",
            )
        ]

    def __str__(self) -> str:
        return f"Sequence {self.brand} {self.sequence_type} {self.year} (next: {self.next_number})"

    def format_reference(self, number: int) -> str:
        formatted_num = f"{number:0{self.padding}d}"
        suffix = (
            self.suffix_template.format(year=self.year)
            if "{year}" in self.suffix_template
            else self.suffix_template
        )
        return f"{self.prefix}{formatted_num}{suffix}"


class ContractRevisionProposal(UUIDModel):
    """Frozen new-revision content; never a signed or effective revision."""

    reservation_draft = models.ForeignKey(
        ReservationDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="contract_revision_proposals",
    )
    hahitantsoa_event_draft = models.ForeignKey(
        HahitantsoaEventDraft,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="contract_revision_proposals",
    )
    revision_number = models.PositiveIntegerField()
    predecessor = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="successors"
    )
    canonical_content = models.BinaryField(editable=False)
    content_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["revision_number", "created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(reservation_draft__isnull=False, hahitantsoa_event_draft__isnull=True)
                    | models.Q(
                        reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=False
                    )
                ),
                name="contract_revision_proposal_single_owner",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revision_number=1, predecessor__isnull=True)
                    | models.Q(revision_number__gt=1, predecessor__isnull=False)
                ),
                name="contract_revision_proposal_predecessor",
            ),
        ]


class ContractRevisionApplication(UUIDModel):
    """Append-only receipt of a completed, independently verified application.

    Only a future trusted transactional application service may create receipts.
    The model and its constraints do not establish signature validity by themselves.
    """

    reservation_draft = models.ForeignKey(
        ReservationDraft, null=True, blank=True, on_delete=models.PROTECT
    )
    hahitantsoa_event_draft = models.ForeignKey(
        HahitantsoaEventDraft, null=True, blank=True, on_delete=models.PROTECT
    )
    proposal = models.OneToOneField(
        ContractRevisionProposal, on_delete=models.PROTECT, related_name="application"
    )
    predecessor_application = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="successor"
    )
    revision_number = models.PositiveIntegerField()
    operation_id = models.UUIDField(unique=True, editable=False)
    provider = models.CharField(max_length=64)
    proof_id = models.CharField(max_length=255)
    signed_pdf_sha256 = models.CharField(max_length=64)
    applied_at = models.DateTimeField(auto_now_add=True)
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["revision_number", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(reservation_draft__isnull=False, hahitantsoa_event_draft__isnull=True)
                    | models.Q(
                        reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=False
                    )
                ),
                name="contract_application_single_owner",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revision_number=1, predecessor_application__isnull=True)
                    | models.Q(revision_number__gt=1, predecessor_application__isnull=False)
                ),
                name="contract_application_predecessor",
            ),
            models.UniqueConstraint(
                fields=["reservation_draft", "revision_number"],
                name="contract_application_titan_revision",
            ),
            models.UniqueConstraint(
                fields=["hahitantsoa_event_draft", "revision_number"],
                name="contract_application_event_revision",
            ),
            models.UniqueConstraint(
                fields=["provider", "proof_id"], name="contract_application_provider_proof"
            ),
            models.CheckConstraint(
                condition=models.Q(signed_pdf_sha256__regex=r"^[0-9a-f]{64}$"),
                name="contract_application_signed_digest",
            ),
            models.CheckConstraint(
                condition=~models.Q(provider="") & ~models.Q(proof_id=""),
                name="contract_application_proof_present",
            ),
        ]


class ContractScanReview(UUIDModel):
    """Immutable human review of a paper-signed scan; not a digital signature."""

    proposal = models.ForeignKey(
        ContractRevisionProposal, on_delete=models.PROTECT, related_name="scan_reviews"
    )
    attachment = models.OneToOneField(UploadedAttachment, on_delete=models.PROTECT)
    scan_sha256 = models.CharField(max_length=64)
    approved = models.BooleanField()
    review_note = models.TextField()
    reviewed_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(reviewed_by=models.F("uploaded_by")),
                name="contract_scan_distinct_reviewer",
            ),
            models.CheckConstraint(
                condition=models.Q(scan_sha256__regex=r"^[0-9a-f]{64}$"),
                name="contract_scan_digest",
            ),
            models.CheckConstraint(
                condition=~models.Q(review_note=""), name="contract_scan_note_present"
            ),
            models.UniqueConstraint(
                fields=["scan_sha256"],
                condition=models.Q(approved=True),
                name="contract_scan_unique_approved_digest",
            ),
        ]


class PreconfirmationContractRevision(UUIDModel, TimestampedModel):
    """An immutable request to replace a signed contract before confirmation."""

    predecessor_document = models.ForeignKey(
        DocumentInstance,
        on_delete=models.PROTECT,
        related_name="preconfirmation_revisions",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
    )
    reason = models.CharField(max_length=1000)
    previous_terms = models.JSONField()
    requested_lines = models.JSONField()
    proposed_terms = models.JSONField(default=dict, blank=True)
    preview_html = models.TextField(blank=True, default="")


class PreconfirmationRevisionClosure(UUIDModel, TimestampedModel):
    """Append-only record closing a proposal by abandonment or replacement."""

    proposal = models.OneToOneField(
        PreconfirmationContractRevision, on_delete=models.PROTECT, related_name="closure"
    )
    replacement = models.OneToOneField(
        PreconfirmationContractRevision,
        on_delete=models.PROTECT,
        related_name="replaced_proposal_closure",
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=1000)


class PreconfirmationRevisionIssuance(UUIDModel, TimestampedModel):
    """Append-only record of the definitive revised contract PDF issued for signing."""

    proposal = models.OneToOneField(
        PreconfirmationContractRevision, on_delete=models.PROTECT, related_name="issuance"
    )
    issued_document = models.OneToOneField(
        DocumentInstance, on_delete=models.PROTECT, related_name="preconfirmation_issuance"
    )
    canonical_snapshot = models.BinaryField(editable=False)
    snapshot_sha256 = models.CharField(max_length=64, editable=False)
    pdf_sha256 = models.CharField(max_length=64, editable=False)
    pdf_size_bytes = models.PositiveIntegerField(editable=False)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(snapshot_sha256__regex=r"^[0-9a-f]{64}$"),
                name="preconf_issuance_snapshot_digest",
            ),
            models.CheckConstraint(
                condition=models.Q(pdf_sha256__regex=r"^[0-9a-f]{64}$"),
                name="preconf_issuance_pdf_digest",
            ),
            models.CheckConstraint(
                condition=models.Q(pdf_size_bytes__gt=0),
                name="preconf_issuance_pdf_nonempty",
            ),
        ]


class PreconfirmationRevisionApplication(UUIDModel, TimestampedModel):
    """Append-only record of a verified signature applied transactionally before confirmation."""

    proposal = models.OneToOneField(
        PreconfirmationContractRevision, on_delete=models.PROTECT, related_name="application"
    )
    issuance = models.OneToOneField(
        PreconfirmationRevisionIssuance, on_delete=models.PROTECT, related_name="application"
    )
    applied_document = models.OneToOneField(
        DocumentInstance, on_delete=models.PROTECT, related_name="preconfirmation_application"
    )
    operation_id = models.UUIDField(unique=True, editable=False)
    provider = models.CharField(max_length=64)
    proof_id = models.CharField(max_length=255)
    signed_pdf_sha256 = models.CharField(max_length=64)
    previous_contract_sha256 = models.CharField(max_length=64)
    titansign_request_id = models.UUIDField(null=True, blank=True)
    titansign_outbox_event_id = models.UUIDField(null=True, blank=True)
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "proof_id"],
                name="preconf_application_provider_proof",
            ),
            models.CheckConstraint(
                condition=models.Q(signed_pdf_sha256__regex=r"^[0-9a-f]{64}$"),
                name="preconf_application_signed_digest",
            ),
            models.CheckConstraint(
                condition=models.Q(previous_contract_sha256__regex=r"^[0-9a-f]{64}$"),
                name="preconf_application_previous_digest",
            ),
            models.CheckConstraint(
                condition=~models.Q(provider="") & ~models.Q(proof_id=""),
                name="preconf_application_proof_present",
            ),
        ]

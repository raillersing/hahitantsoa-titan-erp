"""Read-only audit of commercial dossier and invoice inconsistencies."""

import json
from collections import Counter

from django.core.management.base import BaseCommand
from django.db.models import Q

from apps.billing.models import BillingInvoice
from apps.documents.models import DocumentInstance
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft


class Command(BaseCommand):
    help = "Audit commercial lifecycle and final invoice linkage without modifying data."

    def handle(self, *args, **options):
        issues = []
        for domain, model in (
            ("titan", ReservationDraft),
            ("hahitantsoa", HahitantsoaEventDraft),
        ):
            drafts = model.objects.filter(is_deleted=False, status="confirmed").filter(
                Q(contract_signed_at__isnull=True)
                | Q(required_deposit_received_at__isnull=True)
                | Q(confirmed_at__isnull=True)
            )
            for draft_id in drafts.values_list("id", flat=True).iterator():
                issues.append(
                    {
                        "code": "confirmation_markers_missing",
                        "domain": domain,
                        "dossier_id": str(draft_id),
                    }
                )

        active_invoices = DocumentInstance.objects.filter(
            template_key__in=("titan.invoice.v1", "hahitantsoa.invoice.v1"),
            status__in=("generated", "issued"),
        )
        has_path = Q(pdf_storage_path__isnull=False) & ~Q(pdf_storage_path="")
        has_checksum = Q(pdf_content_checksum__isnull=False) & ~Q(pdf_content_checksum="")
        has_date = Q(pdf_generated_at__isnull=False)
        incomplete = active_invoices.filter(
            Q(status="issued") | has_path | has_checksum | has_date
        ).exclude(has_path & has_checksum & has_date)
        for doc in incomplete.iterator():
            missing = [
                field
                for field in ("pdf_storage_path", "pdf_content_checksum", "pdf_generated_at")
                if not getattr(doc, field)
            ]
            issues.append(
                {
                    "code": "invoice_pdf_metadata_incomplete",
                    "document_id": str(doc.pk),
                    "domain": doc.business_scope,
                    "missing_fields": missing,
                    "requires_review": True,
                }
            )

        final_documents = (
            active_invoices.filter(pdf_generated_at__isnull=False)
            .exclude(pdf_storage_path__isnull=True)
            .exclude(pdf_storage_path="")
            .exclude(pdf_content_checksum__isnull=True)
            .exclude(pdf_content_checksum="")
            .order_by("template_key", "document_reference", "id")
        )
        groups = {}
        for doc in final_documents.iterator():
            key = (doc.template_key, doc.document_reference)
            if not doc.document_reference:
                issues.append({"code": "invoice_reference_missing", "document_id": str(doc.pk)})
            else:
                groups.setdefault(key, []).append(str(doc.pk))
            linked = BillingInvoice.objects.filter(document_instance_id=doc.pk).first()
            dossier_id = doc.reservation_draft_id or doc.hahitantsoa_event_draft_id
            domain = "titan" if doc.reservation_draft_id else "hahitantsoa"
            if not dossier_id:
                issues.append({"code": "invoice_without_dossier", "document_id": str(doc.pk)})
                continue
            scope = (
                Q(reservation_draft_id=dossier_id)
                if domain == "titan"
                else Q(hahitantsoa_event_draft_id=dossier_id)
            )
            if linked:
                if (
                    doc.invoice_amount_snapshot is not None
                    and linked.amount != doc.invoice_amount_snapshot
                ):
                    issues.append(
                        {
                            "code": "invoice_link_amount_mismatch",
                            "document_id": str(doc.pk),
                            "billing_invoice_id": str(linked.pk),
                            "domain": domain,
                            "dossier_id": str(dossier_id),
                            "invoice_amount_snapshot": str(doc.invoice_amount_snapshot),
                            "billing_amount": str(linked.amount),
                            "requires_review": True,
                        }
                    )
                if (
                    linked.reservation_draft_id != doc.reservation_draft_id
                    or linked.hahitantsoa_event_draft_id != doc.hahitantsoa_event_draft_id
                ):
                    issues.append(
                        {
                            "code": "invoice_link_wrong_dossier",
                            "document_id": str(doc.pk),
                            "billing_invoice_id": str(linked.pk),
                        }
                    )
                if linked.invoice_status == "cancelled":
                    issues.append(
                        {
                            "code": "active_pdf_linked_to_cancelled_invoice",
                            "document_id": str(doc.pk),
                            "billing_invoice_id": str(linked.pk),
                        }
                    )
                continue
            candidates = list(
                BillingInvoice.objects.filter(scope, source_kind="commercial_closeout")
                .exclude(invoice_status="cancelled")
                .order_by("issued_at", "id")
            )
            issues.append(
                {
                    "code": "invoice_pdf_without_billing_record",
                    "document_id": str(doc.pk),
                    "domain": domain,
                    "dossier_id": str(dossier_id),
                    "reference": doc.document_reference,
                    "candidate_billing_records": [
                        {
                            "id": str(invoice.pk),
                            "number": invoice.number,
                            "amount": str(invoice.amount),
                            "status": invoice.invoice_status,
                            "document_id": (
                                str(invoice.document_instance_id)
                                if invoice.document_instance_id
                                else None
                            ),
                        }
                        for invoice in candidates
                    ],
                    "candidate_total": str(sum(invoice.amount for invoice in candidates)),
                    "requires_review": True,
                }
            )
        for (template_key, reference), ids in groups.items():
            if len(ids) > 1:
                issues.append(
                    {
                        "code": "invoice_reference_multiple_artifacts",
                        "template_key": template_key,
                        "reference": reference,
                        "document_ids": ids,
                    }
                )
        self.stdout.write(
            json.dumps(
                {
                    "read_only": True,
                    "counts": dict(sorted(Counter(issue["code"] for issue in issues).items())),
                    "issues": issues,
                },
                indent=2,
            )
        )

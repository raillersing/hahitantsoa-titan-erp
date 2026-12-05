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

        final_documents = (
            DocumentInstance.objects.filter(
                template_key__in=("titan.invoice.v1", "hahitantsoa.invoice.v1"),
                status__in=("generated", "issued"),
                pdf_generated_at__isnull=False,
            )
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
            if not BillingInvoice.objects.filter(document_instance_id=doc.pk).exists():
                issues.append(
                    {"code": "invoice_pdf_without_billing_record", "document_id": str(doc.pk)}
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

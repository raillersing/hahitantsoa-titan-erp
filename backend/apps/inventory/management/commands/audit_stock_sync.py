"""Read an anonymous aggregate without rewriting historical stock."""

import json
from collections import Counter
from datetime import timedelta
from hashlib import sha256
from itertools import batched

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone

from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
    PreconfirmationContractRevision,
    PreconfirmationRevisionApplication,
    PreconfirmationRevisionIssuance,
)
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.inventory.quantity_availability import period_commitments
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.material_package.models import DossierPackageSelection, MaterialPackageLine
from apps.payments.models import Payment
from apps.reservations.models import ReservationDraft, ReservationDraftLine


class Command(BaseCommand):
    help = "Aggregate STOCK-SYNC anomalies and OFF/ON differences; writes JSON to stdout."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=90, help="Commitment horizon from now.")
        parser.add_argument(
            "--commercial-summary",
            action="store_true",
            help="Include anonymous dossier, document, payment and pack integrity counts.",
        )

        parser.add_argument(
            "--verify-pdf-media",
            action="store_true",
            help="Check stored PDF files on the authorized media copy.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        if not 1 <= days <= 3650:
            raise CommandError("--days must be between 1 and 3650.")
        if connection.vendor != "postgresql":
            raise CommandError("This audit requires PostgreSQL.")

        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            at = timezone.now()
            end = at + timedelta(days=days)
            report = self.collect(at, end)
            if options["commercial_summary"]:
                report["commercial_counts"] = self.collect_commercial(at, end)
                report["signature_outbox"] = self.collect_signature_outbox(at)
            if options["verify_pdf_media"]:
                pdf_metadata = list(
                    DocumentInstance.objects.filter(pdf_generated_at__isnull=False).values_list(
                        "pdf_storage_path", "pdf_content_checksum"
                    )
                )
        if options["verify_pdf_media"]:
            report["pdf_media_counts"] = self.check_pdf_media(pdf_metadata)
        self.stdout.write(json.dumps(report, sort_keys=True))

    def collect(self, at, end):
        counts = Counter(
            references=0,
            zero_without_stock_evidence=0,
            zero_with_stock_evidence=0,
            excess_commitment_references=0,
            off_on_difference_references=0,
            negative_ledger_balance=0,
            reported_damage_exceeds_on_hand=0,
            returns_exceed_outbound=0,
        )
        effective_movements = InventoryStockMovement.objects.filter(
            inventory_item_id=OuterRef("pk"), effective_at__lte=at
        )
        items = (
            InventoryItem.objects.filter(is_deleted=False, kind__in=("article", "material"))
            .annotate(has_movements=Exists(effective_movements))
            .order_by("pk")
        )
        for batch in batched(items.iterator(chunk_size=500), 500):
            period = {"at": at, "start_at": at, "end_at": end}
            off = inventory_stock_summaries(batch, **period, quantitative=False)
            on = inventory_stock_summaries(batch, **period, quantitative=True)
            demand = period_commitments([item.pk for item in batch], **period)
            for item in batch:
                legacy, candidate = off[item.pk], on[item.pk]
                counts["references"] += 1
                counts.update(legacy["stock_anomalies"])
                if legacy["current_stock"] == 0:
                    key = (
                        "zero_with_stock_evidence"
                        if item.reported_inventory_quantity or item.has_movements
                        else "zero_without_stock_evidence"
                    )
                    counts[key] += 1
                if demand[item.pk][0] > legacy["healthy_stock"]:
                    counts["excess_commitment_references"] += 1
                if any(
                    legacy[key] != candidate[key]
                    for key in ("available_stock", "reserved_stock", "availability_blocked")
                ):
                    counts["off_on_difference_references"] += 1

        blocks = InventoryAvailability.objects.filter(
            is_deleted=False,
            inventory_item__is_deleted=False,
            inventory_item__kind__in=("article", "material"),
            start_at__lt=end,
            end_at__gt=at,
        )
        no_owner = Q(reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=True)
        counts["manual_blocked_rows"] = blocks.filter(no_owner, status="blocked").count()
        blocks = blocks.filter(status="reserved")
        live_titan = Q(reservation_draft__is_deleted=False, reservation_draft__status="confirmed")
        live_event = Q(
            hahitantsoa_event_draft__is_deleted=False,
            hahitantsoa_event_draft__status="confirmed",
        )
        counts["orphan_reserved_blocks"] = blocks.filter(
            no_owner | (~live_titan & ~live_event)
        ).count()
        titan_line = ReservationDraftLine.objects.filter(
            reservation_draft_id=OuterRef("reservation_draft_id"),
            inventory_item_id=OuterRef("inventory_item_id"),
            is_deleted=False,
            quantity__gt=0,
        )
        event_line = HahitantsoaEventDraftLine.objects.filter(
            event_draft_id=OuterRef("hahitantsoa_event_draft_id"),
            inventory_item_id=OuterRef("inventory_item_id"),
            is_deleted=False,
            quantity__gt=0,
        )
        counts["reserved_blocks_without_live_line"] = (
            blocks.annotate(titan_line=Exists(titan_line), event_line=Exists(event_line))
            .filter((live_titan & Q(titan_line=False)) | (live_event & Q(event_line=False)))
            .count()
        )
        return {"period_start": at.isoformat(), "period_end": end.isoformat(), "counts": counts}

    def collect_commercial(self, at, end):
        documents = DocumentInstance.objects.all()
        owner_missing = Q(reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=True)
        reservation_documents = Q(template_key__startswith="titan.") | Q(
            template_key__startswith="hahitantsoa."
        )
        deleted_owner = Q(reservation_draft__is_deleted=True) | Q(
            hahitantsoa_event_draft__is_deleted=True
        )
        pdf_without_hash = Q(pdf_content_checksum__isnull=True) | Q(pdf_content_checksum="")
        duplicate_blocks = (
            InventoryAvailability.objects.filter(
                is_deleted=False, status="reserved", start_at__lt=end, end_at__gt=at
            )
            .exclude(owner_missing)
            .order_by()
            .values(
                "reservation_draft_id",
                "hahitantsoa_event_draft_id",
                "inventory_item_id",
                "start_at",
                "end_at",
            )
            .annotate(rows=Count("pk"))
            .filter(rows__gt=1)
        )
        dossier_payments = Payment.objects.exclude(owner_missing)
        mismatched_receipts = dossier_payments.filter(receipt_document__isnull=False).filter(
            (
                Q(reservation_draft__isnull=False)
                & (
                    Q(receipt_document__reservation_draft__isnull=True)
                    | ~Q(receipt_document__reservation_draft=F("reservation_draft"))
                    | Q(receipt_document__hahitantsoa_event_draft__isnull=False)
                )
            )
            | (
                Q(hahitantsoa_event_draft__isnull=False)
                & (
                    Q(receipt_document__hahitantsoa_event_draft__isnull=True)
                    | ~Q(receipt_document__hahitantsoa_event_draft=F("hahitantsoa_event_draft"))
                    | Q(receipt_document__reservation_draft__isnull=False)
                )
            )
        )
        proposals = ContractRevisionProposal.objects.all()
        applications = ContractRevisionApplication.objects.all()
        preconfirmation = PreconfirmationContractRevision.objects.all()
        same_proposal_owner = Q(
            reservation_draft__isnull=False, proposal__reservation_draft=F("reservation_draft")
        ) | Q(
            hahitantsoa_event_draft__isnull=False,
            proposal__hahitantsoa_event_draft=F("hahitantsoa_event_draft"),
        )
        broken_links = applications.filter(
            ~same_proposal_owner
            | ~Q(revision_number=F("proposal__revision_number"))
            | (
                Q(revision_number__gt=1)
                & (
                    Q(proposal__predecessor__isnull=True)
                    | ~Q(predecessor_application__proposal=F("proposal__predecessor"))
                )
            )
        )
        return {
            "titan_dossiers": ReservationDraft.objects.filter(is_deleted=False).count(),
            "hahitantsoa_dossiers": HahitantsoaEventDraft.objects.filter(is_deleted=False).count(),
            "preconfirmation_proposals": preconfirmation.count(),
            "preconfirmation_active": preconfirmation.filter(
                closure__isnull=True, application__isnull=True
            ).count(),
            "preconfirmation_issued_unapplied": PreconfirmationRevisionIssuance.objects.filter(
                application__isnull=True, proposal__closure__isnull=True
            ).count(),
            "preconfirmation_applied": PreconfirmationRevisionApplication.objects.count(),
            "preconfirmation_active_without_preview": preconfirmation.filter(
                closure__isnull=True, application__isnull=True, preview_html=""
            ).count(),
            "preconfirmation_replaced": preconfirmation.filter(
                closure__replacement__isnull=False
            ).count(),
            "preconfirmation_abandoned": preconfirmation.filter(
                closure__isnull=False, closure__replacement__isnull=True
            ).count(),
            "payments_on_active_preconfirmation_revision": (
                self._count_payments_on_active_revisions()
            ),
            "contract_vs_projected_mismatch_dossiers": self._count_contract_amount_mismatches(),
            "contract_revision_proposals": proposals.count(),
            "contract_revision_proposals_without_application": proposals.filter(
                application__isnull=True
            ).count(),
            "contract_application_receipts": applications.count(),
            "contract_application_receipts_with_inconsistent_link": broken_links.count(),
            "signed_titan_drafts": ReservationDraft.objects.filter(
                is_deleted=False, status="draft", contract_signed_at__isnull=False
            ).count(),
            "signed_hahitantsoa_drafts": HahitantsoaEventDraft.objects.filter(
                is_deleted=False, status="draft", contract_signed_at__isnull=False
            ).count(),
            "reservation_documents": documents.filter(reservation_documents).count(),
            "dossier_documents_on_deleted_owners": documents.filter(deleted_owner).count(),
            "reservation_documents_without_owner": documents.filter(
                reservation_documents & owner_missing
            ).count(),
            "generated_pdfs_without_recorded_hash": documents.filter(
                pdf_without_hash, pdf_generated_at__isnull=False
            ).count(),
            "expired_proformas": documents.filter(
                document_type="proforma", valid_until__lt=at, status__in=("generated", "issued")
            ).count(),
            "dossier_payments": dossier_payments.count(),
            "payment_receipts_with_mismatched_owner": mismatched_receipts.count(),
            "duplicate_reserved_block_groups_in_horizon": duplicate_blocks.count(),
            "active_pack_lines_with_unavailable_component": MaterialPackageLine.objects.filter(
                package__is_active=True
            )
            .filter(Q(inventory_item__is_deleted=True) | Q(inventory_item__is_active=False))
            .count(),
            "dossier_package_selections_count": DossierPackageSelection.objects.count(),
            "dossier_package_underallocated_dossiers": self._count_underallocated_pack_dossiers(),
        }

    @staticmethod
    def _count_payments_on_active_revisions():
        active_titan = PreconfirmationContractRevision.objects.filter(
            closure__isnull=True,
            application__isnull=True,
            predecessor_document__reservation_draft_id=OuterRef("reservation_draft_id"),
        )
        active_event = PreconfirmationContractRevision.objects.filter(
            closure__isnull=True,
            application__isnull=True,
            predecessor_document__hahitantsoa_event_draft_id=OuterRef("hahitantsoa_event_draft_id"),
        )
        return (
            Payment.objects.annotate(
                has_active_titan_rev=Exists(active_titan),
                has_active_event_rev=Exists(active_event),
            )
            .filter(
                (Q(reservation_draft__isnull=False) & Q(has_active_titan_rev=True))
                | (Q(hahitantsoa_event_draft__isnull=False) & Q(has_active_event_rev=True))
            )
            .count()
        )

    @staticmethod
    def _count_contract_amount_mismatches():
        from decimal import Decimal

        from apps.hahitantsoa.commercial_terms import hahitantsoa_event_amounts
        from apps.reservations.commercial import reservation_amounts

        mismatches = 0
        for draft in (
            ReservationDraft.objects.filter(is_deleted=False)
            .exclude(status="cancelled")
            .prefetch_related("lines", "package_selections")
        ):
            lines = [line for line in draft.lines.all() if not line.is_deleted]
            if not lines and not draft.package_selections.all():
                continue
            _, expected_total, _ = reservation_amounts(draft=draft, lines=lines)
            if Decimal(str(draft.total_amount)).quantize(
                Decimal("0.01")
            ) != expected_total.quantize(Decimal("0.01")):
                mismatches += 1
        for draft in (
            HahitantsoaEventDraft.objects.filter(is_deleted=False)
            .exclude(status="cancelled")
            .prefetch_related("lines", "package_selections")
        ):
            lines = [line for line in draft.lines.all() if not line.is_deleted]
            _, expected_total = hahitantsoa_event_amounts(event_draft=draft, lines=lines)
            if Decimal(str(draft.total_amount)).quantize(
                Decimal("0.01")
            ) != expected_total.quantize(Decimal("0.01")):
                mismatches += 1
        return mismatches

    @staticmethod
    def _count_underallocated_pack_dossiers():
        from collections import Counter as QtyCounter
        from uuid import UUID

        underallocated = 0
        for model, fk in (
            (ReservationDraft, "reservation_draft"),
            (HahitantsoaEventDraft, "hahitantsoa_event_draft"),
        ):
            qs = (
                model.objects.filter(is_deleted=False, package_selections__isnull=False)
                .distinct()
                .prefetch_related("package_selections", "lines")
            )
            for draft in qs:
                required = QtyCounter()
                for sel in draft.package_selections.all():
                    for comp in sel.composition or []:
                        required[str(UUID(str(comp["inventory_item"])))] += sel.quantity * int(
                            comp["quantity"]
                        )
                actual = QtyCounter()
                for line in draft.lines.all():
                    if not line.is_deleted:
                        actual[str(line.inventory_item_id)] += line.quantity
                if any(actual[item_id] < qty for item_id, qty in required.items()):
                    underallocated += 1
        return underallocated

    @staticmethod
    def collect_signature_outbox(at):
        """Count mutually exclusive delivery states without reading event payloads."""
        schema = connection.ops.quote_name(settings.TITANSIGN_SCHEMA)
        table = f'{schema}."titansign_finalization_outbox"'
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT has_column_privilege(oid, 'state', 'SELECT'),
                       has_column_privilege(oid, 'attempts', 'SELECT'),
                       has_column_privilege(oid, 'available_at', 'SELECT')
                FROM pg_catalog.pg_class WHERE oid = to_regclass(%s)
                """,
                [table],
            )
            privileges = cursor.fetchone()
            if privileges is None:
                return {"status": "table_absent"}
            if not all(privileges):
                return {"status": "not_verified"}
            cursor.execute(
                f"""
                SELECT COUNT(*) FILTER (WHERE state = 'pending' AND attempts = 0),
                       COUNT(*) FILTER (WHERE state = 'pending' AND attempts > 0),
                       COUNT(*) FILTER (WHERE state = 'quarantined'),
                       COUNT(*) FILTER (WHERE state = 'delivered'),
                       COUNT(*) FILTER (WHERE state = 'pending' AND available_at <= %s),
                       COUNT(*) FILTER (WHERE state = 'pending' AND available_at > %s)
                FROM {table}
                """,
                [at, at],
            )
            waiting, retrying, quarantined, delivered, due, deferred = cursor.fetchone()
        return {
            "status": "verified",
            "waiting": waiting,
            "retrying": retrying,
            "quarantined": quarantined,
            "delivered": delivered,
            "pending_due": due,
            "pending_deferred": deferred,
        }

    @staticmethod
    def check_pdf_media(metadata):
        counts = Counter(
            verified=0,
            no_recorded_hash=0,
            missing_file=0,
            hash_mismatch=0,
            not_verified=0,
        )
        for path, expected in metadata:
            if not expected:
                counts["no_recorded_hash"] += 1
            if not path:
                counts["not_verified"] += 1
                continue
            digest = sha256()
            try:
                with default_storage.open(path, "rb") as pdf:
                    for block in iter(lambda: pdf.read(1024 * 1024), b""):
                        digest.update(block)
            except FileNotFoundError:
                counts["missing_file"] += 1
                continue
            except OSError, SuspiciousFileOperation:
                counts["not_verified"] += 1
                continue
            if not expected:
                counts["not_verified"] += 1
            elif digest.hexdigest() != expected:
                counts["hash_mismatch"] += 1
            else:
                counts["verified"] += 1
        return counts

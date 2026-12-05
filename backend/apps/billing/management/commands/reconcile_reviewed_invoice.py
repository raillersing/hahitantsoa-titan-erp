"""Dry-run first, explicitly reviewed invoice linkage."""

import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.billing.reconciliation import InvoiceReconciliationError, reconcile_reviewed_invoice
from apps.identity.permissions import is_reservation_sensitive_actor


class Command(BaseCommand):
    help = "Reconcile an existing invoice with a reviewed PDF; read-only unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--document-id", required=True, type=UUID)
        parser.add_argument("--invoice-id", required=True, type=UUID)
        parser.add_argument("--reviewed-amount", required=True)
        parser.add_argument("--reviewed-checksum", required=True)
        parser.add_argument("--actor", required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            actor = get_user_model().objects.get(username=options["actor"], is_active=True)
            if not is_reservation_sensitive_actor(actor=actor):
                raise CommandError("The audit actor lacks sensitive access.")
            result = reconcile_reviewed_invoice(
                document_id=options["document_id"],
                invoice_id=options["invoice_id"],
                reviewed_amount=Decimal(options["reviewed_amount"]),
                reviewed_checksum=options["reviewed_checksum"],
                actor=actor,
                apply=options["apply"],
            )
        except (
            ObjectDoesNotExist,
            InvoiceReconciliationError,
            InvalidOperation,
            ValidationError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, indent=2))

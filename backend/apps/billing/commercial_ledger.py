"""Read-only accounting entries, distinct from document and cash status."""

from apps.billing.models import BillingInvoice, BillingInvoiceSourceKind


def _id(value):
    return str(value) if value is not None else None


def _linked_id(row, prefix, owner, opposite, dossier_id, scope=None, document_type=None):
    value = row[prefix + "_id"]
    if value is None:
        return None, False
    valid = row[prefix + "__" + owner] == dossier_id and row[prefix + "__" + opposite] is None
    if scope is not None:
        valid = (
            valid
            and row[prefix + "__business_scope"] == scope
            and row[prefix + "__document_type"] == document_type
        )
    return (_id(value), False) if valid else (None, True)


def document_binding_conflicts(row, document_prefix, application_prefix):
    """Do not infer a ledger application for an older, unbound accounting entry."""
    application = row[application_prefix + "_id"]
    if application is None:
        return False
    return row[document_prefix + "__effective_contract_application_id"] != application


def invalid_correction_links(invoices):
    """Return IDs with missing parents or correction links participating in a cycle."""
    invalid = set()
    finished = set()
    for start in invoices:
        path = {}
        current = start
        while current is not None and current not in finished:
            if current in path:
                cycle_start = path[current]
                invalid.update(node for node, index in path.items() if index >= cycle_start)
                break
            path[current] = len(path)
            parent = invoices[current]["corrected_invoice_id"]
            if parent is not None and parent not in invoices:
                invalid.add(current)
                break
            current = parent
        finished.update(path)
    return invalid


def read_commercial_ledger(*, scope, dossier_id):
    """Read invoice and credit-note facts together in one SQL statement."""
    if scope == "titan":
        owner, opposite = "reservation_draft_id", "hahitantsoa_event_draft_id"
    elif scope == "hahitantsoa":
        owner, opposite = "hahitantsoa_event_draft_id", "reservation_draft_id"
    else:
        raise ValueError("Unsupported commercial scope.")
    fields = [
        "pk",
        "invoice_status",
        "amount",
        "corrected_invoice_id",
        "credit_notes__pk",
        "credit_notes__status",
        "credit_notes__amount",
    ]
    for prefix in ("document_instance", "credit_notes__document_instance"):
        fields.extend(
            prefix + suffix
            for suffix in (
                "_id",
                "__" + owner,
                "__" + opposite,
                "__business_scope",
                "__document_type",
                "__effective_contract_application_id",
            )
        )
    for prefix in ("contract_revision_application", "credit_notes__contract_revision_application"):
        fields.extend(prefix + suffix for suffix in ("_id", "__" + owner, "__" + opposite))
    rows = (
        BillingInvoice.objects.filter(
            **{owner: dossier_id, opposite + "__isnull": True},
            source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        )
        .order_by("issued_at", "pk", "credit_notes__issued_at", "credit_notes__pk")
        .values(*fields)
    )
    invoices = {}
    notes = set()
    requires_review = False
    for row in rows:
        invoice_id = _id(row["pk"])
        invoice = invoices.get(invoice_id)
        if invoice is None:
            doc_id, bad_doc = _linked_id(
                row, "document_instance", owner, opposite, dossier_id, scope, "invoice"
            )
            app_id, bad_app = _linked_id(
                row, "contract_revision_application", owner, opposite, dossier_id
            )
            if document_binding_conflicts(
                row, "document_instance", "contract_revision_application"
            ):
                bad_doc = True
                doc_id = None
            status = row["invoice_status"]
            requires_review |= bad_doc or bad_app or status not in {"open", "settled", "cancelled"}
            invoice = {
                "id": invoice_id,
                "status": status,
                "amount": str(row["amount"]),
                "document_id": doc_id,
                "application_id": app_id,
                "corrected_invoice_id": _id(row["corrected_invoice_id"]),
                "credit_notes": [],
            }
            invoices[invoice_id] = invoice
        note_id = _id(row["credit_notes__pk"])
        if note_id is None:
            continue
        if note_id in notes:
            requires_review = True
            continue
        notes.add(note_id)
        doc_id, bad_doc = _linked_id(
            row,
            "credit_notes__document_instance",
            owner,
            opposite,
            dossier_id,
            scope,
            "credit_note",
        )
        app_id, bad_app = _linked_id(
            row, "credit_notes__contract_revision_application", owner, opposite, dossier_id
        )
        if document_binding_conflicts(
            row, "credit_notes__document_instance", "credit_notes__contract_revision_application"
        ):
            bad_doc = True
            doc_id = None
        status = row["credit_notes__status"]
        requires_review |= (
            bad_doc
            or bad_app
            or status not in {"issued", "applied", "cancelled"}
            or (invoice["status"] == "cancelled" and status != "cancelled")
        )
        invoice["credit_notes"].append(
            {
                "id": note_id,
                "status": status,
                "amount": str(row["credit_notes__amount"]),
                "document_id": doc_id,
                "application_id": app_id,
            }
        )
    invalid_links = invalid_correction_links(invoices)
    if invalid_links:
        requires_review = True
        for invoice_id in invalid_links:
            invoices[invoice_id]["corrected_invoice_id"] = None
    return {"requires_review": requires_review, "invoices": list(invoices.values())}

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from apps.common.dossier_lifecycle import commercial_status

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


def document(kind="proforma", status="issued", validity=1, age=1):
    return SimpleNamespace(
        pk=kind + str(age),
        document_type=kind,
        status=status,
        issued_at=NOW - timedelta(days=age),
        valid_until=NOW + timedelta(days=validity),
    )


def dossier(status="draft", documents=(), signed=False, paid=False, confirmed=False):
    return SimpleNamespace(
        status=status,
        contract_signed_at=NOW if signed else None,
        required_deposit_received_at=NOW if paid else None,
        confirmed_at=NOW if confirmed else None,
        document_instances=SimpleNamespace(all=lambda: documents),
    )


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        (dossier(), "draft"),
        (dossier(documents=[document(status="prepared")]), "draft"),
        (dossier(documents=[document(status="voided")]), "draft"),
        (dossier(documents=[document()]), "proforma_issued"),
        (dossier(documents=[document(validity=-1)]), "proforma_expired"),
        (dossier(documents=[document(validity=0)]), "proforma_issued"),
        (dossier(documents=[document("contract")]), "contract_issued"),
        (dossier(documents=[document("contract")], signed=True), "contract_signed"),
        (
            dossier(documents=[document("contract")], signed=True, paid=True),
            "confirmation_pending",
        ),
        (dossier(documents=[document("contract", validity=-1)]), "contract_expired"),
        (dossier(status="confirmed"), "confirmation_incomplete"),
        (dossier(status="confirmed", signed=True, paid=True), "confirmation_incomplete"),
        (dossier(status="confirmed", signed=True, paid=True, confirmed=True), "confirmed"),
        (dossier(status="cancelled"), "cancelled"),
        (dossier(status="archived"), "archived"),
    ],
)
def test_commercial_status(draft, expected):
    assert commercial_status(draft, now=NOW) == expected


def test_latest_issued_revision_controls_expiration():
    draft = dossier(documents=[document(validity=-1, age=3), document(validity=2, age=1)])
    assert commercial_status(draft, now=NOW) == "proforma_issued"


def test_confirmed_dossier_is_not_archived_when_old_document_expires():
    draft = dossier(
        status="confirmed",
        signed=True,
        paid=True,
        confirmed=True,
        documents=[document(validity=-1)],
    )
    assert commercial_status(draft, now=NOW) == "confirmed"

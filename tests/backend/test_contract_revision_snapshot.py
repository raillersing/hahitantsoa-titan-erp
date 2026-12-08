import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from apps.documents.contract_revision_content import (
    freeze_contract_revision_content,
    verify_contract_revision_chain,
)
from apps.documents.contract_revision_snapshot import freeze_new_dossier_revision

DOSSIER = UUID(int=1)
OTHER = UUID(int=2)


def freeze(revision=1, predecessor_sha256=None, scope="titan", dossier_id=DOSSIER):
    return freeze_contract_revision_content(
        scope=scope,
        dossier_id=dossier_id,
        revision=revision,
        predecessor_sha256=predecessor_sha256,
        content={"total_amount": "100.00"},
    )


def chain(revisions, scope="titan"):
    return verify_contract_revision_chain(scope=scope, dossier_id=DOSSIER, revisions=revisions)


def test_chain_validates_all_three_revisions():
    v1 = freeze()
    v2 = freeze(2, v1[1])
    v3 = freeze(3, v2[1])
    assert [entry["revision"] for entry in chain([v1, v2, v3])] == [1, 2, 3]
    assert chain([]) == ()


@pytest.mark.parametrize("case", ["gap", "foreign", "scope", "tampered", "format", "fork"])
def test_chain_rejects_invalid_evidence(case):
    v1 = freeze()
    bad = {
        "gap": freeze(3, v1[1]),
        "foreign": freeze(2, v1[1], dossier_id=OTHER),
        "scope": freeze(2, v1[1], scope="hahitantsoa"),
        "tampered": (v1[0] + b" ", v1[1]),
        "format": (v1[0] + b" ", hashlib.sha256(v1[0] + b" ").hexdigest()),
        "fork": freeze(2, "a" * 64),
    }[case]
    with pytest.raises(ValueError):
        chain([v1, bad])


def dossier(scope):
    start = datetime(2027, 1, 1, 9, tzinfo=UTC)
    draft = SimpleNamespace(
        pk=DOSSIER,
        customer_id=OTHER,
        public_reference="TEST-1",
        is_deleted=False,
        start_at=start,
        end_at=start + timedelta(hours=8),
        notes="Notes",
        total_amount=Decimal("100.00"),
        required_deposit_amount=Decimal("25.00"),
        subtotal_amount=Decimal("100.00"),
        delivery_fee=Decimal("0.00"),
        discount_amount=Decimal("0.00"),
        discount_reason="",
        event_name="Event",
        event_type="other",
        rental_type="logistics",
        duration_option="day",
        guest_count=20,
        venue_name="Hall",
        venue_key="hall",
        location_details="Test",
        service_notes="Service",
        bare_rental_composition=[{"label": "Chair", "quantity": 20}],
        space_rental_amount=Decimal("50.00"),
        logistics_amount=Decimal("50.00"),
    )
    line = SimpleNamespace(
        reservation_draft_id=DOSSIER if scope == "titan" else None,
        event_draft_id=DOSSIER if scope == "hahitantsoa" else None,
        is_deleted=False,
        inventory_item_id=UUID(int=3),
        quantity=2,
        notes="",
        unit_rental_price=Decimal("25.00"),
        inventory_item=SimpleNamespace(name="Chair", kind="material", breakage_price=None),
    )
    return draft, line


def capture(scope, draft, lines, terms=None):
    return freeze_new_dossier_revision(
        scope=scope,
        draft=draft,
        lines=lines,
        terms={"caution_amount": "20.00"} if terms is None else terms,
        revision=1,
        predecessor_sha256=None,
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_capture_freezes_selected_values(scope):
    draft, line = dossier(scope)
    terms = {"caution_amount": "20.00"}
    frozen, digest = capture(scope, draft, [line], terms)
    draft.total_amount = Decimal("200.00")
    line.inventory_item.name = "Changed"
    line.quantity = 8
    draft.bare_rental_composition[0]["quantity"] = 40
    terms["caution_amount"] = "50.00"
    content = json.loads(frozen)["content"]
    assert content["total_amount"] == "100.00"
    assert content["lines"][0]["name"] == "Chair"
    assert content["lines"][0]["quantity"] == 2
    assert content["terms"]["caution_amount"] == "20.00"
    if scope == "hahitantsoa":
        assert content["bare_rental_composition"][0]["quantity"] == 20
    assert capture(scope, draft, [line], terms)[1] != digest


@pytest.mark.parametrize("case", ["wrong_owner", "deleted", "duplicate", "price", "terms", "date"])
def test_capture_rejects_invalid_proposal(case):
    draft, line = dossier("titan")
    lines = [line]
    terms = {"caution_amount": "20.00"}
    if case == "wrong_owner":
        line.reservation_draft_id = OTHER
    elif case == "deleted":
        line.is_deleted = True
    elif case == "duplicate":
        lines.append(line)
    elif case == "price":
        line.unit_rental_price = Decimal("0.001")
    elif case == "terms":
        terms = {}
    elif case == "date":
        draft.end_at = draft.start_at
    with pytest.raises(ValueError):
        capture("titan", draft, lines, terms)

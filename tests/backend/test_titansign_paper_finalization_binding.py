"""Regression coverage for paper scan proof identity and final artifact separation."""

from uuid import UUID, uuid5

import pytest

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
    roles_evidence_fingerprint,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.paper_finalization_binding import (
    PAPER_SCAN_OUTBOX_NS,
    build_paper_finalization_binding,
    paper_review_outbox_event_id,
)


@pytest.fixture
def params():
    return {
        "tenant_id": UUID(int=1),
        "request_id": UUID(int=2),
        "revision_id": UUID(int=3),
        "original_sha256": "a" * 64,
        "policy_sha256": "b" * 64,
        "review_id": UUID(int=4),
        "scan_sha256": "c" * 64,
        "final_sha256": "c" * 64,
        "participants": ((UUID(int=5), "client"), (UUID(int=6), "employee")),
    }


@pytest.mark.parametrize("count", [1, 2])
def test_historical_manifest_and_role_fingerprint_are_byte_compatible(params, count):
    params["participants"] = params["participants"][:count]
    old = FinalizationBinding(
        tenant_id=params["tenant_id"],
        request_id=params["request_id"],
        revision_id=params["revision_id"],
        original_sha256=params["original_sha256"],
        policy_sha256=params["policy_sha256"],
        final_sha256=params["scan_sha256"],
        roles=tuple(
            ExpectedRoleEvidence(
                participant_id=pid,
                role=role,
                evidence_id=(
                    params["review_id"]
                    if count == 1
                    else uuid5(PAPER_SCAN_OUTBOX_NS, f"{params['review_id']}:{pid}")
                ),
                manifest_sha256=params["scan_sha256"],
                key_ref="paper_scan_review_v1",
            )
            for pid, role in params["participants"]
        ),
    )
    new = build_paper_finalization_binding(**params)
    assert new == old
    assert finalization_manifest(new) == finalization_manifest(old)
    assert roles_evidence_fingerprint(new.roles) == roles_evidence_fingerprint(old.roles)


def test_derived_pdf_retains_review_evidence_and_changes_final_manifest(params):
    raw = build_paper_finalization_binding(**params)
    params["final_sha256"] = "d" * 64
    sealed = build_paper_finalization_binding(**params)
    assert sealed.roles == raw.roles
    assert all(role.manifest_sha256 == params["scan_sha256"] for role in sealed.roles)
    assert sealed.final_sha256 != raw.final_sha256
    assert finalization_manifest(sealed) != finalization_manifest(raw)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", UUID(int=22)),
        ("request_id", UUID(int=23)),
        ("revision_id", UUID(int=24)),
        ("review_id", UUID(int=25)),
        ("policy_sha256", "d" * 64),
        ("scan_sha256", "d" * 64),
        ("final_sha256", "d" * 64),
        ("original_sha256", "d" * 64),
        ("participants", ((UUID(int=7), "client"), (UUID(int=6), "employee"))),
        ("participants", ((UUID(int=6), "employee"), (UUID(int=5), "client"))),
    ],
)
def test_each_binding_dimension_changes_manifest(params, field, value):
    previous = finalization_manifest(build_paper_finalization_binding(**params))
    params[field] = value
    assert finalization_manifest(build_paper_finalization_binding(**params)) != previous


@pytest.mark.parametrize(
    "field,value",
    [
        ("review_id", UUID(int=0)),
        ("review_id", "not-a-uuid"),
        ("scan_sha256", "z" * 64),
        ("scan_sha256", "a" * 64),
        ("final_sha256", "a" * 64),
        ("final_sha256", "x"),
        ("participants", ()),
        ("participants", ((UUID(int=5), "client"), (UUID(int=5), "employee"))),
        ("participants", ((UUID(int=5), "client"), (UUID(int=6), "client"))),
        ("participants", ((UUID(int=0), "client"),)),
        ("participants", ((UUID(int=5), ""),)),
        ("participants", ((UUID(int=5),),)),
        ("participants", [(UUID(int=5), "client")]),
    ],
)
def test_invalid_proofs_fail_closed(params, field, value):
    params[field] = value
    with pytest.raises(SignatureLifecycleError):
        build_paper_finalization_binding(**params)


def test_event_id_remains_stable_and_bound_to_review(params):
    keys = {k: params[k] for k in ("tenant_id", "request_id", "review_id")}
    event = paper_review_outbox_event_id(**keys)
    assert event == uuid5(
        PAPER_SCAN_OUTBOX_NS, f"{keys['tenant_id']}:{keys['request_id']}:{keys['review_id']}"
    )
    keys["review_id"] = UUID(int=90)
    assert paper_review_outbox_event_id(**keys) != event
    keys["review_id"] = UUID(int=0)
    with pytest.raises(SignatureLifecycleError):
        paper_review_outbox_event_id(**keys)

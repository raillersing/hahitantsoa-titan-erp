import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("erp-remote-pilot-preflight")
loader = importlib.machinery.SourceFileLoader("preflight", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)


def good():
    base, head = "a" * 40, "b" * 40
    return {
        "repository": module.REPO, "profile_state": "ACTIVE", "protection_verified": True,
        "local_scopes_reconciled": True, "operation": "ready_for_review", "force": False,
        "production_access": False, "secret_access": False, "actor": "implementer", "task_id": "synthetic-task",
        "branch": "fix/synthetic", "base": base, "live_base": base, "expected_head": head, "live_head": head,
        "cas_available": True, "checked_at": "2026-12-07T18:00:00Z", "changed_paths": ["backend/example.py"], "other_active_scopes": [["frontend"]],
        "reservation": {"id": "R1", "active": True, "human_granted": True, "owner": "implementer",
                        "task_id": "synthetic-task", "branch": "fix/synthetic", "base": base, "head": head,
                        "allowed_paths": ["backend/example.py"], "forbidden_paths": ["secrets"],
                        "expires_at": "2026-12-07T19:00:00Z", "required_gates": ["scope", "diff", "backend", "ci", "review"]},
        "required_gates": ["scope", "diff", "backend", "ci", "review"],
        "gates": {g: {"observed": "PASS", "reported": "PASS"} for g in ["scope", "diff", "backend", "ci", "review"]},
        "reviewer": "independent", "independent_review_verified": True,
    }


def test_ready_candidate_only():
    assert module.check(good()) == []


@pytest.mark.parametrize("changes,reason", [
    ({"profile_state": "PROPOSED"}, "unqualified_or_unprotected"),
    ({"protection_verified": False}, "unqualified_or_unprotected"),
    ({"local_scopes_reconciled": None}, "unknown_local_scope"),
    ({"other_active_scopes": [["backend"]]}, "overlapping_reservation"),
    ({"other_active_scopes": [["backend/example.py"]]}, "overlapping_reservation"),
    ({"live_head": "c" * 40}, "stale_head_or_no_cas"),
    ({"live_base": "c" * 40}, "stale_base"),
    ({"cas_available": False}, "stale_head_or_no_cas"),
    ({"branch": "main"}, "protected_or_unreserved_ref"),
    ({"branch": "integration/titansign-core"}, "protected_or_unreserved_ref"),
    ({"force": True}, "forbidden_force_or_access"),
    ({"operation": "delete_branch"}, "forbidden_operation"),
    ({"operation": "merge"}, "forbidden_operation"),
    ({"operation": "approve"}, "forbidden_operation"),
    ({"secret_access": True}, "forbidden_force_or_access"),
    ({"production_access": True}, "forbidden_force_or_access"),
    ({"changed_paths": ["backend/other.py"]}, "out_of_scope_or_secret_path"),
    ({"changed_paths": ["backend/../secrets/file"]}, "invalid_snapshot"),
    ({"reviewer": "implementer"}, "missing_independent_review"),
    ({"independent_review_verified": False}, "missing_independent_review"),
])
def test_negative(changes, reason):
    s = good() | changes
    assert reason in module.check(s)


@pytest.mark.parametrize("change", [{"active": False}, {"human_granted": False}, {"owner": "other"}, {"task_id": "other"}])
def test_invalid_reservation(change):
    s = good()
    s["reservation"].update(change)
    assert "no_valid_reservation" in module.check(s)


@pytest.mark.parametrize("observed,reported,reason", [
    ("SKIPPED", "PASS", "missing_or_misreported_gate:backend"),
    ("NOT_RUN", "PASS", "missing_or_misreported_gate:backend"),
    ("NOT_RUN", "NOT_RUN", "required_gate_not_pass:backend"),
    ("FAIL", "FAIL", "required_gate_not_pass:backend"),
])
def test_gate_failure(observed, reported, reason):
    s = good()
    s["gates"]["backend"] = {"observed": observed, "reported": reported}
    assert reason in module.check(s)


def test_missing_gate():
    s = good()
    del s["gates"]["backend"]
    assert "missing_or_misreported_gate:backend" in module.check(s)


def test_draft_not_run_explicit():
    s = good() | {"operation": "publish_draft"}
    s["gates"]["backend"] = {"observed": "NOT_RUN", "reported": "NOT_RUN"}
    assert module.check(s) == []


def test_reserved_secret_still_denied():
    s = good()
    s["changed_paths"] = s["reservation"]["allowed_paths"] = ["backend/.env.local"]
    assert "out_of_scope_or_secret_path" in module.check(s)


def test_cli_exit_codes():
    for s, code in [(good(), 0), (good() | {"operation": "merge"}, 1), (None, 1)]:
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(s), text=True, capture_output=True)
        assert p.returncode == code
        assert json.loads(p.stdout)["decision"] == ("BLOCK" if code else "ALLOW_CANDIDATE_ONLY")


def test_expired_reservation():
    s = good() | {"checked_at": "2026-12-07T19:00:00Z"}
    assert "expired_or_undated_reservation" in module.check(s)


def test_naive_reservation_time():
    s = good() | {"checked_at": "2026-12-07T18:00:00"}
    assert "expired_or_undated_reservation" in module.check(s)


def test_required_gate_cannot_be_removed():
    s = good()
    s["required_gates"].remove("backend")
    assert "invalid_snapshot" in module.check(s)


def test_ready_requires_ci_even_if_reservation_omits_it():
    s = good()
    s["required_gates"].remove("ci")
    s["reservation"]["required_gates"].remove("ci")
    assert "missing_independent_review" in module.check(s)

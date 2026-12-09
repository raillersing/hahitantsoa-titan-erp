import sys
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.signatures import erp_issuance
from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import (
    SignaturePolicySnapshot,
    SignatureRoleRule,
)


@pytest.fixture
def issuance(monkeypatch):
    issue = Mock()
    store = Mock()
    monkeypatch.setitem(
        sys.modules,
        "apps.signatures.policy_repository",
        SimpleNamespace(store_request_policy=store),
    )
    monkeypatch.setitem(
        sys.modules,
        "apps.signatures.request_issuance",
        SimpleNamespace(issue_signature_request=issue),
    )
    monkeypatch.setattr(
        erp_issuance, "transaction", SimpleNamespace(atomic=lambda using: nullcontext())
    )
    target = erp_issuance.ERPDocumentRevision(uuid4(), "titan", uuid4(), uuid4())
    methods = frozenset({"native_web"})
    policy = SignaturePolicySnapshot(
        "contract",
        1,
        "consent-v1",
        60,
        (SignatureRoleRule("client", methods),),
        (SignatureField(1, 0, 0, 100, 100, "client"),),
    )
    resolved = erp_issuance.AuthorizedRevision(target, "contract", "a" * 64, 1, (), methods)
    options = {
        "actor_id": uuid4(),
        "target": target,
        "resolve_authorized_revision": Mock(return_value=resolved),
        "policies": {(target.tenant_id, target.activity, "contract"): policy},
        "using": "qualification",
    }
    return issue, options, policy, store


def test_issue_uses_authorized_revision_and_captures_server_snapshot(issuance):
    issue, options, policy, store = issuance
    request = erp_issuance.issue_erp_request(**options)
    store.assert_called_once_with(request, policy, page_count=1, using="qualification")
    options["resolve_authorized_revision"].assert_called_once_with(
        options["actor_id"], options["target"], "qualification"
    )
    assert issue.call_args.kwargs["frozen_policy"] is policy
    assert issue.call_args.kwargs["revision_id"] == options["target"].revision_id
    options["policies"].clear()
    assert store.call_args.args[1] == policy


@pytest.mark.parametrize(
    ("field", "value"),
    [("tenant_id", uuid4()), ("activity", "hahitantsoa"), ("revision_id", uuid4())],
)
def test_issue_refuses_scope_substitution(issuance, field, value):
    issue, options, _, store = issuance
    resolver = options["resolve_authorized_revision"]
    resolver.return_value = replace(
        resolver.return_value, revision=replace(options["target"], **{field: value})
    )
    with pytest.raises(SignatureLifecycleError, match="signature_revision_scope_mismatch"):
        erp_issuance.issue_erp_request(**options)
    issue.assert_not_called()
    store.assert_not_called()


def test_issue_refuses_unauthorized_actor_and_forbidden_mode(issuance):
    issue, options, _, store = issuance
    resolver = options["resolve_authorized_revision"]
    resolver.return_value = replace(resolver.return_value, available_methods=frozenset({"paper"}))
    with pytest.raises(SignatureLifecycleError, match="signature_role_has_no_available_method"):
        erp_issuance.issue_erp_request(**options)
    resolver.side_effect = PermissionError
    with pytest.raises(PermissionError):
        erp_issuance.issue_erp_request(**options)
    issue.assert_not_called()


def test_issue_preserves_different_modes_for_different_roles(issuance):
    issue, options, policy, store = issuance
    mixed = replace(
        policy,
        ordered_roles=(*policy.ordered_roles, SignatureRoleRule("staff", frozenset({"paper"}))),
        fields=(*policy.fields, SignatureField(1, 200, 0, 100, 100, "staff")),
    )
    resolver = options["resolve_authorized_revision"]
    resolver.return_value = replace(
        resolver.return_value, available_methods=frozenset({"native_web", "paper"})
    )
    options["policies"] = {(options["target"].tenant_id, "titan", "contract"): mixed}
    erp_issuance.issue_erp_request(**options)
    assert issue.call_args.kwargs["frozen_policy"] == mixed

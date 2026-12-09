import hashlib
import json
from decimal import Decimal
from uuid import UUID

import pytest

from apps.documents.contract_revision_content import freeze_contract_revision_content

DOSSIER = UUID("00000000-0000-4000-8000-000000000001")
OTHER = UUID("00000000-0000-4000-8000-000000000002")


def freeze(**overrides):
    return freeze_contract_revision_content(
        **{
            "scope": "titan",
            "dossier_id": DOSSIER,
            "revision": 1,
            "predecessor_sha256": None,
            "content": {"total_amount": "100000.00", "lines": [{"quantity": 2}]},
            **overrides,
        }
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_content_is_immutable_and_canonical(scope):
    content = {"total_amount": "100000.00", "lines": [{"quantity": 2, "name": "Éclairage"}]}
    frozen, digest = freeze(scope=scope, content=content)
    reordered = {"lines": [{"name": "Éclairage", "quantity": 2}], "total_amount": "100000.00"}
    assert freeze(scope=scope, content=reordered) == (frozen, digest)
    assert digest == hashlib.sha256(frozen).hexdigest()
    assert json.loads(frozen)["scope"] == scope
    assert json.loads(frozen)["dossier_id"] == str(DOSSIER)
    content["lines"][0]["quantity"] = 3
    assert json.loads(frozen)["content"]["lines"][0]["quantity"] == 2
    assert freeze(scope=scope, content=content)[1] != digest


def test_revision_identity_and_predecessor_are_bound_to_digest():
    _, v1 = freeze()
    _, v2 = freeze(revision=2, predecessor_sha256=v1)
    _, v3 = freeze(revision=3, predecessor_sha256=v2)
    assert len({v1, v2, v3}) == 3
    assert freeze(scope="hahitantsoa")[1] != v1
    assert freeze(dossier_id=OTHER)[1] != v1
    assert freeze(revision=3, predecessor_sha256=v1)[1] != v3


@pytest.mark.parametrize(
    "overrides",
    [
        {"scope": "other"},
        {"dossier_id": str(DOSSIER)},
        {"revision": 0},
        {"revision": True},
        {"predecessor_sha256": "a" * 64},
        {"revision": 2},
        {"revision": 2, "predecessor_sha256": "A" * 64},
        {"revision": 2, "predecessor_sha256": "x" * 64},
        {"content": {}},
        {"content": {"amount": 0.1}},
        {"content": {"amount": Decimal("0.10")}},
        {"content": {"lines": [{1: "bad key"}]}},
    ],
)
def test_invalid_revision_content_is_rejected(overrides):
    with pytest.raises(ValueError):
        freeze(**overrides)

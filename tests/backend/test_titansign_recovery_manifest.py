from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from apps.signatures.operations import recovery_manifest as rm


@pytest.fixture
def backup(tmp_path):
    key = Ed25519PrivateKey.generate()
    blobs = {
        uuid4(): ("database", b"test-dump"),
        uuid4(): ("key_inventory", b"key-reference-only"),
        uuid4(): ("object", b"x" * (2 * rm.CHUNK_BYTES + 17)),
    }
    for identifier, (_, data) in blobs.items():
        (tmp_path / str(identifier)).write_bytes(data)
    artifacts = tuple(
        rm.BackupArtifact(k, kind, len(data), sha256(data).hexdigest())
        for k, (kind, data) in blobs.items()
    )
    manifest = rm.BackupManifest(uuid4(), uuid4(), artifacts)
    canonical = rm.canonical_manifest(manifest)
    opened = []

    def read(identifier):
        opened.append(identifier)
        return (tmp_path / str(identifier)).open("rb")

    args = dict(
        manifest=manifest,
        signature=key.sign(canonical),
        pinned_key=key.public_key(),
        expected_tenant=manifest.tenant_id,
        expected_snapshot=manifest.snapshot_id,
        expected_manifest_sha256=sha256(canonical).hexdigest(),
        available_ids=frozenset(blobs),
        open_artifact=read,
        max_total_bytes=1_000_000,
    )
    return args, blobs, opened, key, tmp_path


def test_verify_real_files(backup):
    args, blobs, opened, _, _ = backup
    assert rm.verify_backup(**args) == rm.RecoveryResult(
        3, sum(len(d) for _, d in blobs.values()), True
    )
    assert set(opened) == set(blobs)


def test_order_independent(backup):
    args, _, _, _, _ = backup
    args["manifest"] = replace(
        args["manifest"], artifacts=tuple(reversed(args["manifest"].artifacts))
    )
    assert rm.verify_backup(**args).inventory_verified


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_tenant", uuid4()),
        ("expected_snapshot", uuid4()),
        ("expected_manifest_sha256", "0" * 64),
        ("signature", b"x" * 64),
        ("signature", b"x" * 63),
        ("pinned_key", Ed25519PrivateKey.generate().public_key()),
        ("max_total_bytes", 1),
        ("max_total_bytes", True),
        ("available_ids", frozenset()),
    ],
)
def test_reject_before_read(backup, field, value):
    args, _, opened, _, _ = backup
    args[field] = value
    with pytest.raises(rm.RecoveryError):
        rm.verify_backup(**args)
    assert opened == []


@pytest.mark.parametrize("change", ["truncate", "append", "same_size", "missing"])
def test_corrupt_object(backup, change):
    args, blobs, _, _, root = backup
    identifier = next(k for k, (kind, _) in blobs.items() if kind == "object")
    path = root / str(identifier)
    original = path.read_bytes()
    if change == "missing":
        path.unlink()
    else:
        path.write_bytes(
            {
                "truncate": original[:-1],
                "append": original + b"x",
                "same_size": b"y" + original[1:],
            }[change]
        )
    with pytest.raises(rm.RecoveryError, match="artifact_invalid"):
        rm.verify_backup(**args)


@pytest.mark.parametrize(
    "field,value",
    [
        ("artifact_id", UUID(int=0)),
        ("kind", "secret"),
        ("kind", []),
        ("size_bytes", 0),
        ("size_bytes", True),
        ("size_bytes", 2**63),
        ("sha256_hex", "x" * 64),
        ("sha256_hex", "a" * 63),
    ],
)
def test_invalid_artifact(backup, field, value):
    args, _, opened, _, _ = backup
    m = args["manifest"]
    args["manifest"] = replace(
        m, artifacts=(replace(m.artifacts[0], **{field: value}), *m.artifacts[1:])
    )
    with pytest.raises(rm.RecoveryError):
        rm.verify_backup(**args)
    assert not opened


@pytest.mark.parametrize(
    "change", ["duplicate", "missing_database", "missing_key", "extra_database"]
)
def test_bad_inventory(backup, change):
    args, _, _, _, _ = backup
    m = args["manifest"]
    items = m.artifacts
    if change == "duplicate":
        items += (items[0],)
    elif change == "missing_database":
        items = tuple(a for a in items if a.kind != "database")
    elif change == "missing_key":
        items = tuple(a for a in items if a.kind != "key_inventory")
    else:
        items += (replace(items[0], artifact_id=uuid4(), kind="database"),)
    with pytest.raises(rm.RecoveryError):
        rm.canonical_manifest(replace(m, artifacts=items))


def test_signed_but_unexpected_manifest(backup):
    args, _, opened, key, _ = backup
    m = args["manifest"]
    args["manifest"] = replace(
        m, artifacts=(replace(m.artifacts[0], sha256_hex="0" * 64), *m.artifacts[1:])
    )
    args["signature"] = key.sign(rm.canonical_manifest(args["manifest"]))
    with pytest.raises(rm.RecoveryError):
        rm.verify_backup(**args)
    assert not opened


def test_extra_object(backup):
    args, _, opened, _, _ = backup
    args["available_ids"] |= {uuid4()}
    with pytest.raises(rm.RecoveryError):
        rm.verify_backup(**args)
    assert not opened


def test_oversized_chunk(backup):
    args, _, _, _, _ = backup

    class BadStream(BytesIO):
        def read(self, size):
            return b"z" * (size + 1)

    args["open_artifact"] = lambda identifier: BadStream()
    with pytest.raises(rm.RecoveryError, match="artifact_invalid"):
        rm.verify_backup(**args)

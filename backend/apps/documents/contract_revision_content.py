"""Canonical content for a new contract revision, not a signature or historical backfill."""

import hashlib
import json
import re
from uuid import UUID


def _validate_json(value):
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is list:
        for item in value:
            _validate_json(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _validate_json(item)
        return
    raise ValueError("Contract content must use JSON values; encode monetary amounts as strings.")


def freeze_contract_revision_content(
    *,
    scope: str,
    dossier_id: UUID,
    revision: int,
    predecessor_sha256: str | None,
    content: dict,
) -> tuple[bytes, str]:
    """Freeze explicit new-revision content; callers own locks, completeness and persistence.

    The returned digest binds the exact bytes, scope, dossier, revision and predecessor.
    Neither a digest nor these bytes prove a signature or make a revision effective.
    Do not use mutable present-day dossier values to reconstruct past contract versions.
    """
    if scope not in ("titan", "hahitantsoa"):
        raise ValueError("Unsupported contract scope.")
    if not isinstance(dossier_id, UUID):
        raise ValueError("A dossier UUID is required.")
    if type(revision) is not int or revision < 1:
        raise ValueError("Revision must be a positive integer.")
    if revision == 1:
        if predecessor_sha256 is not None:
            raise ValueError("The initial revision cannot have a predecessor.")
    elif not isinstance(predecessor_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", predecessor_sha256
    ):
        raise ValueError("A subsequent revision requires the predecessor's SHA-256 digest.")
    if type(content) is not dict or not content:
        raise ValueError("Explicit contract content is required.")
    _validate_json(content)
    payload = {
        "schema_version": 1,
        "scope": scope,
        "dossier_id": str(dossier_id),
        "revision": revision,
        "predecessor_sha256": predecessor_sha256,
        "content": content,
    }
    frozen = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return frozen, hashlib.sha256(frozen).hexdigest()


def verify_contract_revision_chain(*, scope, dossier_id, revisions):
    """Read an ordered V1..Vn chain; verify structure only, never signature or effectiveness.

    Entries are (canonical bytes, stored SHA-256). The caller supplies all entries from
    trusted persistence, not a client-chosen subset. Empty history is not evidence.
    """
    if scope not in ("titan", "hahitantsoa") or not isinstance(dossier_id, UUID):
        raise ValueError("Invalid chain identity.")
    predecessor = None
    verified = []
    for number, (frozen, digest) in enumerate(revisions, start=1):
        if type(frozen) is not bytes or not isinstance(digest, str):
            raise ValueError("Invalid stored contract content.")
        if hashlib.sha256(frozen).hexdigest() != digest:
            raise ValueError("Contract digest mismatch.")
        try:
            payload = json.loads(frozen.decode("utf-8"))
            canonical, expected_digest = freeze_contract_revision_content(
                scope=scope,
                dossier_id=dossier_id,
                revision=number,
                predecessor_sha256=predecessor,
                content=payload["content"],
            )
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
            raise ValueError("Invalid contract revision payload.") from error
        if canonical != frozen or expected_digest != digest:
            raise ValueError("Contract chain identity or predecessor mismatch.")
        verified.append(payload)
        predecessor = digest
    return tuple(verified)

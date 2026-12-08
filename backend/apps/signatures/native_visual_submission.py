"""TS-011/012 visual-only candidate ingress, not biometric or identity evidence.

Compatible with the normalized geometry and limits of PR #979. No pressure,
timestamps, tilt, device IDs, image uploads or client assertions are admitted.
The trusted server must establish scope, consent, provider policy and access
before accepting these bytes. The result is not a completed signature.
"""

import hashlib
import json
import math
from dataclasses import dataclass, field

from apps.signatures.challenge import ChallengeScope
from apps.signatures.lifecycle import SignatureLifecycleError

MAX_STROKES = 128
MAX_POINTS = 8192
MAX_BODY_BYTES = 512 * 1024
VERSION = "titansign-visual-v1"
_ERROR = "signature_capture_invalid"


@dataclass(frozen=True, slots=True)
class VisualSubmission:
    canonical_bytes: bytes = field(repr=False)
    submission_sha256: str
    stroke_count: int
    point_count: int


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("nonfinite number")


def _coordinate(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
        raise SignatureLifecycleError(_ERROR)
    return float(value) if value else 0.0


def parse_visual_submission(body: bytes, *, scope: ChallengeScope) -> VisualSubmission:
    """Validate and canonicalize exact server-scoped, visual-only capture.

    Enforce the HTTP body limit before buffering in the future endpoint too.
    Coordinates are normalized Python binary64 values; the server alone hashes
    the canonical representation. Consecutive identical points are collapsed.
    """
    if (
        type(body) is not bytes
        or not 0 < len(body) <= MAX_BODY_BYTES
        or not isinstance(scope, ChallengeScope)
    ):
        raise SignatureLifecycleError(_ERROR)
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
    except (ValueError, UnicodeError, RecursionError):
        raise SignatureLifecycleError(_ERROR) from None
    if (
        type(payload) is not dict
        or set(payload) != {"version", "session_id", "document_sha256", "strokes"}
        or payload["version"] != VERSION
        or payload["session_id"] != str(scope.session_id)
        or payload["document_sha256"] != scope.document_sha256
    ):
        raise SignatureLifecycleError(_ERROR)
    strokes = payload["strokes"]
    if type(strokes) is not list or not 0 < len(strokes) <= MAX_STROKES:
        raise SignatureLifecycleError(_ERROR)
    canonical = []
    raw_points = 0
    points = 0
    has_line = False
    for stroke in strokes:
        if type(stroke) is not list or not stroke:
            raise SignatureLifecycleError(_ERROR)
        raw_points += len(stroke)
        if raw_points > MAX_POINTS:
            raise SignatureLifecycleError(_ERROR)
        normalized = []
        for point in stroke:
            if type(point) is not dict or set(point) != {"x", "y"}:
                raise SignatureLifecycleError(_ERROR)
            current = {"x": _coordinate(point["x"]), "y": _coordinate(point["y"])}
            if not normalized or current != normalized[-1]:
                normalized.append(current)
        points += len(normalized)
        has_line = has_line or len(normalized) >= 2
        canonical.append(normalized)
    if not has_line:
        raise SignatureLifecycleError(_ERROR)
    canonical_bytes = json.dumps(
        {
            "version": VERSION,
            "session_id": str(scope.session_id),
            "document_sha256": scope.document_sha256,
            "strokes": canonical,
        },
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    return VisualSubmission(
        canonical_bytes, hashlib.sha256(canonical_bytes).hexdigest(), len(canonical), points
    )

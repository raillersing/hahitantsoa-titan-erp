"""Deterministic visual signature PDF stamper for TitanSign internal signing (LOT D).

Renders decrypted canonical visual strokes (`titansign-visual-v1`) onto a copy of
the frozen original PDF within each participant's frozen `SignatureField` box.

Strict guarantees:
- Preserves the original PDF bytes untouched in private storage and preserves every
  clause, line item, quantity, amount, date, and text stream of the original pages.
- Draws strictly visual internal ink paths (`m`/`l`/`S`) + neutral internal label;
  NEVER claims PAdES/QES cryptographic sealing or biometric authentication.
- Fails closed on invalid PDF, out-of-range page number, missing field, or
  malformed stroke coordinates.
"""

from __future__ import annotations

import io
import json
import math
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from apps.signatures.fields import PAGE_SCALE, SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot


@dataclass(frozen=True, slots=True)
class RoleVisualCapture:
    """Verified, decrypted visual signature capture bound to one frozen role."""

    role: str
    signer_label: str
    signed_at_iso: str
    visual_payload_bytes: bytes
    caption_detail: str = ""


def _pdf_escape_winansi(text: str, *, max_len: int = 128) -> str:
    """Encode a caption string for PDF Type1 WinAnsiEncoding, preserving French accents."""
    normalized = unicodedata.normalize("NFC", text)
    # Strip control characters and collapse whitespace
    cleaned = "".join(ch if (ord(ch) >= 32 and ch != "\x7f") else " " for ch in normalized)
    cleaned = " ".join(cleaned.split())[:max_len]
    out: list[str] = []
    for ch in cleaned:
        try:
            encoded = ch.encode("cp1252")
        except UnicodeEncodeError:
            fallback = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore")
            encoded = fallback if fallback else b" "
        for b in encoded:
            if b == 0x5C:  # backslash
                out.append("\\\\")
            elif b == 0x28:  # (
                out.append("\\(")
            elif b == 0x29:  # )
                out.append("\\)")
            elif 0x20 <= b <= 0x7E:
                out.append(chr(b))
            else:
                out.append(f"\\{b:03o}")
    return "".join(out)


def _parse_strokes(visual_payload_bytes: bytes) -> list[list[tuple[float, float]]]:
    try:
        payload = json.loads(visual_payload_bytes.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        raise SignatureLifecycleError("signature_capture_invalid") from None
    if type(payload) is not dict or payload.get("version") != "titansign-visual-v1":
        raise SignatureLifecycleError("signature_capture_invalid")
    raw_strokes = payload.get("strokes")
    if type(raw_strokes) is not list or not raw_strokes:
        raise SignatureLifecycleError("signature_capture_invalid")
    parsed: list[list[tuple[float, float]]] = []
    has_segment = False
    for stroke in raw_strokes:
        if type(stroke) is not list or not stroke:
            raise SignatureLifecycleError("signature_capture_invalid")
        pts: list[tuple[float, float]] = []
        for pt in stroke:
            if type(pt) is not dict or set(pt) != {"x", "y"}:
                raise SignatureLifecycleError("signature_capture_invalid")
            x, y = pt["x"], pt["y"]
            if (
                type(x) not in (int, float)
                or type(y) not in (int, float)
                or not math.isfinite(x)
                or not math.isfinite(y)
                or not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0)
            ):
                raise SignatureLifecycleError("signature_capture_invalid")
            pts.append((float(x), float(y)))
        if len(pts) >= 2:
            has_segment = True
        parsed.append(pts)
    if not has_segment:
        raise SignatureLifecycleError("signature_capture_invalid")
    return parsed


def _field_rect_points(
    field: SignatureField, page_width: float, page_height: float
) -> tuple[float, float, float, float]:
    """Convert top-left PAGE_SCALE normalized box into PDF bottom-left user-space points."""
    x0 = (field.x / PAGE_SCALE) * page_width
    w = (field.width / PAGE_SCALE) * page_width
    h = (field.height / PAGE_SCALE) * page_height
    top_y = (field.y / PAGE_SCALE) * page_height
    y0 = page_height - top_y - h
    return x0, y0, w, h


def _build_field_overlay_commands(
    *,
    field: SignatureField,
    capture: RoleVisualCapture,
    strokes: list[list[tuple[float, float]]],
    page_width: float,
    page_height: float,
) -> bytes:
    x0, y0, w, h = _field_rect_points(field, page_width, page_height)
    pad_x = max(4.0, w * 0.04)
    has_detail = bool(capture.caption_detail.strip())
    caption_h = min(20.0, max(12.0, h * 0.28)) if has_detail else min(14.0, max(9.0, h * 0.22))
    pad_top = max(4.0, h * 0.06)
    ink_x = x0 + pad_x
    ink_w = max(4.0, w - 2 * pad_x)
    ink_y = y0 + caption_h + 2.0
    ink_h = max(4.0, h - caption_h - pad_top - 2.0)

    ops: list[str] = [
        "q",
        # Subtle bounding frame (non-intrusive visual signature box)
        "0.78 0.82 0.88 RG",
        "0.6 w",
        f"{x0:.2f} {y0:.2f} {w:.2f} {h:.2f} re S",
        # Internal visual ink strokes
        "0.07 0.14 0.34 RG",
        "1.4 w",
        "1 J",
        "1 j",
    ]
    for stroke in strokes:
        first_x = ink_x + stroke[0][0] * ink_w
        first_y = ink_y + (1.0 - stroke[0][1]) * ink_h
        ops.append(f"{first_x:.2f} {first_y:.2f} m")
        for nx, ny in stroke[1:]:
            px = ink_x + nx * ink_w
            py = ink_y + (1.0 - ny) * ink_h
            ops.append(f"{px:.2f} {py:.2f} l")
        ops.append("S")

    # Neutral internal visual caption (explicitly NOT qualified/PAdES/biometric)
    ts = capture.signed_at_iso[:19]
    line1 = _pdf_escape_winansi(
        f"Signature visuelle interne ({capture.role}) - {capture.signer_label}",
        max_len=144,
    )
    text_x = x0 + pad_x
    if has_detail:
        line2 = _pdf_escape_winansi(f"{capture.caption_detail} - {ts}Z", max_len=192)
        font_size = min(5.8, max(4.6, caption_h * 0.30))
        line_gap = font_size + 1.6
        ops.extend(
            [
                "0.22 0.27 0.35 rg",
                "BT",
                f"/TSHelv {font_size:.2f} Tf",
                f"{text_x:.2f} {y0 + 2.5 + line_gap:.2f} Td",
                f"({line1}) Tj",
                f"0 {-line_gap:.2f} Td",
                f"({line2}) Tj",
                "ET",
                "Q",
            ]
        )
    else:
        line1_full = _pdf_escape_winansi(
            f"Signature visuelle interne ({capture.role}) - {capture.signer_label} - {ts}Z",
            max_len=128,
        )
        font_size = min(6.2, max(4.8, caption_h * 0.48))
        ops.extend(
            [
                "0.22 0.27 0.35 rg",
                "BT",
                f"/TSHelv {font_size:.2f} Tf",
                f"{text_x:.2f} {y0 + 3.0:.2f} Td",
                f"({line1_full}) Tj",
                "ET",
                "Q",
            ]
        )
    return ("\n".join(ops) + "\n").encode("ascii")


def _ensure_helvetica_font(writer: PdfWriter, page) -> None:
    resources = page.get("/Resources")
    if resources is None:
        resources = DictionaryObject()
        page[NameObject("/Resources")] = resources
    else:
        resources = resources.get_object()
    fonts = resources.get("/Font")
    if fonts is None:
        fonts = DictionaryObject()
        resources[NameObject("/Font")] = fonts
    else:
        fonts = fonts.get_object()
    if NameObject("/TSHelv") not in fonts:
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            }
        )
        fonts[NameObject("/TSHelv")] = writer._add_object(font_dict)


def _append_page_stream(writer: PdfWriter, page, overlay_bytes: bytes) -> None:
    stream = DecodedStreamObject()
    stream.set_data(overlay_bytes)
    stream_ref = writer._add_object(stream)
    existing = page.get("/Contents")
    if existing is None:
        page[NameObject("/Contents")] = stream_ref
    elif isinstance(existing.get_object(), ArrayObject):
        arr = ArrayObject(list(existing.get_object()))
        arr.append(stream_ref)
        page[NameObject("/Contents")] = arr
    else:
        page[NameObject("/Contents")] = ArrayObject([existing, stream_ref])


def render_visual_signed_pdf(
    *,
    original_pdf_bytes: bytes,
    frozen_policy: SignaturePolicySnapshot,
    role_captures: Sequence[RoleVisualCapture],
) -> bytes:
    """Stamp verified internal visual ink captures onto a copy of the original PDF."""
    if type(original_pdf_bytes) is not bytes or not original_pdf_bytes:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    if not role_captures:
        raise SignatureLifecycleError("signature_finalization_incomplete")

    try:
        reader = PdfReader(io.BytesIO(original_pdf_bytes), strict=False)
        page_count = len(reader.pages)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
    if page_count < 1:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    fields_by_role: dict[str, list[SignatureField]] = {}
    for field in frozen_policy.fields:
        fields_by_role.setdefault(field.role, []).append(field)

    required_roles = {rule.role for rule in frozen_policy.ordered_roles}
    provided_roles = {cap.role for cap in role_captures}
    if provided_roles != required_roles or len(role_captures) != len(required_roles):
        raise SignatureLifecycleError("signature_finalization_incomplete")

    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)

    overlays_by_page: dict[int, list[bytes]] = {}
    for capture in role_captures:
        role_fields = fields_by_role.get(capture.role)
        if not role_fields:
            raise SignatureLifecycleError("signature_policy_unavailable")
        strokes = _parse_strokes(capture.visual_payload_bytes)
        for field in role_fields:
            if not (1 <= field.page_number <= page_count):
                raise SignatureLifecycleError("signature_operational_target_invalid")
            page_idx = field.page_number - 1
            page = writer.pages[page_idx]
            pw = float(page.mediabox.width)
            ph = float(page.mediabox.height)
            if pw <= 0 or ph <= 0:
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            overlays_by_page.setdefault(page_idx, []).append(
                _build_field_overlay_commands(
                    field=field,
                    capture=capture,
                    strokes=strokes,
                    page_width=pw,
                    page_height=ph,
                )
            )

    for page_idx, chunks in sorted(overlays_by_page.items()):
        page = writer.pages[page_idx]
        _ensure_helvetica_font(writer, page)
        _append_page_stream(writer, page, b"\n".join(chunks))

    buf = io.BytesIO()
    writer.write(buf)
    final_bytes = buf.getvalue()

    if not final_bytes or compare_digest(
        sha256(final_bytes).hexdigest(), sha256(original_pdf_bytes).hexdigest()
    ):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    # Verify structural readback and exact page count preservation
    try:
        verify_reader = PdfReader(io.BytesIO(final_bytes), strict=False)
        if len(verify_reader.pages) != page_count:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
    except SignatureLifecycleError:
        raise
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None

    return final_bytes

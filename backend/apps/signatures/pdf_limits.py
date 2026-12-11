"""Server-owned PDF budgets shared by TitanSign readback and trust verification.

The environment setting is deployment configuration, not an HTTP input. A
future tenant configuration service may supply a smaller positive byte limit
for an authenticated tenant; it cannot exceed the deployment budget. Resolve
once per operation. This budget is not a claim about PDF validity or a size
limit for biometric evidence, capture payloads or provider notifications.
"""

import os
import re
from sys import maxsize

DEFAULT_MAX_PDF_BYTES = 100 * 1024 * 1024
PDF_LIMIT_ENV = "TITANSIGN_MAX_PDF_BYTES"
PDF_READ_CHUNK_BYTES = 64 * 1024
_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)")
_TRAILING = b"\x00\t\n\f\r "


class PDFLimitError(ValueError):
    """Invalid trusted PDF size configuration."""


def _positive_limit(value: object) -> int:
    # Leave space for the one-byte overflow probe. This is a representation
    # bound, not a recommended deployment capacity.
    if type(value) is not int or not 0 < value < maxsize:
        raise PDFLimitError("signature_pdf_limit_invalid")
    return value


def resolve_pdf_limit(*, tenant_max_pdf_bytes: int | None = None) -> int:
    """Read the deployment budget and optionally restrict it for one tenant.

    Invalid explicit settings fail closed rather than reverting to defaults.
    Callers must obtain tenant limits from authenticated server configuration.
    A larger tenant limit never bypasses the deployment resource budget.
    """
    configured = os.environ.get(PDF_LIMIT_ENV)
    if configured is None:
        deployment_limit = DEFAULT_MAX_PDF_BYTES
    else:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", configured):
            raise PDFLimitError("signature_pdf_limit_invalid")
        deployment_limit = _positive_limit(int(configured))
    if tenant_max_pdf_bytes is None:
        return deployment_limit
    return min(deployment_limit, _positive_limit(tenant_max_pdf_bytes))


def has_basic_pdf_envelope(content: bytes) -> bool:
    """Check header/EOF only, avoiding a full-sized rstrip copy of a large PDF.

    This is not PDF parsing or signature validation. Scan trailing whitespace
    in bounded chunks and preserve the original bytes exactly.
    """
    if type(content) is not bytes or not _HEADER.match(content):
        return False
    end = len(content)
    while end:
        start = max(0, end - PDF_READ_CHUNK_BYTES)
        block = content[start:end].rstrip(_TRAILING)
        if block:
            end = start + len(block)
            return content.endswith(b"%%EOF", 0, end)
        end = start
    return False

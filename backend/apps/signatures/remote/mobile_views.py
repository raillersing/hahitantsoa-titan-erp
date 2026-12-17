"""Private UAT mobile page. No ERP template, cookies, user data, or third-party assets."""

from pathlib import Path

from django.conf import settings
from django.http import HttpResponse
from django.views.decorators.http import require_GET

from apps.signatures.remote.reception_gate import reception_ready, validated_https_origin

_ROOT = Path(__file__).with_name("mobile")
_ASSETS = {"mobile.mjs": "text/javascript; charset=utf-8", "mobile.css": "text/css; charset=utf-8"}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
    "object-src 'none'"
)


def _response(request, filename, content_type):
    allowed = False
    try:
        origin = validated_https_origin(getattr(settings, "TITANSIGN_REMOTE_PUBLIC_ORIGIN", ""))
        # The isolated ingress supplies a canonical trusted HTTPS origin; never use
        # X-Forwarded-Host or arbitrary HTTP request headers as authorization.
        allowed = (
            reception_ready()
            and request.is_secure()
            and validated_https_origin("https://" + request.get_host()) == origin
        )
    except ValueError:
        pass
    if not allowed:
        response = HttpResponse(
            "Espace indisponible.", status=404, content_type="text/plain; charset=utf-8"
        )
    else:
        response = HttpResponse((_ROOT / filename).read_bytes(), content_type=content_type)
    response["Cache-Control"] = "no-store, private"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    response["Content-Security-Policy"] = _CSP
    response["X-Frame-Options"] = "DENY"
    response["X-Content-Type-Options"] = "nosniff"
    response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


@require_GET
def mobile_page(request, tenant_id, invitation_id):
    return _response(request, "index.html", "text/html; charset=utf-8")


@require_GET
def mobile_asset(request, filename):
    content_type = _ASSETS.get(filename)
    if content_type is None:
        return HttpResponse(status=404)
    return _response(request, filename, content_type)

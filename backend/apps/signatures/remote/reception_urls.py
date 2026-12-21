"""Explicit runtime router for isolated simulated reception, not live signing.

The G mobile client must be reconciled against PUBLIC_ROUTES before qualification.
No public route is mounted without the isolated reception gate and mandatory post-OTP
service contract. Public views must also check the gate on every request.
"""

from django.db import transaction
from django.urls import path

from apps.signatures.remote.reception_gate import reception_ready

PUBLIC_ROUTES = (
    ("inspect/", "PublicRemoteInspectView", "inspect"),
    ("otp/request/", "PublicRemoteRequestOTPView", "otp-request"),
    ("otp/verify/", "PublicRemoteVerifyOTPView", "otp-verify"),
    ("original-pdf/", "PublicRemoteOriginalPDFView", "original-pdf"),
    ("submit/", "PublicRemoteSignSubmitView", "submit"),
    ("final-pdf/", "PublicRemoteFinalPDFView", "final-pdf"),
)


def build_remote_reception_urlpatterns() -> list:
    if not reception_ready():
        return []
    from apps.signatures.remote import http_views

    result = [
        path(
            "requests/<uuid:request_id>/remote-invitations/",
            http_views.StaffRemoteInvitationsView.as_view(),
            name="titansign-remote-staff-list",
        ),
        path(
            "requests/<uuid:request_id>/remote-invitations/<uuid:invitation_id>/revoke/",
            http_views.StaffRevokeRemoteInvitationView.as_view(),
            name="titansign-remote-staff-revoke",
        ),
    ]
    for suffix, view_name, route_name in PUBLIC_ROUTES:
        view = getattr(http_views, view_name).as_view()
        # The rate limiter commits in autocommit BEFORE invitation lookup.
        view = transaction.non_atomic_requests(using="default")(view)
        result.append(
            path(
                "remote/<uuid:tenant_id>/<uuid:invitation_id>/" + suffix,
                view,
                name="titansign-remote-" + route_name,
            )
        )
    return result

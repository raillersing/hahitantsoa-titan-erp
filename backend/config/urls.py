from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from apps.signatures.remote.mobile_views import mobile_asset, mobile_page
from apps.signatures.urls import build_erp_runtime_urlpatterns
from config.health import healthz, readyz
from config.metrics import metrics

urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz/", healthz, name="healthz"),
    path("", include("apps.inventory.urls")),
    path("", include("apps.reservations.urls")),
    path("api/v1/documents/", include("apps.documents.urls")),
    path("api/v1/", include("apps.customers.urls")),
    path("api/v1/hahitantsoa/", include("apps.hahitantsoa.urls")),
    path("api/v1/payments/", include("apps.payments.urls")),
    path("api/v1/billing/", include("apps.billing.urls")),
    path("api/v1/cashbox/", include("apps.cashbox.urls")),
    path("api/v1/finance/", include("apps.finance.urls")),
    path("api/v1/auth/", include("apps.identity.auth_urls")),
    path("api/v1/identity/", include("apps.identity.urls")),
    path("api/v1/audit/", include("apps.audit.urls")),
    path("api/v1/logistics/", include("apps.logistics.urls")),
    path("api/v1/visits/", include("apps.visits.urls")),
    path("api/v1/notifications/", include("apps.notifications.urls")),
    path("api/v1/import/", include("apps.excel_import.urls")),
    path("api/v1/blacklist/", include("apps.blacklist.urls")),
    path("api/v1/material-packages/", include("apps.material_package.urls")),
    path("api/v1/procurement/", include("apps.procurement.urls")),
    path("api/v1/hr/", include("apps.hr_payroll.urls")),
    path("api/v1/reports/", include("apps.common.urls")),
    path("api/v1/numbering/", include("apps.common.numbering_urls")),
    path("api/v1/signatures/", include(build_erp_runtime_urlpatterns())),
    path("sign/remote/assets/<str:filename>", mobile_asset, name="titansign-remote-asset"),
    path(
        "sign/remote/<uuid:tenant_id>/<uuid:invitation_id>",
        mobile_page,
        name="titansign-remote-mobile",
    ),
    path("readyz/", readyz, name="readyz"),
    path("metrics/", metrics, name="metrics"),
    path("api-auth/", include("rest_framework.urls", namespace="rest_framework")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs/swagger/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
    path("api/docs/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

from rest_framework.permissions import BasePermission

from apps.identity.authorization import (
    FINANCIAL_OPERATION_PERMISSION_DENIED_MESSAGE,
    capabilities_for_persisted_actor,
)


class IsAuthenticatedPaymentBoundary(BasePermission):
    """Least-privilege boundary for payment ledger read endpoints.

    Allows commercial/financial actors (`canSensitiveWrite`, `canManageFinance`) and
    cashbox actors (`canOperateCashbox`, `canSuperviseCashbox`), while denying
    logistics-only (`storekeeper`), HR-only, and unroled authenticated accounts.
    """

    message = FINANCIAL_OPERATION_PERMISSION_DENIED_MESSAGE

    def has_permission(self, request, view) -> bool:
        capabilities = capabilities_for_persisted_actor(actor=request.user)
        return bool(
            capabilities.get("canSensitiveWrite")
            or capabilities.get("canManageFinance")
            or capabilities.get("canOperateCashbox")
            or capabilities.get("canSuperviseCashbox")
        )

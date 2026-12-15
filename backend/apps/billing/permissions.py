from rest_framework.permissions import BasePermission

from apps.identity.authorization import (
    FINANCIAL_OPERATION_PERMISSION_DENIED_MESSAGE,
    is_financial_operation_actor,
)


class IsAuthenticatedBillingBoundary(BasePermission):
    """Least-privilege boundary for billing invoice endpoints.

    Restricts detailed invoice, balance, installment, and nested settlement reads to
    actors holding financial or sensitive commercial capabilities (`canManageFinance`
    or `canSensitiveWrite`), excluding logistics-only roles such as `storekeeper`.
    """

    message = FINANCIAL_OPERATION_PERMISSION_DENIED_MESSAGE

    def has_permission(self, request, view) -> bool:
        return is_financial_operation_actor(actor=request.user)

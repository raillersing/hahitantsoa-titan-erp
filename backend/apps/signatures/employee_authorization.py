"""Single-company employee operator authorization candidate.

The explicit tenant setting is deployment-owned, never a client selector.
A sensitive-write capability is necessary but not sufficient: only the
assigned employee may act for the operator role. No customer impersonation.
Future tenant memberships and revision-specific authorization remain required.
"""

from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model

from apps.identity.authorization import capabilities_for_persisted_actor
from apps.signatures.lifecycle import SignatureLifecycleError

_ERROR = "signature_employee_access_denied"


def require_employee_operator(
    *,
    actor: object,
    tenant_id: UUID,
    role: str,
    signer_ref: str,
) -> str:
    """Re-read persisted ERP capability and bind the exact employee assignment."""
    configured = getattr(settings, "TITANSIGN_SINGLE_TENANT_ID", None)
    try:
        configured_id = UUID(configured) if isinstance(configured, str) else configured
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None
    if (
        not isinstance(configured_id, UUID)
        or not configured_id.int
        or not isinstance(tenant_id, UUID)
        or tenant_id != configured_id
        or role != "operator"
        or not isinstance(actor, get_user_model())
        or actor._state.adding
        or actor._state.db != "default"
        or type(actor.pk) is not int
        or actor.pk <= 0
        or actor.is_authenticated is not True
        or actor.is_active is not True
    ):
        raise SignatureLifecycleError(_ERROR)
    employee_ref = f"employee-{actor.pk}"
    if (
        signer_ref != employee_ref
        or capabilities_for_persisted_actor(actor=actor).get("canSensitiveWrite") is not True
    ):
        raise SignatureLifecycleError(_ERROR)
    return employee_ref

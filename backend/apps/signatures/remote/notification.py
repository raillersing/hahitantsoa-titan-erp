"""Prepare a transient invitation email, never send or persist its secret URL.

Only server-owned configuration and a freshly resolved, authorized recipient
may reach this boundary. The caller must check the current invitation under
Core locks. The HTTP client must remove the fragment before further navigation
and POST the token privately after identity verification; GET never redeems.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from apps.signatures.remote.invitation import (
    Invitation,
    InvitationError,
    InvitationScope,
    IssuedInvitation,
    require_invitation_token,
)

_ERROR = "remote_notification_unavailable"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL = re.compile(r"[A-Za-z0-9_+%'-]+(?:\.[A-Za-z0-9_+%'-]+)*")


def _dns(host):
    return (
        isinstance(host, str)
        and len(host) <= 253
        and "." in host
        and all(_LABEL.fullmatch(label) for label in host.split("."))
        and any(c.isalpha() for c in host.split(".")[-1])
    )


def _origin(value):
    if type(value) is not str or not value.isascii() or len(value) > 260:
        raise InvitationError(_ERROR)
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if parsed.scheme != "https" or not _dns(host) or value != f"https://{host}":
            raise ValueError
    except ValueError:
        raise InvitationError(_ERROR) from None
    return value


def _mailbox(value):
    if type(value) is not str or not value.isascii() or len(value) > 254:
        raise InvitationError(_ERROR)
    local, sep, domain = value.rpartition("@")
    if not sep or len(local) > 64 or not _LOCAL.fullmatch(local) or not _dns(domain.lower()):
        raise InvitationError(_ERROR)
    return value


@dataclass(frozen=True, slots=True)
class NotificationRecipient:
    """Trusted server resolution; never accept a client-supplied email address."""

    scope: InvitationScope
    mailbox: str = field(repr=False)
    delivery_authorized: bool
    mailbox_verified: bool


@dataclass(frozen=True, slots=True)
class InvitationMessage:
    recipient: str = field(repr=False)
    subject: str
    body: str = field(repr=False)


def prepare_invitation_message(*, issued, current, recipient, public_origin, now):
    """Compose a plain-text message; no sending, HTTP calls or state changes."""
    if (
        type(issued) is not IssuedInvitation
        or type(current) is not Invitation
        or current != issued.invitation
        or type(recipient) is not NotificationRecipient
        or type(recipient.scope) is not InvitationScope
        or recipient.scope != current.scope
        or recipient.delivery_authorized is not True
        or recipient.mailbox_verified is not True
    ):
        raise InvitationError(_ERROR)
    require_invitation_token(current, token=issued.token, now=now)
    origin = _origin(public_origin)
    mailbox = _mailbox(recipient.mailbox)
    scope = current.scope
    # Fragments are not sent in HTTP GET requests. The proposed FE route is
    # not yet implemented. Never put tokens in query strings or server paths.
    link = f"{origin}/sign/remote/{scope.tenant_id}/{scope.invitation_id}#token={issued.token}"
    return InvitationMessage(
        mailbox,
        "TitanSign — Invitation à signer",
        "Une demande de signature vous est destinée.\n\n"
        f"Ouvrir votre invitation : {link}\n\n"
        f"Expiration (UTC) : {current.expires_at.isoformat()}\n"
        "Ne transférez pas ce lien. Votre identité sera vérifiée avant la signature.\n"
        "Si vous n'attendiez pas cette demande, ignorez ce message.\n",
    )

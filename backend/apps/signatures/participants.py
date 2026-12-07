"""Draft ordered participant completion planning for TS-007.

The caller supplies a validated frozen policy and trusted participant rows from
one locked request. This does not authorize, verify evidence or persist a signature.
"""

from dataclasses import dataclass


class ParticipantOrderError(ValueError):
    """The participant list or signing order is not admissible."""


@dataclass(frozen=True, slots=True)
class ParticipantStatus:
    participant_id: str
    role: str
    signed: bool


def _valid_identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def require_participant_turn(
    *,
    ordered_roles: tuple[str, ...],
    participants: tuple[ParticipantStatus, ...],
    participant_id: str,
) -> bool:
    """Return whether this capture would satisfy the last required role.

    A true result is only a plan: evidence and all policy requirements still need
    validation and atomic persistence before entering finalization.
    """
    if (
        type(ordered_roles) is not tuple
        or not ordered_roles
        or any(not _valid_identifier(role) for role in ordered_roles)
        or len(set(ordered_roles)) != len(ordered_roles)
        or type(participants) is not tuple
        or len(participants) != len(ordered_roles)
        or not _valid_identifier(participant_id)
    ):
        raise ParticipantOrderError("signature_policy_not_satisfied")

    seen: set[str] = set()
    next_index: int | None = None
    for index, (role, participant) in enumerate(zip(ordered_roles, participants, strict=True)):
        if (
            not isinstance(participant, ParticipantStatus)
            or participant.role != role
            or not _valid_identifier(participant.participant_id)
            or participant.participant_id in seen
            or type(participant.signed) is not bool
        ):
            raise ParticipantOrderError("signature_policy_not_satisfied")
        seen.add(participant.participant_id)
        if participant.signed:
            if next_index is not None:
                raise ParticipantOrderError("signature_policy_not_satisfied")
        elif next_index is None:
            next_index = index

    if participant_id not in seen:
        raise ParticipantOrderError("signature_policy_not_satisfied")
    if any(p.participant_id == participant_id and p.signed for p in participants):
        raise ParticipantOrderError("signature_participant_already_signed")
    if next_index is None or participants[next_index].participant_id != participant_id:
        raise ParticipantOrderError("signature_participant_out_of_order")
    return next_index == len(participants) - 1

from dataclasses import replace

import pytest

from apps.signatures.participants import (
    ParticipantOrderError,
    ParticipantStatus,
    require_participant_turn,
)

ROLES = ("client", "representative", "operator")
PARTICIPANTS = tuple(ParticipantStatus(str(i), role, False) for i, role in enumerate(ROLES))


def check(participants=PARTICIPANTS, participant_id="0", ordered_roles=ROLES):
    return require_participant_turn(
        ordered_roles=ordered_roles,
        participants=participants,
        participant_id=participant_id,
    )


@pytest.mark.parametrize("index", range(3))
def test_ordered_completion(index):
    rows = tuple(replace(p, signed=i < index) for i, p in enumerate(PARTICIPANTS))
    assert check(rows, str(index)) is (index == 2)


def test_single_required_participant():
    assert check((PARTICIPANTS[0],), "0", ("client",)) is True


@pytest.mark.parametrize("participant_id", ["1", "2"])
def test_cannot_skip_required_participant(participant_id):
    with pytest.raises(ParticipantOrderError, match="signature_participant_out_of_order"):
        check(participant_id=participant_id)


def test_cannot_sign_twice():
    rows = (replace(PARTICIPANTS[0], signed=True), *PARTICIPANTS[1:])
    with pytest.raises(ParticipantOrderError, match="signature_participant_already_signed"):
        check(rows)


def test_all_signed_cannot_sign_again():
    rows = tuple(replace(p, signed=True) for p in PARTICIPANTS)
    with pytest.raises(ParticipantOrderError, match="signature_participant_already_signed"):
        check(rows)


@pytest.mark.parametrize("participant_id", ["missing", "", None])
def test_unknown_participant(participant_id):
    with pytest.raises(ParticipantOrderError, match="signature_policy_not_satisfied"):
        check(participant_id=participant_id)


@pytest.mark.parametrize(
    "rows",
    [
        PARTICIPANTS[:-1],
        (*PARTICIPANTS, ParticipantStatus("3", "extra", False)),
        (PARTICIPANTS[1], PARTICIPANTS[0], PARTICIPANTS[2]),
        (PARTICIPANTS[0], replace(PARTICIPANTS[1], participant_id="0"), PARTICIPANTS[2]),
        (PARTICIPANTS[0], replace(PARTICIPANTS[1], signed=True), PARTICIPANTS[2]),
        (PARTICIPANTS[0], replace(PARTICIPANTS[1], signed=0), PARTICIPANTS[2]),
        (replace(PARTICIPANTS[0], participant_id=" "), *PARTICIPANTS[1:]),
        (None, *PARTICIPANTS[1:]),
        list(PARTICIPANTS),
    ],
)
def test_invalid_participant_rows(rows):
    with pytest.raises(ParticipantOrderError, match="signature_policy_not_satisfied"):
        check(rows)


@pytest.mark.parametrize("roles", [(), ("client", "client", "operator"), (None,), list(ROLES)])
def test_invalid_frozen_roles(roles):
    with pytest.raises(ParticipantOrderError, match="signature_policy_not_satisfied"):
        check(ordered_roles=roles)

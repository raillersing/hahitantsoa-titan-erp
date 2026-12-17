"""Pure arithmetic tests; no database required by these cases."""

from datetime import UTC, datetime, timedelta

import pytest

from apps.inventory.period_capacity import peak_commitment, residual_capacity

START = datetime(2026, 12, 18, 8, tzinfo=UTC)


def span(owner, start, end, quantity):
    return owner, START + timedelta(hours=start), START + timedelta(hours=end), quantity


def peak(*intervals):
    return peak_commitment(intervals, start_at=START, end_at=START + timedelta(hours=10))


@pytest.mark.parametrize(
    ("intervals", "expected"),
    [
        ([], 0),
        ([span("titan", 0, 10, 200)], 200),
        ([span("titan", 0, 10, 200), span("event", 0, 10, 150)], 350),
        ([span("a", 0, 4, 200), span("b", 4, 8, 300)], 300),
        ([span("a", -2, 5, 200), span("b", 3, 12, 150)], 350),
        ([span("a", -5, 0, 500), span("b", 10, 12, 500)], 0),
        ([span("a", 0, 5, 200), span("a", 1, 7, 200)], 200),
        ([span("a", 0, 3, 200), span("a", 5, 9, 200), span("b", 3, 5, 300)], 300),
    ],
)
def test_peak(intervals, expected):
    assert peak(*intervals) == expected


@pytest.mark.parametrize(
    ("healthy", "committed", "hard", "own", "expected"),
    [
        (500, 200, False, 0, 300),
        (500, 350, False, 0, 150),
        (500, 500, False, 0, 0),
        (500, 600, False, 0, 0),
        (300, 0, False, 0, 300),
        (300, 150, False, 200, 350),
        (100, 150, False, 200, 150),
        (100, 350, False, 200, 0),
        (500, 0, True, 0, 0),
        (500, 0, True, 200, 0),
        (0, 0, False, 0, 0),
    ],
)
def test_residual(healthy, committed, hard, own, expected):
    result = residual_capacity(
        healthy=healthy, peak=committed, hard_block=hard, own_outstanding=own
    )
    assert result == expected


def test_inconsistent_duplicate_rejected():
    with pytest.raises(ValueError):
        peak(span("same", 0, 5, 200), span("same", 1, 7, 201))


@pytest.mark.parametrize("quantity", [-1, True, 0.5])
def test_invalid_quantity_rejected(quantity):
    with pytest.raises(ValueError):
        peak(span("a", 0, 5, quantity))

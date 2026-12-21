"""Pure half-open interval capacity arithmetic, independent of Django."""

from collections import defaultdict


def peak_commitment(intervals, *, start_at, end_at):
    """Maximum simultaneous demand; repeated rows for the same owner are one demand.

    Each interval is (owner, start, end, quantity). Quantities for an owner must
    agree; inconsistent data is rejected instead of silently undercounted.
    """
    if end_at <= start_at:
        raise ValueError("Invalid stock period.")
    by_owner = defaultdict(list)
    quantities = {}
    for owner, start, end, quantity in intervals:
        if type(quantity) is not int or quantity < 0 or end <= start:
            raise ValueError("Invalid stock commitment.")
        if owner in quantities and quantities[owner] != quantity:
            raise ValueError("Inconsistent owner quantity.")
        quantities[owner] = quantity
        start, end = max(start, start_at), min(end, end_at)
        if start < end:
            by_owner[owner].append((start, end))
    changes = defaultdict(int)
    for owner, spans in by_owner.items():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        for start, end in merged:
            changes[start] += quantities[owner]
            changes[end] -= quantities[owner]
    current = peak = 0
    for instant in sorted(changes):
        current += changes[instant]
        peak = max(peak, current)
    return peak


def residual_capacity(*, healthy, peak, hard_block=False, own_outstanding=0):
    """On-hand stock minus simultaneous undelivered commitments.

    Credit only the excluded dossier's exact outstanding units when replacing
    its existing commitment; the general catalogue receives no such credit.
    """
    if any(type(x) is not int or x < 0 for x in (healthy, peak, own_outstanding)):
        raise ValueError("Invalid stock quantity.")
    if hard_block:
        return 0
    return max(healthy + own_outstanding - peak, 0)

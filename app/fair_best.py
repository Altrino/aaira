"""Compare two drivers fairly when one has more laps: more laps give more chances at a great one.

The driver with more counts as the best X you'd expect from them in as many laps as the other has. Exact, no simulation.
(Albert, Dec 29: "i have more laps so i can have better bests. how can we normalize the comparison")
"""
from __future__ import annotations

from math import comb


def fair_weights(n: int, draw: int, top: int) -> list[float]:
    """How much each of n laps, fastest first, counts toward the average of the best `top` in `draw` laps picked from them at random.
    With n == draw it is simply the best `top`; with top == draw it is the plain average of all n."""
    w = [0.0] * n
    for r in range(1, n + 1):
        for j in range(1, top + 1):                              # lap r is the j-th fastest of the draw
            if r >= j and n - r >= draw - j:
                w[r - 1] += comb(r - 1, j - 1) * comb(n - r, draw - j) / comb(n, draw)
    return [x / top for x in w]


def fair_best(values: list, draw: int, top: int) -> float | None:
    """`values` belong to all of a driver's laps, fastest lap first (the times, or say the brake point on each). None = mostly missing."""
    kept = [(v, w) for v, w in zip(values, fair_weights(len(values), draw, top)) if v is not None]
    total = sum(w for _, w in kept)
    return sum(v * w for v, w in kept) / total if total > 0.5 else None

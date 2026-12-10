"""Hand-written agreement statistics (ADR-0003): raw agreement, Cohen's kappa, and a paired
percentile bootstrap. Pure functions over two equal-length sequences."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Sequence

type Stat = Callable[[Sequence[bool], Sequence[bool]], float]


def _pairs(a: Sequence[bool], b: Sequence[bool]) -> list[tuple[bool, bool]]:
    return list(zip(a, b, strict=True))


def raw_agreement(a: Sequence[bool], b: Sequence[bool]) -> float:
    pairs = _pairs(a, b)
    return sum(x == y for x, y in pairs) / len(pairs) if pairs else 0.0


def cohens_kappa(a: Sequence[bool], b: Sequence[bool]) -> float:
    """(p_o - p_e) / (1 - p_e). When both raters use one category only, p_e = 1 and agreement is
    trivially perfect: 1.0, as scikit-learn reports it."""
    n = len(_pairs(a, b))
    if n == 0:
        return 0.0
    freq_a, freq_b = Counter(a), Counter(b)
    p_e = sum(freq_a[c] * freq_b[c] for c in freq_a) / n**2
    return 1.0 if p_e >= 1.0 else (raw_agreement(a, b) - p_e) / (1 - p_e)


def bootstrap_ci(
    a: Sequence[bool],
    b: Sequence[bool],
    statistic: Stat,
    *,
    resamples: int = 1000,
    seed: int = 1337,
) -> tuple[float, float]:
    """95% percentile interval, resampling pairs together (never a and b independently).
    Deterministic for a fixed seed; n <= 1 gives (point, point)."""
    pairs = _pairs(a, b)
    if len(pairs) <= 1:
        point = statistic(a, b)
        return (point, point)
    rng = random.Random(seed)
    samples = (rng.choices(pairs, k=len(pairs)) for _ in range(resamples))
    stats = sorted(statistic([x for x, _ in s], [y for _, y in s]) for s in samples)
    return (stats[int(0.025 * resamples)], stats[int(0.975 * resamples) - 1])

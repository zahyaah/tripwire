"""Agreement statistics against hand-computed values."""

from __future__ import annotations

import pytest

from tripwire.judge.stats import bootstrap_ci, cohens_kappa, raw_agreement

T, F = True, False


def test_raw_agreement() -> None:
    assert raw_agreement([T, T, F, F, T], [T, F, F, F, T]) == pytest.approx(4 / 5)
    assert raw_agreement([], []) == 0.0
    with pytest.raises(ValueError, match=r"shorter|longer"):
        raw_agreement([T, F], [T])


def test_cohens_kappa_hand_computed() -> None:
    # p_o = 5/6; p_e = (3/6)(2/6) + (3/6)(4/6) = 1/2; kappa = (5/6 - 1/2) / (1/2) = 2/3
    assert cohens_kappa([T, T, T, F, F, F], [T, T, F, F, F, F]) == pytest.approx(2 / 3)


def test_cohens_kappa_edges() -> None:
    assert cohens_kappa([T, F, T], [T, F, T]) == 1.0
    assert cohens_kappa([T, F], [F, T]) == pytest.approx(-1.0)
    assert cohens_kappa([T, T], [T, T]) == 1.0  # one category only: trivially perfect
    assert cohens_kappa([], []) == 0.0


def test_bootstrap_ci_is_deterministic_ordered_and_degenerate_for_one_point() -> None:
    a = [T, T, F, T, F, F, T, T, F, T]
    b = [T, F, F, T, F, T, T, T, F, F]
    low, high = bootstrap_ci(a, b, cohens_kappa)
    assert (low, high) == bootstrap_ci(a, b, cohens_kappa)
    assert low <= cohens_kappa(a, b) <= high
    assert bootstrap_ci([T], [F], raw_agreement) == (0.0, 0.0)

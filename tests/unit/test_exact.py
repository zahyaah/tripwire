from __future__ import annotations

import pytest

from tripwire.metrics.exact import exact_permutation_p, holm
from tripwire.report.tau_gate import stratified_permutation_p


def test_one_collapsing_task_matches_the_hand_computed_tail() -> None:
    # 12/12 against 0/4: one labelling in C(16,4) = 1820 is this bad, doubled for two sides.
    assert exact_permutation_p([(12, 12, 0, 4)], 1) == pytest.approx(2 / 1820)


def test_agrees_with_the_sampled_test_it_replaces() -> None:
    counts = [(12, 12, 3, 4), (8, 12, 1, 4), (10, 12, 2, 4)]
    for k, metric in ((1, "pass^1"), (4, "pass^4")):
        sampled = stratified_permutation_p(counts, metric)  # type: ignore[arg-type]
        assert exact_permutation_p(counts, k) == pytest.approx(sampled, abs=0.02)


def test_identical_results_give_p_of_one() -> None:
    assert exact_permutation_p([(12, 12, 4, 4), (0, 12, 0, 4)], 4) == 1.0


def test_holm_steps_down_and_stays_monotone() -> None:
    assert holm({"a": 0.01, "b": 0.04, "c": 0.03}) == pytest.approx(
        {"a": 0.03, "c": 0.06, "b": 0.06}
    )

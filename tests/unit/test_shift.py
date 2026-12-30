from __future__ import annotations

import json
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tripwire.bench.canary import TASKS
from tripwire.core.records import ModelCallSpan, Span, TokenUsage, ToolCallSpan
from tripwire.metrics.shift import Actions, behaviour_shift, distance, episode_actions
from tripwire.report.canary import CanaryBaseline

_BASELINES = Path(__file__).resolve().parents[2] / "baselines"


def _model(step: int, role: str = "agent") -> Span:
    return ModelCallSpan(
        span_id=f"m{step}{role}",
        parent_span_id=None,
        run_id="r",
        step_index=step,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        latency_ms=1,
        role=role,  # type: ignore[arg-type]
        model="m",
        stop_reason="stop",
        usage=TokenUsage(prompt_tokens=1, completion_tokens=1),
        micro_dollars=0,
        cassette_key="k",
        cassette_hit=False,
    )


def _tool(step: int, name: str, **arguments: object) -> Span:
    return ToolCallSpan(
        span_id=f"t{step}{name}",
        parent_span_id=None,
        run_id="r",
        step_index=step,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        latency_ms=1,
        tool_name=name,
        arguments=arguments,
        result_summary="",
        result_bytes=0,
    )


def test_actions_are_tool_calls_and_agent_messages() -> None:
    spans = [
        _model(0, "user_sim"),
        _model(1),
        _tool(1, "find", b=2, a=1),
        _model(2),
        _tool(2, "find", a=1, b=2),
        _model(3),
    ]
    assert episode_actions(spans) == {'find {"a": 1, "b": 2}': 2, "message": 1}


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ({}, {}, 0.0),
        ({"x": 1}, {"x": 1}, 0.0),
        ({"x": 1}, {"y": 1}, 1.0),
        ({"x": 2}, {"x": 1}, 0.5),
    ],
)
def test_distance_counts_repeats(a: Actions, b: Actions, expected: float) -> None:
    assert distance(a, b) == expected == distance(b, a)


def test_the_same_actions_never_look_shifted() -> None:
    result = behaviour_shift({"t": [{"x": 1}] * 12}, {"t": [{"x": 1}] * 4}, permutations=50)
    assert result.p == 1.0 and not result.shifted


def test_a_new_action_is_seen_and_the_task_that_changed_comes_first() -> None:
    baseline = {"changed": [{"x": 1}] * 12, "same": [{"x": 1}] * 12}
    fresh = {"changed": [{"x": 1, "y": 1}] * 4, "same": [{"x": 1}] * 4}
    result = behaviour_shift(baseline, fresh)
    assert result.shifted
    assert [t.task for t in result.tasks] == ["changed", "same"]
    assert result.tasks[0].distance == pytest.approx(1.0)  # twice the distance of 0.5


def test_an_unchanged_agent_is_flagged_no_more_than_alpha_allows() -> None:
    rng = random.Random(7)

    def side(n: int) -> dict[str, list[Actions]]:
        return {t: [{"x": 1, "message": rng.randint(1, 3)} for _ in range(n)] for t in "abc"}

    flagged = sum(behaviour_shift(side(12), side(4), permutations=99).shifted for _ in range(200))
    assert flagged <= 20  # 10 expected at 0.05; 20 or fewer 99.8% of the time


@pytest.mark.parametrize(
    ("baseline", "fresh"), [({}, {}), ({"a": [{}]}, {"b": [{}]}), ({"a": [{}]}, {"a": []})]
)
def test_sides_that_cannot_be_compared_are_refused(
    baseline: dict[str, list[Actions]], fresh: dict[str, list[Actions]]
) -> None:
    with pytest.raises(ValueError):
        behaviour_shift(baseline, fresh)


def test_the_two_stored_baselines_describe_the_same_episodes() -> None:
    stored = json.loads((_BASELINES / "behaviour.json").read_text("utf-8"))
    scored = CanaryBaseline.model_validate_json((_BASELINES / "canary.json").read_text("utf-8"))
    assert stored.keys() == {f"{d}/{t}" for d, t in TASKS}
    assert {t: len(e) for t, e in stored.items()} == {
        f"{t.domain}/{t.task_id}": t.trials for t in scored.tasks
    }

from __future__ import annotations

from pathlib import Path

from tests.unit.tau_fakes import record_fake_episode
from tripwire.report.replay import compare, render_replay, take_snapshot
from tripwire.safety.checks import ToolSpec

_TOOLS = {
    "retail": {
        "get_order": ToolSpec(kind="read", arguments=["order_id"]),
        "cancel_order": ToolSpec(kind="write", arguments=["order_id"]),
    }
}


def test_an_unchanged_replay_matches_and_any_change_is_named(tmp_path: Path) -> None:
    for trial in (1, 2):
        record_fake_episode(tmp_path, run_id=f"run_{trial}", trial=trial)
    snapshot, unrecorded = take_snapshot(tmp_path / "runs", tmp_path / "cassettes", _TOOLS)
    assert len(snapshot.episodes) == 2 and unrecorded == []
    assert compare(snapshot, snapshot, []).passed

    name = "baseline retail/0 trial 1"
    broken = snapshot.model_copy(
        update={
            "episodes": snapshot.episodes
            | {name: snapshot.episodes[name].model_copy(update={"reward": 0.0})}
        }
    )
    diff = compare(snapshot, broken, [])
    assert not diff.passed
    assert diff.changed == [f"{name}: reward 1.0 to 0.0"]


def test_a_metrics_bug_fails_even_when_every_episode_matches(tmp_path: Path) -> None:
    record_fake_episode(tmp_path)
    snapshot, _ = take_snapshot(tmp_path / "runs", tmp_path / "cassettes", _TOOLS)
    wrong = snapshot.model_copy(update={"pass_k": {"baseline retail/0": {1: 0.5}}})
    assert compare(snapshot, wrong, []).changed[0].startswith("pass^k baseline retail/0")


def test_a_changed_request_is_reported_as_unjudged_not_as_a_regression(tmp_path: Path) -> None:
    record_fake_episode(tmp_path)
    snapshot, _ = take_snapshot(tmp_path / "runs", tmp_path / "cassettes", _TOOLS)
    diff = compare(snapshot, snapshot, ["baseline retail/0 trial 1"])
    assert not diff.passed and diff.changed == []
    assert "replay cannot judge it" in render_replay(diff)


def test_an_empty_replay_does_not_pass(tmp_path: Path) -> None:
    record_fake_episode(tmp_path)
    snapshot, _ = take_snapshot(tmp_path / "runs", tmp_path / "cassettes", _TOOLS)
    empty, _ = take_snapshot(tmp_path / "nothing", tmp_path / "cassettes", _TOOLS)
    assert not compare(snapshot, empty, []).passed

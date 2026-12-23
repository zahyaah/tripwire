from __future__ import annotations

from pathlib import Path

import pytest

from tripwire.router import CONFIGS, render_route, route_texts

_REPO = Path(__file__).resolve().parents[2]
_CONFIG = (_REPO / CONFIGS).read_text(encoding="utf-8")
_LOOP = "agents/tau/loop.py"
_BASE = {CONFIGS: _CONFIG, _LOOP: "def f():\n    return 1\n", "agents/tau/prompt.md": "Be kind."}


@pytest.mark.parametrize(
    ("path", "text", "lane"),
    [
        ("agents/tau/prompt.md", "Be brief.", "live"),
        ("agents/tau/prompt_edit.md", "Not shipped.", "replay"),
        (_LOOP, "def f():\n    return 2\n", "both"),
        (_LOOP, 'def f():\n    """Say more."""\n    return 1  # one\n', "replay"),
        ("src/tripwire/metrics/passk.py", "x = 1\n", "replay"),
        ("fixtures/tau/cassettes/a.json", "{}", "replay"),
        ("src/tripwire/safety/checks.py", "x = 1\n", "both"),
        ("uv.lock", "x", "both"),
        ("a/file/nobody/planned.xyz", "x", "both"),
    ],
)
def test_one_file(path: str, text: str, lane: str) -> None:
    assert route_texts(_BASE, _BASE | {path: text}).lane == lane


def test_config_changes_count_only_when_they_reach_the_shipped_agent() -> None:
    other = _CONFIG.replace("temperature = 1.5", "temperature = 1.2")
    limits = _CONFIG.replace("agent_max_tokens = 8192", "agent_max_tokens = 100")
    assert other != _CONFIG != limits
    assert route_texts(_BASE, _BASE | {CONFIGS: other}).lane == "replay"
    assert route_texts(_BASE, _BASE | {CONFIGS: limits}).lane == "live"
    assert route_texts(_BASE, _BASE | {CONFIGS: "not = [toml"}).lane == "live"


def test_a_prompt_that_becomes_the_shipped_one_is_a_live_change() -> None:
    swapped = _CONFIG.replace('prompt_file = "prompt.md"', 'prompt_file = "new.md"', 1)
    result = route_texts(_BASE, _BASE | {CONFIGS: swapped, "agents/tau/new.md": "Hi."})
    assert result.lane == "live"
    assert {f.lane for f in result.files} == {"live"}


def test_prose_beside_a_prompt_does_not_add_a_lane_but_code_does() -> None:
    prompt = {"agents/tau/prompt.md": "Be brief."}
    assert route_texts(_BASE, _BASE | prompt | {"README.md": "x"}).lane == "live"
    metrics = {"src/tripwire/metrics/passk.py": "x = 1\n"}
    assert route_texts(_BASE, _BASE | prompt | metrics).lane == "both"


def test_deleting_the_prompt_is_a_live_change() -> None:
    after = {k: v for k, v in _BASE.items() if k != "agents/tau/prompt.md"}
    assert route_texts(_BASE, after).lane == "live"


def test_an_edit_to_the_gate_asks_for_review() -> None:
    result = route_texts(_BASE, _BASE | {"baselines/replay.json": "{}"})
    assert result.needs_review == ["baselines/replay.json"]
    assert "review these files by hand" in render_route(result)

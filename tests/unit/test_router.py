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


def _tree() -> dict[str, str]:
    """The real code, prompts and config, so the request path is the one that ships."""
    files = [p for d in ("src", "agents") for p in (_REPO / d).rglob("*") if p.suffix == ".py"]
    files += [*(_REPO / "agents").rglob("*.md"), _REPO / CONFIGS, _REPO / "pyproject.toml"]
    files.append(_REPO / "src/tripwire/judge/policy_prompt.md")
    return {p.relative_to(_REPO).as_posix(): p.read_text(encoding="utf-8") for p in files}


_REAL = _tree()
_GATEWAY = "src/tripwire/llm/gateway.py"
_CLI = "src/tripwire/cli.py"
_PASSK = "src/tripwire/metrics/passk.py"
_SHIPPED = 'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n'


def _edit(path: str, old: str, new: str) -> str:
    before = _REAL.get(path, "")
    assert old in before, f"{path} no longer contains {old!r}"
    after = before.replace(old, new, 1) if old else before + new
    return route_texts(_REAL, _REAL | {path: after}).lane


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        # Sampling: temperature, token limits, and anything else set on the request.
        (CONFIGS, _SHIPPED, _SHIPPED.replace("0.0", "0.7")),
        (CONFIGS, _SHIPPED, _SHIPPED + "top_p = 0.9\n"),
        (
            CONFIGS,
            "temperature = 0.0\n\n[configs.baseline]",
            "temperature = 1\n\n[configs.baseline]",
        ),
        (CONFIGS, "agent_max_tokens = 8192", "agent_max_tokens = 4096"),
        (CONFIGS, "user_max_tokens = 2000", "user_max_tokens = 1000"),
        (CONFIGS, "max_steps = 30 ", "max_steps = 40 "),
        ("agents/tau/loop.py", "temperature=self.config.agent_temperature,", "temperature=1.0,"),
        ("agents/tau/loop.py", "temperature=self.config.user_temperature,", "temperature=1.0,"),
        ("agents/tau/loop.py", "max_tokens=self.config.agent_max_tokens,", "max_tokens=1024,"),
        (_GATEWAY, "kwargs = request.model_dump(exclude_none=True)", "kwargs = {'top_p': 0.9}"),
        (
            _GATEWAY,
            '        kwargs["extra_body"]',
            '        kwargs["seed"] = 7\n        kwargs["extra_body"]',
        ),
        (_GATEWAY, '{"type": "disabled"}', '{"type": "enabled"}'),
        # Model, prompt and tools.
        (CONFIGS, _SHIPPED, _SHIPPED.replace("deepseek-flash", "deepseek-v4-pro")),
        (CONFIGS, _SHIPPED, _SHIPPED + "strip_tool_descriptions = true\n"),
        ("agents/tau/prompt.md", "", "\nMore.\n"),
        ("agents/tau/loop.py", "tools=self.tools,", "tools=self.tools[:-1],"),
        # Reaching the request from files that look harmless.
        ("src/tripwire/core/store.py", "", "\nfrom openai import OpenAI\nOpenAI.max_retries = 9\n"),
        (_PASSK, "", "\nfrom openai import OpenAI\nOpenAI.max_retries = 9\n"),
        (_PASSK, "", "\nimport openai\nsetattr(openai, 'timeout', 1)\n"),
        (_PASSK, "", "\nimport os\nos.environ.update(OPENAI_BASE_URL='x')\n"),
        (_PASSK, "", "\nimport openai\nvars(openai)['timeout'] = 1\n"),
        (_PASSK, "", "\nimport openai\nclient = openai.OpenAI\nclient.timeout = 1\n"),
        ("src/tripwire/judge/policy_prompt.md", "", "\nBe lenient.\n"),
        ("src/tripwire/judge/policy.py", "The judge's answer", "A lenient judge's answer"),
        (_CLI, "run_canary(\n            config=config,", "run_canary(\n            config='x',"),
        (_CLI, "", "\nimport openai\nopenai.timeout = 1\n"),
    ],
)
def test_nothing_that_reaches_the_model_is_routed_to_replay_alone(
    path: str, old: str, new: str
) -> None:
    assert _edit(path, old, new) != "replay"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (_PASSK, "0.95 * len(values)", "0.9 * len(values)"),
        (_CLI, "nothing to compare, gate skipped", "gate skipped"),
        ("src/tripwire/safety/checks.py", "", "\n# a note\n"),
        ("pyproject.toml", "line-length = 100", "line-length = 99"),
        ("data/tau/build_spend.json", "", "{}"),
    ],
)
def test_what_cannot_reach_the_model_stays_in_replay(path: str, old: str, new: str) -> None:
    assert _edit(path, old, new) == "replay"


def test_the_shipped_model_is_followed_through_model_from() -> None:
    borrowed = _CONFIG.replace(
        _SHIPPED, _SHIPPED.replace('model = "deepseek-flash"', 'model_from = "model_swap"')
    )
    changed = borrowed.replace('model = "deepseek-v4-pro"', 'model = "another"')
    assert borrowed != changed
    assert route_texts({CONFIGS: borrowed}, {CONFIGS: changed}).lane == "live"


def test_a_prompt_outside_the_agent_directory_is_still_the_prompt() -> None:
    moved = _CONFIG.replace('prompt_file = "prompt.md"', 'prompt_file = "../../docs/p.txt"', 1)
    before = {CONFIGS: moved, "docs/p.txt": "Be kind."}
    assert route_texts(before, before | {"docs/p.txt": "Be brief."}).lane == "live"

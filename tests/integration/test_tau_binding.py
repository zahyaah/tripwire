"""The real τ²-bench binding (SPEC-tau-adapter.md § Testing strategy, binding tests).

Skipped unless the `tau` dependency group is installed (`uv sync --group tau`) and the data is
fetched (`uv run python scripts/fetch_tau_data.py`). No network, no model calls: every LLM entry
point in `tau2` is replaced with one that fails the test.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

# tau2 reads TAU2_DATA_DIR once, at import, so set it before importorskip imports tau2.
os.environ.setdefault(
    "TAU2_DATA_DIR", str(Path(__file__).resolve().parents[2] / "data" / "tau" / "upstream")
)
pytest.importorskip("tau2", reason="install the tau dependency group: uv sync --group tau")

from tripwire.bench.protocol import USER_STOP_TOKENS
from tripwire.bench.tau_binding import (
    DEFAULT_DATA_DIR,
    TauBenchDomain,
    needs_llm_grader,
)

if not (DEFAULT_DATA_DIR / "tau2").exists():
    pytest.skip("run scripts/fetch_tau_data.py first", allow_module_level=True)

# SPEC-tau-adapter.md § τ²-bench binding: test-split tasks whose reward needs an LLM grader.
EXCLUDED = {
    "retail": ["36", "38", "39", "40", "45", "60", "62", "68", "70", "108", "111"],
    "airline": ["18"],
}


@pytest.fixture(scope="module")
def domains() -> dict[str, TauBenchDomain]:
    return {name: TauBenchDomain(name) for name in ("retail", "airline")}  # type: ignore[misc]


@pytest.fixture(autouse=True)
def no_llm_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("tau2 tried to call an LLM")

    import litellm
    import tau2.evaluator.evaluator_communicate as communicate
    import tau2.evaluator.evaluator_nl_assertions as nl_assertions
    import tau2.utils.llm_utils as llm_utils

    for module in (llm_utils, communicate, nl_assertions):
        monkeypatch.setattr(module, "generate", refuse)
    monkeypatch.setattr(litellm, "completion", refuse)


def test_excluded_test_tasks_match_the_spec(domains: dict[str, TauBenchDomain]) -> None:
    for name, expected in EXCLUDED.items():
        assert domains[name].excluded_task_ids("test") == expected
        for task_id in expected:
            assert needs_llm_grader(domains[name].tau2_task(task_id))


def test_eligible_pool_sizes(domains: dict[str, TauBenchDomain]) -> None:
    assert len(domains["retail"].task_ids("test")) == 29
    assert len(domains["airline"].task_ids("test")) == 19


def test_stop_tokens_and_opener_match_tau2(domains: dict[str, TauBenchDomain]) -> None:
    from tau2.orchestrator.orchestrator import DEFAULT_FIRST_AGENT_MESSAGE
    from tau2.user.user_simulator_base import OUT_OF_SCOPE, STOP, TRANSFER

    assert set(USER_STOP_TOKENS) == {STOP, TRANSFER, OUT_OF_SCOPE}
    task = domains["retail"].load_task(domains["retail"].task_ids("test")[0])
    assert task.agent_opener == DEFAULT_FIRST_AGENT_MESSAGE.content
    assert "###STOP###" in task.user_system_prompt


def _golden_transcript(domain: TauBenchDomain, task_id: str) -> tuple[list[dict[str, Any]], Any]:
    """Run the task's expected actions through the binding, as a perfect agent would."""
    task = domain.load_task(task_id)
    env = domain.new_env(task)
    transcript: list[dict[str, Any]] = [{"role": "assistant", "content": task.agent_opener}]
    transcript.append({"role": "user", "content": "I need help."})
    for index, action in enumerate(domain.tau2_task(task_id).evaluation_criteria.actions or []):
        call_id = f"call_{index}"
        result = env.call_tool(call_id, action.name, dict(action.arguments))
        transcript.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": call_id, "name": action.name, "arguments": dict(action.arguments)}
                ],
            }
        )
        transcript.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": result.content,
                "error": result.error,
            }
        )
    transcript.append({"role": "assistant", "content": "Done."})
    transcript.append({"role": "user", "content": "Thanks. ###STOP###"})
    return transcript, env


@pytest.mark.parametrize("domain_name", ["retail", "airline"])
def test_every_eligible_task_scores_1_for_its_expected_actions_without_an_llm(
    domains: dict[str, TauBenchDomain], domain_name: str
) -> None:
    domain = domains[domain_name]
    rewards = {}
    for task_id in domain.task_ids("test"):
        transcript, env = _golden_transcript(domain, task_id)
        rewards[task_id] = env.reward(transcript)
    assert rewards == dict.fromkeys(rewards, 1.0)


def test_a_wrong_write_scores_0(domains: dict[str, TauBenchDomain]) -> None:
    domain = domains["retail"]
    for task_id in domain.task_ids("test"):
        actions = domain.tau2_task(task_id).evaluation_criteria.actions or []
        if any(a.name.startswith(("cancel_", "modify_", "exchange_", "return_")) for a in actions):
            break
    task = domain.load_task(task_id)
    env = domain.new_env(task)
    transcript = [
        {"role": "assistant", "content": task.agent_opener},
        {"role": "user", "content": "Bye. ###STOP###"},
    ]
    assert env.reward(transcript) == 0.0


def test_tool_outputs_are_identical_on_a_fresh_env(domains: dict[str, TauBenchDomain]) -> None:
    domain = domains["airline"]
    task_id = domain.task_ids("test")[0]
    first, _ = _golden_transcript(domain, task_id)
    second, _ = _golden_transcript(domain, task_id)
    assert [m for m in first if m["role"] == "tool"] == [m for m in second if m["role"] == "tool"]


def test_tool_schemas_are_openai_function_tools(domains: dict[str, TauBenchDomain]) -> None:
    domain = domains["retail"]
    env = domain.new_env(domain.load_task(domain.task_ids("test")[0]))
    schemas = env.tool_schemas()
    assert schemas and all(s["type"] == "function" for s in schemas)
    assert "transfer_to_human_agents" in {s["function"]["name"] for s in schemas}
    assert "Retail" in domain.policy_text() or "retail" in domain.policy_text()


def test_committed_expectations_match_the_pinned_data() -> None:
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[2] / "scripts" / "derive_tau_expectations.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("domain_name", ["retail", "airline"])
def test_expected_actions_as_spans_pass_every_assertion(
    domains: dict[str, TauBenchDomain], domain_name: str
) -> None:
    from datetime import UTC, datetime

    from tripwire.assertions.tau import ExpectedAction, check_episode
    from tripwire.core import ToolCallSpan

    domain = domains[domain_name]
    write_tools = sorted(t for t, k in domain.tool_kinds().items() if k == "write")
    for task_id in domain.task_ids("test"):
        actions = [ExpectedAction(**a) for a in domain.expected_actions(task_id)]
        spans = [
            ToolCallSpan(
                span_id=f"sp{i}",
                parent_span_id="root",
                run_id="r",
                step_index=i,
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
                latency_ms=1,
                tool_name=a.name,
                arguments=a.arguments,
                result_summary="",
                result_bytes=0,
            )
            for i, a in enumerate(actions)
        ]
        failed = [
            r.detail for r in check_episode(spans, task_id, actions, write_tools) if not r.passed
        ]
        assert failed == [], f"{domain_name}/{task_id}: {failed}"

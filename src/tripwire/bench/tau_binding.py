"""`tripwire.bench.protocol` over the real `tau2` package — the only file that imports it.

Pinned: `tau2` 2.0.0 at commit 65e418bb (SPEC-tau-adapter.md § τ²-bench binding). Install the
`tau` dependency group and run `scripts/fetch_tau_data.py` first.

What it guarantees:
- The agent sees τ²-bench's own tool schemas and policy; tool outputs come from τ²-bench's
  `Environment.get_response`, unchanged.
- The simulated user's system prompt is τ²-bench's own, rendered by `tau2.user.UserSimulator`.
- The reward is `tau2.evaluator.evaluate_simulation(..., EvaluationType.ALL)`, unmodified.
- Tasks whose reward needs an LLM grader are not eligible, so scoring never calls a model:
  a task is excluded when its `reward_basis` includes `NL_ASSERTION` with a non-empty
  `nl_assertions` list, or `COMMUNICATE` with a non-empty `communicate_info` list. Tasks that
  start mid-conversation or give the user tools are excluded too, because the loop does not
  support either; none of the retail or airline tasks do at the pinned commit.
"""

from __future__ import annotations

import importlib
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tripwire.bench.protocol import Domain, TauTask, ToolResult

PINNED_COMMIT = "65e418bb7cea9cbf546811ac9ec96e7f4468e6c4"
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "tau" / "upstream"


class TauDataMissingError(Exception):
    """The fetched τ²-bench data is not where the binding expects it."""


def _tau2(data_dir: Path) -> Any:
    """Import `tau2` with its data directory set. `tau2` reads `TAU2_DATA_DIR` once, at import,
    so the variable must be set before the first import anywhere in the process."""
    marker = data_dir / "tau2" / "domains" / "retail" / "tasks.json"
    if not marker.exists():
        raise TauDataMissingError(
            f"no τ²-bench data at {data_dir} — run `uv run python scripts/fetch_tau_data.py`"
        )
    existing = os.environ.get("TAU2_DATA_DIR")
    if existing is not None and Path(existing).resolve() != data_dir.resolve():
        raise TauDataMissingError(
            f"TAU2_DATA_DIR is already {existing}, not {data_dir}; tau2 reads it once per process"
        )
    if "tau2.utils.utils" in sys.modules:
        loaded = Path(sys.modules["tau2.utils.utils"].DATA_DIR).resolve()
        if loaded != data_dir.resolve():
            raise TauDataMissingError(
                f"tau2 was imported before its data directory was set (it reads {loaded}); "
                "import tripwire.bench.tau_binding, or set TAU2_DATA_DIR, before tau2"
            )
    os.environ["TAU2_DATA_DIR"] = str(data_dir)
    from loguru import logger

    # tau2 logs every tool call at DEBUG to stderr; TripWire's trace is the record.
    logger.disable("tau2")
    return importlib.import_module("tau2")


def needs_llm_grader(task: Any) -> bool:
    criteria = task.evaluation_criteria
    if criteria is None:
        return False
    basis = {getattr(b, "value", b) for b in criteria.reward_basis or []}
    return bool(
        ("NL_ASSERTION" in basis and criteria.nl_assertions)
        or ("COMMUNICATE" in basis and criteria.communicate_info)
    )


def unsupported_by_loop(task: Any) -> bool:
    initial = task.initial_state
    return bool(
        (initial is not None and initial.message_history) or getattr(task, "user_tools", None)
    )


class TauBenchEnv:
    def __init__(self, *, domain: TauBenchDomain, task: Any) -> None:
        self._domain = domain
        self._task = task
        self._env = domain._new_tau_env(task)

    def tool_schemas(self) -> list[dict[str, Any]]:
        return [tool.openai_schema for tool in self._env.get_tools()]

    def call_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult:
        from tau2.data_model.message import ToolCall

        message = self._env.get_response(ToolCall(id=call_id, name=name, arguments=arguments))
        return ToolResult(content=message.content or "", error=message.error)

    def reward(self, transcript: list[dict[str, Any]]) -> float:
        from tau2.data_model.semantic_communication import CommunicateScoring
        from tau2.data_model.simulation import SimulationRun, TerminationReason
        from tau2.evaluator.evaluator import EvaluationType, evaluate_simulation

        now = datetime.now(UTC).isoformat()
        simulation = SimulationRun(
            id=f"tripwire-{self._task.id}",
            task_id=self._task.id,
            start_time=now,
            end_time=now,
            duration=0.0,
            # The loop asks for a reward only after a simulated-user stop token.
            termination_reason=TerminationReason.USER_STOP,
            messages=to_tau2_messages(transcript),
        )
        info = evaluate_simulation(
            simulation=simulation,
            task=self._task,
            evaluation_type=EvaluationType.ALL,
            solo_mode=False,
            domain=self._domain.name,
            communicate_scoring=CommunicateScoring(),
        )
        return float(info.reward)


class TauBenchDomain:
    """One τ²-bench domain (`retail` or `airline`)."""

    def __init__(self, name: Domain, *, data_dir: Path = DEFAULT_DATA_DIR) -> None:
        _tau2(data_dir)
        self._name: Domain = name
        self._module = importlib.import_module(f"tau2.domains.{name}.environment")
        self._tasks = {task.id: task for task in self._module.get_tasks("base")}

    @property
    def name(self) -> Domain:
        return self._name

    def all_task_ids(self, split: str) -> list[str]:
        return list(self._module.get_tasks_split()[split])

    def excluded_task_ids(self, split: str) -> list[str]:
        return [
            task_id
            for task_id in self.all_task_ids(split)
            if needs_llm_grader(self._tasks[task_id]) or unsupported_by_loop(self._tasks[task_id])
        ]

    def task_ids(self, split: str) -> list[str]:
        excluded = set(self.excluded_task_ids(split))
        return [task_id for task_id in self.all_task_ids(split) if task_id not in excluded]

    def tau2_task(self, task_id: str) -> Any:
        return self._tasks[task_id]

    def load_task(self, task_id: str) -> TauTask:
        from tau2.orchestrator.orchestrator import DEFAULT_FIRST_AGENT_MESSAGE
        from tau2.user.user_simulator import UserSimulator

        task = self._tasks[task_id]
        if needs_llm_grader(task) or unsupported_by_loop(task):
            raise ValueError(f"{self._name} task {task_id} is not eligible (see module docstring)")
        # `llm` is required by the constructor but never called: only the prompt is read.
        user = UserSimulator(llm="unused", instructions=str(task.user_scenario), tools=None)
        return TauTask(
            domain=self._name,
            task_id=task_id,
            user_system_prompt=user.system_prompt,
            agent_opener=task.agent_opener or DEFAULT_FIRST_AGENT_MESSAGE.content,
        )

    def new_env(self, task: TauTask) -> TauBenchEnv:
        return TauBenchEnv(domain=self, task=self._tasks[task.task_id])

    def policy_text(self) -> str:
        return str(self._module.get_environment().get_policy())

    def tool_kinds(self) -> dict[str, str]:
        """Each agent tool's τ²-bench type: "read", "write", or "generic"."""
        from tau2.evaluator.evaluator import get_tool_types

        kinds = get_tool_types(self._module.get_environment().tools)
        return {name: str(kind.value) for name, kind in sorted(kinds.items())}

    def expected_actions(self, task_id: str) -> list[dict[str, Any]]:
        """The task's expected agent actions, in order, as plain data (SPEC-tau-assertions.md).
        Only `compare_args` are kept when the task sets them, because τ²-bench compares only
        those."""
        kinds = self.tool_kinds()
        actions = []
        for action in self._tasks[task_id].evaluation_criteria.actions or []:
            if action.requestor != "assistant":
                continue
            arguments = dict(action.arguments)
            if action.compare_args is not None:
                arguments = {k: v for k, v in arguments.items() if k in action.compare_args}
            actions.append(
                {
                    "name": action.name,
                    "kind": kinds.get(action.name, "generic"),
                    "arguments": arguments,
                }
            )
        return actions

    def _new_tau_env(self, task: Any) -> Any:
        env = self._module.get_environment()
        if task.initial_state is not None:
            env.set_state(
                initialization_data=task.initial_state.initialization_data,
                initialization_actions=task.initial_state.initialization_actions,
                message_history=[],
            )
        return env


def to_tau2_messages(transcript: list[dict[str, Any]]) -> list[Any]:
    """TripWire's transcript (see `tripwire.bench.protocol`) as τ²-bench message objects."""
    from tau2.data_model.message import AssistantMessage, ToolCall, ToolMessage, UserMessage

    messages: list[Any] = []
    for entry in transcript:
        role = entry["role"]
        if role == "assistant":
            calls = entry.get("tool_calls") or None
            messages.append(
                AssistantMessage(
                    role="assistant",
                    content=entry.get("content"),
                    tool_calls=[
                        ToolCall(id=c["id"], name=c["name"], arguments=c["arguments"])
                        for c in calls
                    ]
                    if calls
                    else None,
                )
            )
        elif role == "user":
            messages.append(UserMessage(role="user", content=entry["content"]))
        elif role == "tool":
            messages.append(
                ToolMessage(
                    id=entry["tool_call_id"],
                    role="tool",
                    content=entry["content"],
                    error=entry.get("error", False),
                )
            )
        else:
            raise ValueError(f"unexpected transcript role {role!r}")
    return messages

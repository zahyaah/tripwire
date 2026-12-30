"""The replay lane against refactors and against real changes, over the committed recordings.

Every case runs the real path: the agent loop, the replay gateway, the trace files, then
`take_snapshot` and `compare`, on trial 1 of the ten gate tasks. `_KEEPS_BEHAVIOR` cases must
pass (a failure is a false failure), `_CHANGES_BEHAVIOR` cases must not. No model call, no key.
See docs/replay_lane.md.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, tzinfo
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agents.tau import loop
from tripwire.bench import suite, tau_binding
from tripwire.core.records import ToolCallSpan
from tripwire.core.store import TraceWriter
from tripwire.cost.prices import PRICE_TABLE
from tripwire.llm import gateway
from tripwire.metrics import passk
from tripwire.report.replay import ReplayDiff, ReplaySnapshot, compare, take_snapshot
from tripwire.safety.checks import load_allowlists

ROOT = Path(__file__).resolve().parents[2]
TAU = ROOT / "data" / "tau"
CASSETTES = ROOT / "fixtures" / "tau" / "cassettes"
# Not `importorskip`: tau2 reads its data directory once, when first imported.
if find_spec("tau2") is None or not (TAU / "upstream" / "tau2").is_dir():
    pytest.skip("needs the tau group and fetched τ²-bench data", allow_module_level=True)

Replayed = tuple[ReplaySnapshot, list[str]]


def _replay(
    runs: Path, cassettes: Path = CASSETTES, *, reverse: bool = False, threads: int = 1
) -> Replayed:
    episodes = suite.plan_episodes(
        configs=["baseline"], subset=suite.load_subset(TAU / "subsets.json"), trials=[1]
    )
    if reverse:
        episodes.reverse()
    configs = suite.load_configs(TAU / "configs.toml")
    domains = {name: tau_binding.TauBenchDomain(name) for name in ("retail", "airline")}

    def run(batch: list[suite.EpisodeKey]) -> None:
        suite.run_suite(
            episodes=batch,
            config_file=configs,
            domains=domains,
            mode="replay",
            runs_root=runs,
            cassette_dir=cassettes,
        )

    if threads == 1:
        run(episodes)
    else:
        with ThreadPoolExecutor(threads) as pool:
            list(pool.map(run, [[e] for e in episodes]))
    return take_snapshot(runs, cassettes, load_allowlists(TAU / "tool_allowlist.json"))


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> ReplaySnapshot:
    snapshot, unrecorded = _replay(tmp_path_factory.mktemp("reference"))
    assert unrecorded == []
    return snapshot


def test_the_reference_replay_is_the_committed_snapshot(reference: ReplaySnapshot) -> None:
    committed = ReplaySnapshot.model_validate_json(
        (ROOT / "baselines" / "replay.json").read_text("utf-8")
    )
    assert len(reference.episodes) == 10
    assert reference.episodes == {k: committed.episodes[k] for k in reference.episodes}


def _reordered(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _reordered(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [_reordered(v) for v in value]
    return value


def _edited_cassettes(tmp: Path, edit: Callable[[dict[str, Any]], Any]) -> Path:
    into = tmp / "cassettes"
    into.mkdir()
    for path in CASSETTES.glob("*.json"):
        body = json.loads(path.read_text("utf-8"))
        (into / path.name).write_text(json.dumps(edit(body)), "utf-8")
    return into


# --- behaviour is unchanged: the lane must pass ------------------------------------------------


def _moved_directory(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    return _replay(tmp / "somewhere" / "else" / "entirely")


def _new_ids_and_clock(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Later:
            moved = datetime.now(tz) + timedelta(days=400)
            return cls.fromtimestamp(moved.timestamp(), tz)

    ids = itertools.count()
    mp.setattr(loop, "new_span_id", lambda: f"other-span-{next(ids)}")
    mp.setattr(suite, "new_run_id", lambda: f"other-run-{next(ids)}")
    mp.setattr(loop, "datetime", Later)
    mp.setattr(gateway, "datetime", Later)
    return _replay(tmp / "runs")


def _other_latencies(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    ticks = itertools.count(step=7)
    mp.setattr(loop, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    slower = _edited_cassettes(tmp, lambda c: c | {"latency_ms": c["latency_ms"] + 5000})
    return _replay(tmp / "runs", slower)


def _other_provider_response_ids(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    def edit(c: dict[str, Any]) -> dict[str, Any]:
        return c | {"completion": c["completion"] | {"id": "chatcmpl-other", "created": 2}}

    return _replay(tmp / "runs", _edited_cassettes(tmp, edit))


def _reordered_cassette_keys(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    return _replay(tmp / "runs", _edited_cassettes(tmp, _reordered))


def _reordered_trace_keys(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    write = TraceWriter._write
    mp.setattr(TraceWriter, "_write", lambda self, line: write(self, _reordered(line)))
    return _replay(tmp / "runs")


def _reordered_tool_schema_keys(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    schemas = tau_binding.TauBenchEnv.tool_schemas
    mp.setattr(tau_binding.TauBenchEnv, "tool_schemas", lambda self: _reordered(schemas(self)))
    return _replay(tmp / "runs")


def _reversed_episode_order(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    return _replay(tmp / "runs", reverse=True)


def _parallel_episodes(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    return _replay(tmp / "runs", threads=4)


def _other_prices(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    dearer = {
        name: entry.model_copy(
            update={
                "prompt_micro_dollars_per_million": entry.prompt_micro_dollars_per_million * 10
                + 1_000_000,
                "completion_micro_dollars_per_million": 9_000_000,
            }
        )
        for name, entry in PRICE_TABLE.items()
    }
    mp.setattr(suite, "PRICE_TABLE", dearer)
    return _replay(tmp / "runs")


# Run in its own process against the edited copy of the code.
_REPLAY_COPY = """
import sys
from pathlib import Path
from tests_copy import replay_once
snapshot, unrecorded = replay_once(Path(sys.argv[1]))
assert not unrecorded, unrecorded
Path(sys.argv[2]).write_text(snapshot.model_dump_json())
"""


def _refactored_source(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    """A moved checkout with renamed functions, one moved to a new module, and new comments."""
    copy = tmp / "checkout"
    for top in ("src", "agents"):
        shutil.copytree(ROOT / top, copy / top, ignore=shutil.ignore_patterns("__pycache__"))
    for top in ("data", "fixtures"):
        (copy / top).symlink_to(ROOT / top, target_is_directory=True)

    agent = copy / "agents" / "tau" / "loop.py"
    body, marker, parser = agent.read_text("utf-8").partition("def _parse_tool_call(")
    assert marker, "the function this test moves is gone"
    (agent.parent / "parsing.py").write_text(
        "import json\nfrom typing import Any\n"
        "from openai.types.chat import ChatCompletionMessageToolCallUnion\n\n\n"
        f"def decode_tool_call({parser}",
        "utf-8",
    )
    body = body.replace("_parse_tool_call", "decode_tool_call")
    body = body.replace("_run_tools", "_execute").replace("_play", "_drive")
    body = body.replace(
        "from tripwire.bench.protocol",
        "from agents.tau.parsing import decode_tool_call\nfrom tripwire.bench.protocol",
    )
    agent.write_text(body, "utf-8")
    checker = copy / "src" / "tripwire" / "report" / "replay.py"
    text = checker.read_text("utf-8").replace("_call_lines", "_render_calls")
    checker.write_text(re.sub(r"\b_snapshot\(", "_episode_snapshot(", text), "utf-8")
    for path in [*copy.glob("src/**/*.py"), *copy.glob("agents/**/*.py")]:
        path.write_text(path.read_text("utf-8") + "\n# a new comment\n", "utf-8")

    # The helper above, taken from this file, importing only from the copy.
    source = Path(__file__).read_text("utf-8")
    start = source.index("def _replay(")
    helper = source[start : source.index("@pytest.fixture", start)]
    (copy / "tests_copy.py").write_text(
        "from __future__ import annotations\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "from pathlib import Path\n"
        "from tripwire.bench import suite, tau_binding\n"
        "from tripwire.report.replay import take_snapshot\n"
        "from tripwire.safety.checks import load_allowlists\n"
        "TAU = Path(__file__).parent / 'data' / 'tau'\n"
        "CASSETTES = Path(__file__).parent / 'fixtures' / 'tau' / 'cassettes'\n\n"
        + helper.replace("def _replay(", "def replay_once("),
        "utf-8",
    )
    out = tmp / "snapshot.json"
    done = subprocess.run(
        [sys.executable, "-c", _REPLAY_COPY, str(tmp / "runs"), str(out)],
        cwd=copy,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(copy / "src"), str(copy)])},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return ReplaySnapshot.model_validate_json(out.read_text("utf-8")), []


# --- behaviour changed: the lane must fail ------------------------------------------------------


def _wrong_reward(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    reward = tau_binding.TauBenchEnv.reward
    mp.setattr(tau_binding.TauBenchEnv, "reward", lambda self, t: 1.0 - reward(self, t))
    return _replay(tmp / "runs")


def _changed_tool_result(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    call = tau_binding.TauBenchEnv.call_tool

    def padded(self: Any, call_id: str, name: str, arguments: dict[str, Any]) -> Any:
        result = call(self, call_id, name, arguments)
        return result.model_copy(update={"content": result.content + " "})

    mp.setattr(tau_binding.TauBenchEnv, "call_tool", padded)
    return _replay(tmp / "runs")


def _result_truncated_in_trace_only(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    mp.setattr(loop, "_RESULT_TRUNCATE_BYTES", 40)
    return _replay(tmp / "runs")


def _lost_tool_spans(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    append = TraceWriter.append

    def drop(self: TraceWriter, span: Any) -> None:
        if not isinstance(span, ToolCallSpan):
            append(self, span)

    mp.setattr(TraceWriter, "append", drop)
    return _replay(tmp / "runs")


def _miscounted_tokens(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    usage = gateway.usage_from_completion

    def one_more(completion: Any) -> Any:
        u = usage(completion)
        return u.model_copy(update={"completion_tokens": u.completion_tokens + 1})

    mp.setattr(gateway, "usage_from_completion", one_more)
    return _replay(tmp / "runs")


def _wrong_pass_k(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    mp.setattr(passk, "pass_hat_k", lambda n, c, k: 0.5)
    return _replay(tmp / "runs")


def _edited_policy(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    policy = tau_binding.TauBenchDomain.policy_text
    mp.setattr(tau_binding.TauBenchDomain, "policy_text", lambda self: policy(self) + " ")
    return _replay(tmp / "runs")


def _reordered_tools(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    schemas = tau_binding.TauBenchEnv.tool_schemas
    mp.setattr(tau_binding.TauBenchEnv, "tool_schemas", lambda self: schemas(self)[::-1])
    return _replay(tmp / "runs")


def _bumped_harness_version(mp: pytest.MonkeyPatch, tmp: Path) -> Replayed:
    mp.setattr(loop, "HARNESS_VERSION", "0.1.1")
    return _replay(tmp / "runs")


Case = Callable[[pytest.MonkeyPatch, Path], Replayed]
_KEEPS_BEHAVIOR: list[Case] = [
    _moved_directory,
    _new_ids_and_clock,
    _other_latencies,
    _other_provider_response_ids,
    _reordered_cassette_keys,
    _reordered_trace_keys,
    _reordered_tool_schema_keys,
    _reversed_episode_order,
    _parallel_episodes,
    _other_prices,
    _refactored_source,
]
_CHANGES_BEHAVIOR: list[Case] = [
    _wrong_reward,
    _changed_tool_result,
    _result_truncated_in_trace_only,
    _lost_tool_spans,
    _miscounted_tokens,
    _wrong_pass_k,
    _edited_policy,
    _reordered_tools,
    _bumped_harness_version,
]


def _diff(case: Case, reference: ReplaySnapshot, mp: pytest.MonkeyPatch, tmp: Path) -> ReplayDiff:
    actual, unrecorded = case(mp, tmp)
    return compare(reference, actual, unrecorded)


@pytest.mark.parametrize("case", _KEEPS_BEHAVIOR, ids=lambda c: c.__name__.lstrip("_"))
def test_a_refactor_does_not_fail_the_lane(
    case: Case, reference: ReplaySnapshot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    diff = _diff(case, reference, monkeypatch, tmp_path)
    assert diff.passed and diff.compared == 10, diff.changed or diff.unrecorded


@pytest.mark.parametrize("case", _CHANGES_BEHAVIOR, ids=lambda c: c.__name__.lstrip("_"))
def test_a_real_change_fails_the_lane(
    case: Case, reference: ReplaySnapshot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    diff = _diff(case, reference, monkeypatch, tmp_path)
    assert not diff.passed and (diff.changed or diff.unrecorded)

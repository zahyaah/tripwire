"""Decide which lanes a change needs, from its diff alone.

A change needs the live lane when it can alter what the model is sent. Prompts, the shipped
config and the pinned benchmark always can. Code that builds or handles model calls might, so it
goes to both lanes, unless only comments or docstrings changed. A file no rule knows goes to both:
an unneeded canary costs cents, a skipped one merges an unmeasured change.

The router reads text, so it can be wrong. `tripwire route --verify` runs the request fingerprint
as well and fails when that disagrees with a replay-only route.
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Callable, Mapping
from fnmatch import fnmatch
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

type Lane = Literal["replay", "live", "both"]
type Reader = Callable[[str], str | None]  # a file's text, or None when it does not exist

CONFIGS = "data/tau/configs.toml"
SHIPPED = "baseline"
_AGENT_DIR = "agents/tau/"

# Model input that is not code: replaying old answers to a new question proves nothing.
_LIVE = ("data/tau/upstream.sha256",)
# Code or pins between the agent and the model.
_BOTH = (
    "agents/*.py",
    "src/tripwire/llm/*.py",
    "src/tripwire/bench/*.py",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "scripts/fetch_tau_data.py",
)
# The live lane's own rules: only running that lane exercises them. A person has to look.
_GATE_LIVE = (
    "src/tripwire/safety/*",
    "src/tripwire/cost/budget.py",
    "src/tripwire/bench/canary.py",
    "src/tripwire/bench/injection.py",
    "src/tripwire/report/canary.py",
    "src/tripwire/metrics/exact.py",
    "data/tau/subsets.json",
    "data/tau/tool_allowlist.json",
    "baselines/canary.json",
)
# The rest of the gate: a person has to look, but fresh model calls would show nothing.
_GATE_REPLAY = (
    "src/tripwire/router.py",
    "src/tripwire/bench/fingerprint.py",
    "src/tripwire/report/replay.py",
    "baselines/*",
    "fixtures/*",
    ".github/*",
    "action/*",
)
_REPLAY = (
    "src/tripwire/*",
    "tests/*",
    "scripts/*",
    "docs/*",
    "site-app/*",
    "data/tau/expectations.json",
    "data/tau/labels/*",
    "agents/*README.md",
    "README.md",
    "LICENSE",
    ".gitignore",
)


class FileRoute(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    lane: Lane
    reason: str
    gate_rule: bool = False


class Route(BaseModel):
    model_config = ConfigDict(frozen=True)

    lane: Lane
    files: list[FileRoute]

    @property
    def replay(self) -> bool:
        return self.lane != "live"

    @property
    def live(self) -> bool:
        return self.lane != "replay"

    @property
    def needs_review(self) -> list[str]:
        return [f.path for f in self.files if f.gate_rule]


def _match(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch(path, p) for p in patterns)


def _shipped_agent(configs: str | None) -> dict[str, Any] | None:
    """What the config file says about the agent that ships: not the injected regressions."""
    if configs is None:
        return None
    try:
        raw = tomllib.loads(configs)
    except tomllib.TOMLDecodeError:
        return None
    entries = raw.pop("configs", {})
    return raw | {"agent": entries.get(SHIPPED)}


def _code(source: str | None) -> str | None:
    """The parsed code without docstrings. Comments and layout are already gone."""
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            del node.body[0]
    return ast.dump(tree)


def _route_config(before: Reader, after: Reader) -> FileRoute:
    old, new = _shipped_agent(before(CONFIGS)), _shipped_agent(after(CONFIGS))
    if old is not None and old == new:
        return FileRoute(path=CONFIGS, lane="replay", reason="the shipped agent is unchanged")
    return FileRoute(
        path=CONFIGS, lane="live", reason="model, prompt file, sampling or limits changed"
    )


def _shipped_prompts(before: Reader, after: Reader) -> set[str]:
    """The prompt the shipped agent uses, on either side of the change."""
    names = set()
    for read in (before, after):
        agent = (_shipped_agent(read(CONFIGS)) or {}).get("agent") or {}
        names.add(_AGENT_DIR + str(agent.get("prompt_file", "prompt.md")))
    return names


def _route_code(path: str, before: Reader, after: Reader) -> FileRoute:
    if path.endswith(".py") and _code(before(path)) == _code(after(path)):
        return FileRoute(path=path, lane="replay", reason="comments or docstrings only")
    return FileRoute(path=path, lane="both", reason="code or pins around the model call")


def _route_prompt(path: str, before: Reader, after: Reader) -> FileRoute:
    if path in _shipped_prompts(before, after):
        return FileRoute(path=path, lane="live", reason="the shipped agent's prompt")
    return FileRoute(path=path, lane="replay", reason="a prompt the shipped agent does not use")


def _route_file(path: str, before: Reader, after: Reader) -> FileRoute:
    if path == CONFIGS:
        found = _route_config(before, after)
    elif fnmatch(path, f"{_AGENT_DIR}*.md") and not path.endswith("README.md"):
        found = _route_prompt(path, before, after)
    elif _match(path, _LIVE):
        found = FileRoute(path=path, lane="live", reason="the benchmark's policy, tools or tasks")
    elif _match(path, _GATE_LIVE + _GATE_REPLAY):
        reason = "the gate's own rules or evidence: needs a human review"
        lane: Lane = "both" if _match(path, _GATE_LIVE) else "replay"
        found = FileRoute(path=path, lane=lane, reason=reason, gate_rule=True)
    elif _match(path, _BOTH):
        found = _route_code(path, before, after)
    elif _match(path, _REPLAY):
        found = FileRoute(path=path, lane="replay", reason="cannot reach the model call")
    else:
        found = FileRoute(path=path, lane="both", reason="no rule knows this file")
    return found


def route(paths: list[str], before: Reader, after: Reader) -> Route:
    files = [_route_file(path, before, after) for path in sorted(set(paths))]
    lanes = {f.lane for f in files}
    lane: Lane = "both" if len(lanes) > 1 else next(iter(lanes), "replay")
    if lanes == {"replay", "live"} and not any(
        f.lane == "replay" and f.path.endswith(".py") for f in files
    ):
        # Prose beside a prompt edit gives the replay lane nothing to check.
        lane = "live"
    return Route(lane=lane, files=files)


def route_texts(before: Mapping[str, str], after: Mapping[str, str]) -> Route:
    """Route two in-memory trees; for tests and the router evaluation."""
    changed = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
    return route(changed, before.get, after.get)


def render_route(result: Route, *, misroute: str | None = None) -> str:
    lines = [
        f"## TripWire route: {result.lane}{' (MISROUTED)' if misroute else ''}",
        "",
        *([f"**{misroute}**", ""] if misroute else []),
        "| File | Lane | Why |",
        "|---|---|---|",
        *(f"| {f.path} | {f.lane} | {f.reason} |" for f in result.files),
        "",
    ]
    if result.needs_review:
        lines.append(
            "This change edits the gate itself. A pass from the edited gate is not independent "
            "evidence; review these files by hand."
        )
    return "\n".join(lines) + "\n"

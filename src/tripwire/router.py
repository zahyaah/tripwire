"""Decide which lanes a change needs, from its diff alone.

A change needs the live lane when it can alter what the model is sent or how the agent behaves.
Prompts, the shipped config and the pinned benchmark always can. Code on the request path (what
the loop, suite, canary and judge import) might, so it goes to both lanes, unless only comments or
docstrings changed. Code off that path goes to both when it changes something that can reach into
it. A file no rule knows goes to both: an unneeded canary costs cents, a skipped one merges an
unmeasured change.

The router reads text, so it can be wrong. `tripwire route --verify` runs the request fingerprint
as well and fails when that disagrees with a replay-only route.
"""

from __future__ import annotations

import ast
import posixpath
import tomllib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from fnmatch import fnmatch
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

type Lane = Literal["replay", "live", "both"]
type Reader = Callable[[str], str | None]  # a file's text, or None when it does not exist

CONFIGS = "data/tau/configs.toml"
SHIPPED = "baseline"
_AGENT_DIR = "agents/tau/"
_CLI = "src/tripwire/cli.py"
_PYPROJECT = "pyproject.toml"
# Where model calls start. Whatever these import, directly or not, is on the request path.
_ROOTS = (
    "agents/tau/loop.py",
    "src/tripwire/bench/suite.py",
    "src/tripwire/bench/canary.py",
    "src/tripwire/bench/tau_binding.py",
    "src/tripwire/judge/run.py",
)
# Off the request path, code reaches the model call by changing what another module holds.
_DYNAMIC_MODULES = ("importlib", "builtins", "ctypes")
_DYNAMIC_CALLS = frozenset({"setattr", "delattr", "exec", "eval", "__import__", "globals"})
_MUTATORS = frozenset(
    {"update", "pop", "clear", "append", "extend", "insert", "remove", "setdefault", "__setattr__"}
)
# pyproject tables that configure development tools, not the environment the agent runs in.
_TOOL_TABLES = ("ruff", "mypy", "pytest", "coverage")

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
    "src/tripwire/metrics/shift.py",
    "data/tau/subsets.json",
    "data/tau/tool_allowlist.json",
    "baselines/canary.json",
    "baselines/behaviour.json",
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
    # Results and receipts that scripts write; nothing on the request path reads them.
    "data/tau/evidence/*",
    "data/tau/build_spend.json",
    "data/tau/canary_eval.json",
    "data/tau/canary_baseline_registered.json",
    "data/tau/replay_stability.json",
    "data/tau/shift_eval.json",
    "data/tau/control_eval.json",
    "data/tau/safety_mutation_eval.json",
    "data/tau/router_eval.json",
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
    agent = entries.get(SHIPPED)
    source = entries.get((agent or {}).get("model_from"), {})
    return raw | {"agent": agent, "inherited_model": source.get("model")}


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _docstring_is_data(node: ast.AST) -> bool:
    """A model class's docstring is sent to the model as its JSON schema's description."""
    if not isinstance(node, ast.ClassDef):
        return False
    bases = [ast.unparse(b) for b in node.bases]
    return any(not b.endswith(("Error", "Exception", "Protocol")) for b in bases)


def _strip_docstrings(tree: ast.Module) -> None:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and not _docstring_is_data(node)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            del node.body[0]


def _code(source: str | None) -> str | None:
    """The parsed code without the docstrings nothing reads. Comments and layout are gone."""
    if source is None:
        return None
    tree = _parse(source)
    if tree is None:
        return source
    if "__doc__" not in source and "getdoc" not in source:
        _strip_docstrings(tree)
    return ast.dump(tree)


def _runtime_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Every node that can execute: `if TYPE_CHECKING:` bodies cannot."""
    yield node
    if isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING"):
        children: list[ast.AST] = list(node.orelse)
    else:
        children = list(ast.iter_child_nodes(node))
    for child in children:
        yield from _runtime_nodes(child)


def _imported(node: ast.AST, path: str) -> list[str]:
    """The dotted names one import statement may load."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = node.module or ""
    if node.level:
        package = path.removeprefix("src/").split("/")[: -node.level]
        base = ".".join([*package, *([base] if base else [])])
    return [base, *(f"{base}.{alias.name}" for alias in node.names)]


def _module_files(name: str) -> Iterator[str]:
    """Where a repo module and its parent packages would be. Nothing for third-party names."""
    parts = name.split(".")
    root = {"tripwire": "src/", "agents": ""}.get(parts[0])
    if root is None:
        return
    for end in range(1, len(parts) + 1):
        stem = root + "/".join(parts[:end])
        yield f"{stem}.py"
        yield f"{stem}/__init__.py"


def _request_path(before: Reader, after: Reader) -> frozenset[str]:
    """The repo modules the model-calling code loads, on either side of the change."""
    found: set[str] = set()
    for read in (before, after):
        seen: set[str] = set()
        queue = list(_ROOTS)
        while queue:
            path = queue.pop()
            if path in seen:
                continue
            seen.add(path)
            source = read(path)
            if source is None:
                continue
            found.add(path)
            tree = _parse(source)
            for node in _runtime_nodes(tree) if tree else ():
                for name in _imported(node, path):
                    queue.extend(_module_files(name))
    return frozenset(found)


def _root_name(node: ast.expr) -> str | None:
    """`a` for `a.b[c].d`, `vars(a)[c]` and `getattr(a, c).d`."""
    while True:
        match node:
            case ast.Attribute(value=inner) | ast.Subscript(value=inner):
                node = inner
            case ast.Call(func=ast.Name(id="vars" | "getattr"), args=[inner, *_]):
                node = inner
            case _:
                return node.id if isinstance(node, ast.Name) else None


def _imported_names(tree: ast.Module) -> set[str]:
    """Names an import binds, and the names that are then assigned from them."""
    names = {
        (alias.asname or alias.name).split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assigns = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)]
    while True:
        more = {
            target.id
            for node in assigns
            if _root_name(node.value) in names
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        if more <= names:
            return names
        names |= more


def _is_reach(node: ast.AST, path: str, imported: set[str]) -> bool:  # noqa: PLR0911 - one return per rule
    """Whether a statement can change behaviour outside its own module."""
    match node:
        case ast.Import() | ast.ImportFrom():
            return any(n.split(".")[0] in _DYNAMIC_MODULES for n in _imported(node, path))
        case ast.Call(func=ast.Name(id=name)):
            return name in _DYNAMIC_CALLS
        case ast.Call(func=ast.Attribute(value=owner, attr=method)):
            return method in _MUTATORS and _root_name(owner) in imported
        case (
            ast.Attribute(ctx=ast.Store() | ast.Del()) | ast.Subscript(ctx=ast.Store() | ast.Del())
        ):
            return _root_name(node) in imported
        case _:
            return False


def _reaches(source: str | None, path: str) -> Counter[str] | None:
    """The statements that reach out of a module, or None when it cannot be read as code."""
    tree = _parse(source or "")
    if tree is None:
        return None
    imported = _imported_names(tree)
    return Counter(ast.dump(n) for n in _runtime_nodes(tree) if _is_reach(n, path, imported))


def _defined(node: ast.stmt) -> list[str] | None:  # noqa: PLR0911 - one return per shape
    """The names a top-level statement only binds, or None when running it does more."""
    match node:
        case ast.FunctionDef(name=name, decorator_list=decorators):
            # Typer registration only records a command; any other decorator may do anything.
            used = [ast.unparse(d) for d in decorators]
            if all(d.startswith("app.command(") and "canary" not in d for d in used):
                return [name]
            return None
        case ast.ClassDef(name=name, decorator_list=[]):
            return [name]
        case ast.Import(names=aliases) | ast.ImportFrom(names=aliases):
            return [(a.asname or a.name).split(".")[0] for a in aliases]
        case ast.Assign(targets=targets) if all(isinstance(t, ast.Name) for t in targets):
            return [t.id for t in targets if isinstance(t, ast.Name)]
        case ast.AnnAssign(target=ast.Name(id=name)):
            return [name]
        case _:
            return None


def _canary_slice(source: str | None) -> str | None:
    """The part of the CLI that `tripwire canary` runs: the command, what it names, and whatever
    runs on import. Other commands never execute."""
    tree = _parse(source) if source is not None else None
    if tree is None:
        return source
    if not any(isinstance(n, ast.FunctionDef) and n.name == "canary" for n in tree.body):
        return ""  # no canary command, so nothing here can launch one
    kept: list[ast.stmt] = []
    pending = list(tree.body)
    needed = {"canary"}
    while True:
        now = [n for n in pending if (d := _defined(n)) is None or needed.intersection(d)]
        if not now:
            return _code(ast.unparse(ast.Module(body=kept, type_ignores=[])))
        kept = sorted(kept + now, key=lambda n: n.lineno)
        pending = [n for n in pending if n not in now]
        needed |= {x.id for n in now for x in ast.walk(n) if isinstance(x, ast.Name)}


def _runtime_project(source: str | None) -> dict[str, Any] | None:
    try:
        raw = tomllib.loads(source) if source is not None else None
    except tomllib.TOMLDecodeError:
        return None
    if raw is None:
        return None
    tool = {k: v for k, v in raw.get("tool", {}).items() if k not in _TOOL_TABLES}
    return raw | {"tool": tool}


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
        names.add(posixpath.normpath(_AGENT_DIR + str(agent.get("prompt_file", "prompt.md"))))
    return names


def _unchanged(path: str, before: Reader, after: Reader) -> bool:
    return path.endswith(".py") and _code(before(path)) == _code(after(path))


def _both(path: str, reason: str) -> FileRoute:
    return FileRoute(path=path, lane="both", reason=reason)


def _replay(path: str, reason: str) -> FileRoute:
    return FileRoute(path=path, lane="replay", reason=reason)


def _route_code(path: str, before: Reader, after: Reader) -> FileRoute:
    if _unchanged(path, before, after):
        return _replay(path, "comments or docstrings only")
    if path == _PYPROJECT:
        old = _runtime_project(before(path))
        if old is not None and old == _runtime_project(after(path)):
            return _replay(path, "development tool settings only")
    return _both(path, "code or pins around the model call")


def _route_model_input(path: str, before: Reader, after: Reader) -> FileRoute | None:  # noqa: PLR0911 - one return per rule
    """Config, prompts and benchmark pins: what the model is sent, directly."""
    if path == CONFIGS:
        return _route_config(before, after)
    if path in _shipped_prompts(before, after):
        return FileRoute(path=path, lane="live", reason="the shipped agent's prompt")
    if fnmatch(path, f"{_AGENT_DIR}*.md") and not path.endswith("README.md"):
        return _replay(path, "a prompt the shipped agent does not use")
    if _match(path, _LIVE):
        return FileRoute(path=path, lane="live", reason="the benchmark's policy, tools or tasks")
    return None


def _route_gate(path: str, before: Reader, after: Reader) -> FileRoute | None:
    if not _match(path, _GATE_LIVE + _GATE_REPLAY):
        return None
    live = _match(path, _GATE_LIVE) and not _unchanged(path, before, after)
    reason = "the gate's own rules or evidence: needs a human review"
    return FileRoute(path=path, lane="both" if live else "replay", reason=reason, gate_rule=True)


def _route_off_path(path: str, before: Reader, after: Reader) -> FileRoute:
    if path.startswith(("src/", "agents/")) and path.endswith(".py"):
        old, new = _reaches(before(path), path), _reaches(after(path), path)
        if old is None or new is None or old != new:
            return _both(path, "can reach into the model call from outside the request path")
    if _match(path, _REPLAY):
        return _replay(path, "cannot reach the model call")
    return _both(path, "no rule knows this file")


def _route_file(path: str, before: Reader, after: Reader, request: frozenset[str]) -> FileRoute:  # noqa: PLR0911 - one return per rule
    found = _route_model_input(path, before, after) or _route_gate(path, before, after)
    if found is not None:
        return found
    if path == _CLI:
        if _canary_slice(before(path)) == _canary_slice(after(path)):
            return _replay(path, "nothing `tripwire canary` runs changed")
        return _both(path, "the code that launches the canary")
    if path in request or _match(path, _BOTH):
        return _route_code(path, before, after)
    packages = {posixpath.dirname(p) for p in request}
    if posixpath.dirname(path) in packages and not path.endswith((".py", "README.md")):
        return _both(path, "a data file beside code on the request path")
    return _route_off_path(path, before, after)


def route(paths: list[str], before: Reader, after: Reader) -> Route:
    before, after = cache(before), cache(after)  # one read per file per side
    request = _request_path(before, after)
    files = [_route_file(path, before, after, request) for path in sorted(set(paths))]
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

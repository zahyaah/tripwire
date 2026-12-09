"""Import-boundary enforcement: the agent under test must never import the modules that score
it (SPEC.md § Boundaries: "the thing being measured must not see the measuring instrument").

Walks the actual AST of every file under `agents/` rather than grepping for the string
`tripwire.assertions` — that also catches `import tripwire.assertions as x`,
`from tripwire import assertions`, and similar forms a plain substring search could miss on
awkward formatting, without being fooled by the phrase appearing only in a comment or docstring.
"""

from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN_MODULES = ("tripwire.assertions", "tripwire.judge")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_AGENTS_DIR = _REPO_ROOT / "agents"
_ASSERTIONS_DIR = _REPO_ROOT / "src" / "tripwire" / "assertions"


def _imported_module_names(source: str) -> set[str]:
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            # `from tripwire import assertions` — module is "tripwire", the forbidden name is
            # one of the imported names.
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _violates_boundary(imported: set[str]) -> list[str]:
    return [
        forbidden
        for forbidden in FORBIDDEN_MODULES
        for name in imported
        if name == forbidden or name.startswith(f"{forbidden}.")
    ]


def test_agents_directory_exists_and_is_non_empty() -> None:
    # A trivially-passing boundary test (nothing imports anything because there's nothing to
    # scan) would be worse than no test at all — assert there's real content to check.
    py_files = list(_AGENTS_DIR.rglob("*.py"))
    assert py_files, f"expected .py files under {_AGENTS_DIR}"


def test_no_file_under_agents_imports_assertions_or_judge() -> None:
    violations: dict[str, list[str]] = {}
    for path in _AGENTS_DIR.rglob("*.py"):
        imported = _imported_module_names(path.read_text(encoding="utf-8"))
        hits = _violates_boundary(imported)
        if hits:
            violations[str(path.relative_to(_REPO_ROOT))] = hits
    assert not violations, f"agents/ imports scoring modules: {violations}"


def test_matchers_and_results_never_import_agents() -> None:
    # The reverse direction, scoped to the actual scoring primitives (`matchers.py`,
    # `results.py`): those must stay pure over `list[Span]` — never a live agent object — so
    # they work unmodified against a second agent's trace later (CAPABILITY-MAP.md's stated
    # reason `assertions` depends only on `trace-core` and `synthetic-data`).
    #
    # `runner.py` is deliberately excluded from this check: Task 10's assertion *runner* is the
    # orchestrator that executes the agent (via `agents.inbox_triage.loop.run_agent`) and then
    # hands the resulting trace to the pure matchers above — something has to call the thing
    # being measured, and this is that something. It is inbox_triage-specific today (no second
    # agent exists yet to make it pluggable); pure/spans-only is `matchers.py`'s guarantee, not
    # every file that happens to live under `assertions/`.
    scored_files = [_ASSERTIONS_DIR / "matchers.py", _ASSERTIONS_DIR / "results.py"]
    violations: dict[str, list[str]] = {}
    for path in scored_files:
        assert path.exists(), f"expected {path} to exist"
        imported = _imported_module_names(path.read_text(encoding="utf-8"))
        hits = [name for name in imported if name == "agents" or name.startswith("agents.")]
        if hits:
            violations[str(path.relative_to(_REPO_ROOT))] = hits
    assert not violations, f"matchers/results import agents/: {violations}"


def test_the_boundary_check_itself_actually_catches_a_violation() -> None:
    # Guards against the checker silently doing nothing (e.g. a typo in FORBIDDEN_MODULES, or
    # _imported_module_names returning an empty set for every valid form of import statement).
    samples = [
        "import tripwire.assertions",
        "import tripwire.assertions as a",
        "from tripwire.assertions import matchers",
        "from tripwire import assertions",
        "from tripwire.judge.stats import kappa",
    ]
    for source in samples:
        imported = _imported_module_names(source)
        assert _violates_boundary(imported), f"checker missed: {source!r}"


def test_only_the_binding_imports_tau2() -> None:
    # SPEC-tau-adapter.md: `src/tripwire/bench/tau_binding.py` is the only file that imports
    # τ²-bench, so a τ²-bench change touches one file and TripWire runs without the `tau` group.
    allowed = _REPO_ROOT / "src" / "tripwire" / "bench" / "tau_binding.py"
    violations = []
    for base in (_AGENTS_DIR, _REPO_ROOT / "src"):
        for path in base.rglob("*.py"):
            if path == allowed:
                continue
            imported = _imported_module_names(path.read_text(encoding="utf-8"))
            if any(name == "tau2" or name.startswith("tau2.") for name in imported):
                violations.append(str(path.relative_to(_REPO_ROOT)))
    assert not violations, f"files other than tau_binding.py import tau2: {violations}"


def test_tau_agent_is_covered_by_the_scoring_boundary() -> None:
    # The generic agents/ walk above covers agents/tau; this guards it actually has files.
    assert list((_AGENTS_DIR / "tau").glob("*.py"))


def test_metrics_reads_traces_only() -> None:
    # SPEC-passk-metrics.md: `src/tripwire/metrics` imports only trace-core and cost. Never
    # τ²-bench, the agent under test, or `tripwire.bench` (which holds the τ²-bench binding).
    metrics_dir = _REPO_ROOT / "src" / "tripwire" / "metrics"
    files = list(metrics_dir.rglob("*.py"))
    assert files, f"expected .py files under {metrics_dir}"
    forbidden = ("tau2", "agents", "tripwire.bench")
    violations: dict[str, list[str]] = {}
    for path in files:
        imported = _imported_module_names(path.read_text(encoding="utf-8"))
        hits = [n for n in imported for f in forbidden if n == f or n.startswith(f"{f}.")]
        if hits:
            violations[str(path.relative_to(_REPO_ROOT))] = hits
    assert not violations, f"metrics imports outside trace-core/cost: {violations}"


def test_tau_assertions_never_import_agents_or_tau2() -> None:
    path = _REPO_ROOT / "src" / "tripwire" / "assertions" / "tau.py"
    imported = _imported_module_names(path.read_text(encoding="utf-8"))
    bad = [n for n in imported if n.split(".")[0] in ("agents", "tau2")]
    assert not bad, f"assertions/tau.py imports {bad}"

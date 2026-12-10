"""Import boundaries (ADR-0004), checked on the real AST rather than by string search, so
`import x as y` and `from tripwire import judge` are caught and comments are not.

- The agent under test never imports what scores it.
- Scoring code never imports the agent or τ²-bench.
- Only the binding imports τ²-bench.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SRC = _REPO / "src" / "tripwire"
_BINDING = _SRC / "bench" / "tau_binding.py"

# (files checked, forbidden module prefixes)
RULES: list[tuple[str, list[Path], tuple[str, ...]]] = [
    (
        "agent never sees its scorers",
        sorted((_REPO / "agents").rglob("*.py")),
        ("tripwire.assertions", "tripwire.judge", "tripwire.metrics", "tripwire.report"),
    ),
    (
        "scoring reads traces only",
        sorted(
            p
            for d in ("assertions", "metrics", "judge", "report")
            for p in (_SRC / d).rglob("*.py")
        ),
        ("agents", "tau2", "tripwire.bench.suite", "tripwire.bench.tau_binding"),
    ),
    (
        "only the binding imports tau2",
        sorted(
            p for p in [*_SRC.rglob("*.py"), *(_REPO / "agents").rglob("*.py")] if p != _BINDING
        ),
        ("tau2",),
    ),
]


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _violations(files: list[Path], forbidden: tuple[str, ...]) -> dict[str, list[str]]:
    found = {
        str(path.relative_to(_REPO)): sorted(
            name
            for name in _imports(path)
            for f in forbidden
            if name == f or name.startswith(f"{f}.")
        )
        for path in files
    }
    return {path: names for path, names in found.items() if names}


@pytest.mark.parametrize(("rule", "files", "forbidden"), RULES, ids=[r[0] for r in RULES])
def test_boundary(rule: str, files: list[Path], forbidden: tuple[str, ...]) -> None:
    assert files, f"{rule}: no files to check"
    assert _violations(files, forbidden) == {}, rule


def test_the_checker_sees_every_import_form(tmp_path: Path) -> None:
    path = tmp_path / "m.py"
    path.write_text("import tau2.x as y\nfrom tripwire import judge\n", encoding="utf-8")
    assert {"tau2.x", "tripwire.judge"} <= _imports(path)

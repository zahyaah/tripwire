"""The request-hash fallback: what it catches when the text rules are wrong."""

from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from importlib.util import find_spec
from pathlib import Path

import pytest
from typer.testing import CliRunner

if find_spec("tau2") is None:  # importing it here would fix its data directory too early
    pytest.skip("needs the tau dependency group", allow_module_level=True)

import tripwire.cli
import tripwire.router
from scripts import eval_router
from tripwire.bench.fingerprint import fingerprint
from tripwire.bench.suite import load_configs
from tripwire.bench.tau_binding import TauBenchDomain

_REPO = Path(__file__).resolve().parents[2]


def test_the_hash_moves_for_a_change_the_router_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one miss the text rules had: a patch to the SDK from a file they called harmless. The
    two rules that now catch it are switched off, so only the hash is left."""
    patch = ("src/tripwire/core/store.py", "", eval_router.SDK_PATCH)
    base = tmp_path / "base"
    for name in ("src", "agents", "data"):
        ignore = shutil.ignore_patterns("__pycache__", "upstream")
        shutil.copytree(_REPO / name, base / name, ignore=ignore)
    base_hash = eval_router.probe(base)
    assert base_hash is not None
    assert eval_router.score_edit(patch, base, base_hash, tmp_path).routed.live

    monkeypatch.setattr(tripwire.router, "_ROOTS", ())
    monkeypatch.setattr(tripwire.router, "_reaches", lambda source, path: Counter())
    missed = eval_router.score_edit(patch, base, base_hash, tmp_path)
    assert missed.routed.lane == "replay"
    assert missed.hash_moved
    assert missed.guard_fails


def test_the_guard_sees_a_disguised_patch_in_a_module_only_the_canary_loads(
    tmp_path: Path,
) -> None:
    """The router reads text and cannot follow these. The guard runs them."""
    base = tmp_path / "base"
    for name in ("src", "agents", "data"):
        ignore = shutil.ignore_patterns("__pycache__", "upstream")
        shutil.copytree(_REPO / name, base / name, ignore=ignore)
    base_hash = eval_router.probe(base)
    assert base_hash is not None
    for edit in eval_router.DISGUISED:
        found = eval_router.score_edit(edit, base, base_hash, tmp_path)
        assert found.routed.lane == "replay", found.name
        assert found.guard_fails, found.name


@pytest.mark.parametrize(("recorded", "code"), [("same", 0), ("moved", 1)])
def test_route_verify_fails_a_replay_route_whose_requests_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: str, code: int
) -> None:
    configs = tmp_path / "data" / "tau" / "configs.toml"
    configs.parent.mkdir(parents=True)
    shutil.copy(_REPO / "data" / "tau" / "configs.toml", configs)
    domains = {name: TauBenchDomain(name) for name in ("retail", "airline")}
    now = fingerprint("baseline", load_configs(configs), domains)
    (tmp_path / "baselines").mkdir()
    (tmp_path / "baselines" / "request.sha256").write_text(now if recorded == "same" else "0" * 64)

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    (tmp_path / "README.md").write_text("Words only.\n")
    git("add", "-A")
    git("commit", "-qm", "head")

    # A stand-in for `_paths`, which would also load the checkout's .env.
    monkeypatch.setattr(tripwire.cli, "_paths", lambda: tripwire.cli.Paths(root=tmp_path))
    done = CliRunner().invoke(
        tripwire.cli.app, ["route", "--verify", "--base", "HEAD~1", "--head", "HEAD"]
    )
    assert done.exit_code == code, done.output
    assert ("MISROUTED" in done.output) == bool(code)

"""CLI smoke tests: every command is listed and runs as the installed console script."""

from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from tripwire.cli import app

_REPO = Path(__file__).resolve().parents[2]
COMMANDS = [
    "run",
    "quota",
    "metrics",
    "assertions",
    "gate",
    "label-queue",
    "label",
    "judge",
    "calibrate",
    "site",
    "demos",
]


def test_help_lists_every_command() -> None:
    output = CliRunner().invoke(app, ["tau", "--help"], terminal_width=200).output
    assert all(command in output for command in COMMANDS)


def test_installed_console_script_runs() -> None:
    result = subprocess.run(
        ["uv", "run", "--project", str(_REPO), "tripwire", "tau", "gate", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--max-pass4-drop" in result.stdout


def test_run_rejects_an_invalid_mode() -> None:
    result = CliRunner().invoke(app, ["tau", "run", "--mode", "nope"])
    assert result.exit_code == 1
    assert "--mode must be" in result.output


def test_installed_run_command_can_import_the_agent(tmp_path: Path) -> None:
    # `agents/` is not in the wheel: the CLI must put the repo root on sys.path before a command
    # imports it. pytest's own pythonpath hides this, so run the real console script elsewhere.
    result = subprocess.run(
        ["uv", "run", "--project", str(_REPO), "tripwire", "tau", "run", "--mode", "nope"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert "ModuleNotFoundError" not in result.stderr, result.stderr
    assert "--mode must be" in result.stderr

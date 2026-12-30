"""The recording script makes paid calls, so it must not start without a cap, and must stop when
`tripwire run` refuses. Every outside command is stubbed; that `tripwire run` itself sends nothing
when it refuses is tested on a mock transport in test_offpeak.py."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "tau_daily_record.sh"

pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")

_STOPPED = "stopped: 2 transient errors in a row, last: APIConnectionError. Run it later."
_EARLY = "stopped: spend cap $1.00. Run the same command later."


_CAP = ("--max-spend", "0.10")


def _run(
    tmp_path: Path, *outputs: str, args: tuple[str, ...] = _CAP, exit_code: int = 0
) -> tuple[int, list[str], str]:
    """Run a copy of the script; return its exit code, each `uv` command line, and its log."""
    scripts = tmp_path / "repo" / "scripts"
    scripts.mkdir(parents=True)
    calls = tmp_path / "calls"
    calls.touch()
    for index, text in enumerate(outputs, start=1):
        (tmp_path / f"out{index}").write_text(text + "\n", encoding="utf-8")
    stubs = {
        "uv": f"""
print -r -- "$*" >> {calls}
n=$(grep -c '' {calls})
[ -f {tmp_path}/out$n ] && cat {tmp_path}/out$n || echo 'remaining 0'
return {exit_code}""",
        "curl": f"echo curl >> {calls}",
        "caffeinate": "",
        "sleep": "",
    }
    # Shell functions, not stub programs: macOS checks each new program before its first run,
    # which cost about a second per stub.
    functions = "".join(f"{name}() {{\n{body or ':'}\n}}\n" for name, body in stubs.items())
    source = _SCRIPT.read_text(encoding="utf-8")
    (scripts / _SCRIPT.name).write_text(functions + source, encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    done = subprocess.run(
        ["zsh", "-f", str(scripts / _SCRIPT.name), *args], env=env, capture_output=True, check=False
    )
    log = "".join(p.read_text() for p in (tmp_path / "repo" / "runs" / "tau" / "logs").glob("*"))
    return done.returncode, calls.read_text().splitlines(), log


@pytest.mark.parametrize("args", [(), ("--max-spend",), ("--max-spend", ""), ("0.10",)])
def test_without_a_cap_it_runs_nothing(args: tuple[str, ...], tmp_path: Path) -> None:
    code, calls, _ = _run(tmp_path, args=args)
    assert (code, calls) == (2, [])


def test_every_step_carries_the_cap(tmp_path: Path) -> None:
    code, calls, _ = _run(tmp_path)
    assert code == 0
    assert len(calls) == 4
    assert all("--mode record --max-spend 0.10" in c for c in calls)


def test_a_refusal_such_as_peak_hours_stops_it_at_once(tmp_path: Path) -> None:
    code, calls, log = _run(tmp_path, "Peak hours: nothing was called.", exit_code=1)
    assert (code, len(calls)) == (1, 1)
    assert "Peak hours" in log


def test_retries_after_transient_errors(tmp_path: Path) -> None:
    _, calls, _ = _run(tmp_path, _STOPPED, _EARLY)
    assert len(calls) == 2


def test_gives_up_after_three_retries(tmp_path: Path) -> None:
    _, calls, log = _run(tmp_path, *[_STOPPED] * 10)
    assert len(calls) == 4
    assert "still failing" in log


def test_does_not_retry_at_the_cap(tmp_path: Path) -> None:
    _, calls, log = _run(tmp_path, _EARLY)
    assert len(calls) == 1
    assert "stopped early during" in log

"""The daily recording script, run with every outside command stubbed.

On 2026-12-13 it ran during a macOS background wake, before the network was up, hit two
connection errors and gave up for the day.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "tau_daily_record.sh"

pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")

_STOPPED = "stopped: 2 transient errors in a row, last: APIConnectionError. Run it later."
_QUOTA = "stopped: daily quota reached for openrouter/m. Run it after midnight."


def _run(tmp_path: Path, *, network_fails: int = 0, outputs: list[str]) -> tuple[list[str], str]:
    """Run a copy of the script; return the stubbed commands it called, in order, and its log."""
    scripts = tmp_path / "repo" / "scripts"
    scripts.mkdir(parents=True)
    calls = tmp_path / "calls"
    for index, text in enumerate(outputs, start=1):
        (tmp_path / f"out{index}").write_text(text + "\n", encoding="utf-8")
    stubs = {
        "curl": f"""
case "$*" in
  *api.deepseek.com*)
    echo net >> {calls}
    [ "$(grep -c '^net$' {calls})" -gt {network_fails} ] ;;
  */api/ps*) echo '{{"context_length":8192}}' ;;
esac""",
        "uv": f"""
echo record >> {calls}
n=$(grep -c '^record$' {calls})
[ -f {tmp_path}/out$n ] && cat {tmp_path}/out$n || echo 'remaining 0'""",
        "caffeinate": f"echo awake >> {calls}",
        "sleep": "",
        "launchctl": "",
        "open": "",
        "pkill": "",
    }
    # Shell functions, not stub programs: macOS checks each new program before its first run,
    # which cost about a second per stub.
    functions = "".join(f"{name}() {{\n{body or ':'}\n}}\n" for name, body in stubs.items())
    source = _SCRIPT.read_text(encoding="utf-8")
    (scripts / _SCRIPT.name).write_text(functions + source, encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    subprocess.run(
        ["zsh", "-f", str(scripts / _SCRIPT.name)], env=env, capture_output=True, check=False
    )
    log = "".join(p.read_text() for p in (tmp_path / "repo" / "runs" / "tau" / "logs").glob("*"))
    return calls.read_text().split(), log


def test_waits_for_the_network_and_stays_awake(tmp_path: Path) -> None:
    calls, _ = _run(tmp_path, network_fails=3, outputs=[_QUOTA])
    assert "awake" in calls
    assert calls.index("record") > [i for i, c in enumerate(calls) if c == "net"][3]


def test_records_nothing_when_the_network_never_comes(tmp_path: Path) -> None:
    calls, log = _run(tmp_path, network_fails=10_000, outputs=[_QUOTA])
    assert "record" not in calls
    assert "no network" in log


def test_retries_after_transient_errors(tmp_path: Path) -> None:
    calls, _ = _run(tmp_path, outputs=[_STOPPED, _QUOTA])
    assert calls.count("record") == 2


def test_gives_up_after_three_retries(tmp_path: Path) -> None:
    calls, log = _run(tmp_path, outputs=[_STOPPED] * 10)
    assert calls.count("record") == 4
    assert "still failing" in log


def test_does_not_retry_a_spent_quota(tmp_path: Path) -> None:
    calls, log = _run(tmp_path, outputs=[_QUOTA])
    assert calls.count("record") == 1
    assert "daily quota reached during" in log

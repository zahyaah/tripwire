"""No paid request in DeepSeek's peak hours, on any path that can spend: the evidence script, the CI
canary command and `tripwire run`. Every request goes to a mock transport that counts it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import httpx2
import openai
import pytest
from openai import OpenAI
from typer.testing import CliRunner

from scripts import collect_evidence
from tripwire import cli
from tripwire.bench import canary, quota, suite, tau_binding
from tripwire.bench.suite import ConfigError
from tripwire.cost.budget import PeakHours, SpendLedger, blocked, is_peak
from tripwire.llm.gateway import ModelRequest, _call_api

_IST = timezone(timedelta(hours=5, minutes=30))
# 2026-12-23 is a Wednesday. (IST time, may a call be sent)
_BOUNDARIES = [
    ("2026-12-23T06:19:59", True),
    ("2026-12-23T06:20:00", False),  # ten minutes before peak
    ("2026-12-23T06:30:00", False),
    ("2026-12-23T09:29:59", False),
    ("2026-12-23T09:30:00", True),
    ("2026-12-23T11:19:59", True),
    ("2026-12-23T11:20:00", False),
    ("2026-12-23T15:29:59", False),
    ("2026-12-23T15:30:00", True),
    ("2026-12-26T12:00:00", True),  # Saturday
    ("2026-12-27T08:00:00", True),  # Sunday
    ("2026-12-28T06:20:00", False),  # Monday
]
_PEAK = [at for at, allowed in _BOUNDARIES if not allowed]


def _ist(at: str) -> datetime:
    return datetime.fromisoformat(at).replace(tzinfo=_IST).astimezone(UTC)


class Network:
    def __init__(self) -> None:
        self.clients = 0
        self.requests: list[httpx.Request] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        message = {"role": "assistant", "content": "ok"}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
            },
        )


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Network:
    """Every client `make_client` builds, wherever it was imported, uses a counting transport."""
    seen = Network()

    def client(**kwargs: Any) -> openai.OpenAI:
        seen.clients += 1
        http = httpx.Client(transport=httpx.MockTransport(seen.answer))
        return openai.OpenAI(**kwargs, http_client=http)

    monkeypatch.setattr(quota, "OpenAI", client)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "stub")
    return seen


def _one_call(spend: SpendLedger) -> None:
    client = quota.make_client(quota.DEFAULT_PROVIDERS["deepseek"])
    request = ModelRequest(
        model="deepseek-flash", messages=[{"role": "user", "content": "hi"}], max_tokens=10
    )
    _call_api(client, request, spend)


def _clock(*times: str) -> Callable[[], datetime]:
    """Each reading takes the next time; the last one repeats."""
    left = [_ist(t) for t in times]
    return lambda: left.pop(0) if len(left) > 1 else left[0]


def test_the_blocked_hours_are_the_allowed_ist_windows_less_a_ten_minute_margin() -> None:
    at = datetime(2026, 12, 21, tzinfo=_IST)
    for _ in range(7 * 24 * 60):
        hm = (at.hour, at.minute)
        weekday = at.weekday() < 5
        peak = weekday and ((6, 30) <= hm < (9, 30) or (11, 30) <= hm < (15, 30))
        margin = weekday and ((6, 20) <= hm < (6, 30) or (11, 20) <= hm < (11, 30))
        assert is_peak(at) is peak, at
        assert blocked(at) is (peak or margin), at
        at += timedelta(minutes=1)


@pytest.mark.parametrize(("at", "allowed"), _BOUNDARIES)
def test_boundaries(at: str, allowed: bool) -> None:
    assert blocked(_ist(at)) is not allowed


@pytest.fixture
def script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The evidence script with its files in a scratch tree, so no real `.env` or ledger is used."""
    prior = tmp_path / "prior.json"
    prior.write_text('{"cap_micro_dollars": 5000000, "prior": []}')
    monkeypatch.setattr(collect_evidence, "PRIOR", prior)
    monkeypatch.setattr(collect_evidence, "ROOT", tmp_path)
    monkeypatch.setattr(collect_evidence, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(collect_evidence, "LEDGERS", tmp_path / "ledgers")
    monkeypatch.setattr(collect_evidence, "run_mode", lambda args, ledger, name: _one_call(ledger))
    return tmp_path


@pytest.mark.parametrize("mode", sorted(collect_evidence.SLICE_CAPS))
@pytest.mark.parametrize("at", _PEAK)
def test_the_evidence_script_at_peak_builds_no_client_and_sends_nothing(
    at: str, mode: str, script: Path, network: Network
) -> None:
    with pytest.raises(SystemExit, match="nothing was called"):
        collect_evidence.main(["--mode", mode, "--max-spend", "0.2"], clock=_clock(at))
    assert (network.clients, len(network.requests)) == (0, 0)
    assert not (script / "ledgers").exists()


def test_the_evidence_script_off_peak_does_send(script: Path, network: Network) -> None:
    (script / ".env").write_text("")
    collect_evidence.main(
        ["--mode", "unsafe", "--max-spend", "0.2"], clock=_clock("2026-12-23T09:30:00")
    )
    assert len(network.requests) == 1


def test_the_evidence_script_stops_sending_when_peak_arrives_mid_run(
    script: Path, network: Network
) -> None:
    (script / ".env").write_text("")
    with pytest.raises(PeakHours):
        collect_evidence.main(
            ["--mode", "unsafe", "--max-spend", "0.2"],
            clock=_clock("2026-12-23T11:00:00", "2026-12-23T11:20:00"),
        )
    assert network.requests == []


def _canary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *times: str) -> tuple[Any, list[str]]:
    """`tripwire canary` with the live run replaced by one call through the ledger it was given."""
    touched: list[str] = []

    def paths() -> cli.Paths:  # the real one also reads `.env`
        touched.append("paths")
        return cli.Paths(root=Path(__file__).resolve().parents[2])

    def run(**kwargs: Any) -> None:
        touched.append("run")
        try:
            _one_call(kwargs["ledger"])
        except PeakHours:
            touched.append("refused")
        raise ConfigError("stop after one call")

    monkeypatch.setattr(cli, "_now", _clock(*times))
    monkeypatch.setattr(cli, "_paths", paths)
    monkeypatch.setattr(cli, "_domains", dict)
    monkeypatch.setattr(canary, "run_canary", run)
    args = ["canary", "--ledger", str(tmp_path / "l.json"), "--out", str(tmp_path / "out")]
    return CliRunner().invoke(cli.app, args), touched


@pytest.mark.parametrize("at", _PEAK)
def test_the_canary_command_at_peak_builds_no_client_and_sends_nothing(
    at: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: Network
) -> None:
    result, touched = _canary(tmp_path, monkeypatch, at)
    assert result.exit_code == 1
    assert "Peak hours" in result.output and "nothing was called" in result.output
    assert touched == []
    assert (network.clients, len(network.requests)) == (0, 0)
    assert not (tmp_path / "l.json").exists()


def test_the_canary_command_off_peak_does_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: Network
) -> None:
    _, touched = _canary(tmp_path, monkeypatch, "2026-12-23T15:30:00")
    assert touched == ["paths", "run"]
    assert len(network.requests) == 1


def test_the_canary_ledger_refuses_when_peak_arrives_mid_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: Network
) -> None:
    _, touched = _canary(tmp_path, monkeypatch, "2026-12-23T06:00:00", "2026-12-23T06:20:00")
    assert touched == ["paths", "run", "refused"]
    assert network.requests == []


def _record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str, *args: str) -> Any:
    """`tripwire run --mode record` on the real configs, with the suite replaced by one call."""
    for name in ("data", "baselines"):
        (tmp_path / name).symlink_to(Path(__file__).resolve().parents[2] / name)

    def one_call(**kwargs: Any) -> None:
        _one_call(kwargs["spend"])
        raise ConfigError("stop after one call")

    monkeypatch.setattr(cli, "_now", _clock(at))
    monkeypatch.setattr(cli, "_paths", lambda: cli.Paths(root=tmp_path))  # no real `.env`
    monkeypatch.setattr(tau_binding, "TauBenchDomain", lambda name: name)
    monkeypatch.setattr(suite, "run_suite", one_call)
    return CliRunner().invoke(cli.app, ["run", "--mode", "record", *args])


_OFF_PEAK = "2026-12-23T15:30:00"


@pytest.mark.parametrize(
    ("at", "args", "why"),
    [
        (_OFF_PEAK, [], "pass --max-spend"),
        *((at, ["--max-spend", "0.1"], "Peak hours") for at in _PEAK),
    ],
)
def test_recording_without_a_cap_or_at_peak_builds_no_client_and_sends_nothing(
    at: str,
    args: list[str],
    why: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    network: Network,
) -> None:
    result = _record(tmp_path, monkeypatch, at, *args)
    assert result.exit_code == 1
    assert why in result.output
    assert (network.clients, len(network.requests)) == (0, 0)
    assert not (tmp_path / "runs").exists()


def test_recording_off_peak_with_a_cap_does_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: Network
) -> None:
    _record(tmp_path, monkeypatch, _OFF_PEAK, "--max-spend", "0.1")
    assert len(network.requests) == 1


@pytest.mark.parametrize("hour", [1, 3, 6, 9])
def test_gateway_sends_nothing_at_peak_whatever_the_ledger(
    hour: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run`, run_canary_eval.py and the judge use plain ledgers: the gateway refuses for them."""
    monkeypatch.setattr(
        "tripwire.llm.gateway._utc_now", lambda: datetime(2026, 12, 23, hour, 30, tzinfo=UTC)
    )
    sent: list[object] = []
    client = OpenAI(
        api_key="unused",
        base_url="https://api.deepseek.com",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(sent.append)),
    )
    request = ModelRequest(model="deepseek-flash", messages=[], max_tokens=1)
    for spend in (SpendLedger(tmp_path / "ledger.json", 1_000_000), None):
        with pytest.raises(PeakHours):
            _call_api(client, request, spend)
    assert sent == []

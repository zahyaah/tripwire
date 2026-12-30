"""One capped live episode that proves the money and key guards before any batch is run.

    PYTHONPATH=. uv run --group tau python scripts/live_probe.py

Live: retail/9 once, at most $0.10. Offline (no model call): the cap refusing a first call, and the
timeout against a local server that never answers. Writes data/tau/evidence/live_probe.json.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import openai
from openai import OpenAI
from openai.types.chat import ChatCompletion
from pydantic import BaseModel

from scripts.collect_evidence import LEDGERS, PRIOR, ROOT, TAU
from tripwire.bench.protocol import Domain
from tripwire.bench.quota import CALL_TIMEOUT_S, DEFAULT_PROVIDERS, ProviderConfig, make_client
from tripwire.bench.suite import EpisodeKey, SuiteOutcome, load_configs, run_suite
from tripwire.bench.tau_binding import TauBenchDomain
from tripwire.core.redact import redact
from tripwire.core.store import append_jsonl, load_trace
from tripwire.cost.budget import OffPeakLedger, SpendLedger, billed, build_time_spent, worst_case
from tripwire.llm.gateway import ModelRequest, _call_api, usage_from_completion

PROBE_CAP = 100_000
RUNS = ROOT / "runs" / "tau" / "live-probe"
REPORT = TAU / "evidence" / "live_probe.json"


class Note(BaseModel):
    text: str


def watched(ledger_path: Path, sent: list[dict[str, int]]) -> Callable[[ProviderConfig], OpenAI]:
    """A client that records, at the moment of each send, what the ledger file already holds."""

    def factory(provider: ProviderConfig) -> OpenAI:
        client = make_client(provider)
        send = client.chat.completions.create

        def create(**kwargs: Any) -> ChatCompletion:  # noqa: ANN401 - the SDK's own
            on_disk = (
                json.loads(ledger_path.read_text("utf-8"))["spent_micro_dollars"]
                if ledger_path.exists()
                else 0
            )
            settled = sum(c["micro_dollars"] for c in sent)
            call = {
                "reserved_on_disk": on_disk - settled,
                "least_possible_reservation": worst_case(kwargs["model"], 0, kwargs["max_tokens"]),
                "micro_dollars": 0,
            }
            sent.append(call)
            completion = cast("ChatCompletion", send(**kwargs))
            call["micro_dollars"] = billed(
                kwargs["model"], usage_from_completion(completion), peak=False
            )
            return completion

        client.chat.completions.create = create  # type: ignore[method-assign]
        return client

    return factory


def episode(
    directory: Path, ledger: SpendLedger, sent: list[dict[str, int]], at: Path
) -> SuiteOutcome:
    domain: Domain = "retail"
    return run_suite(
        episodes=[EpisodeKey(config="baseline", domain=domain, task_id="9", trial=1)],
        config_file=load_configs(TAU / "configs.toml"),
        domains={domain: TauBenchDomain(domain)},
        mode="record",
        runs_root=directory / "scored",
        cassette_dir=directory / "cassettes",
        client_factory=watched(at, sent),
        spend=ledger,
    )


def timeout_check(directory: Path) -> dict[str, object]:
    """The real call path against a server that accepts and never answers."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        url = f"http://127.0.0.1:{server.getsockname()[1]}"
        client = OpenAI(api_key="stub", base_url=url, max_retries=0, timeout=2)
        ledger = SpendLedger(directory / "timeout.ledger.json", PROBE_CAP)
        request = ModelRequest(
            model="deepseek-flash", messages=[{"role": "user", "content": "hi"}], max_tokens=10
        )
        started = datetime.now(UTC)
        try:
            _call_api(client, request, ledger)
            raised = None
        except openai.APITimeoutError as error:
            raised = type(error).__name__
    real = make_client(DEFAULT_PROVIDERS["deepseek"])
    return {
        "raised": raised,
        "seconds": round((datetime.now(UTC) - started).total_seconds(), 1),
        "reservation_kept_micro_dollars": ledger.spent,
        "live_client_timeout_s": real.timeout,
        "live_client_retries": real.max_retries,
        "passed": raised is not None
        and ledger.spent > 0
        and real.timeout == CALL_TIMEOUT_S
        and real.max_retries == 0,
    }


def leaks(paths: list[Path], key: str) -> list[str]:
    files = [f for p in paths for f in ([p] if p.is_file() else p.rglob("*")) if f.is_file()]
    return [str(f) for f in files if key.encode() in f.read_bytes()]


def main() -> None:
    for line in (ROOT / ".env").read_text("utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep:
            os.environ.setdefault(name.strip(), value.strip())
    key = os.environ["DEEPSEEK_API_KEY"]
    now = datetime.now(UTC)
    stamp = f"{now:%Y%m%dT%H%M%S}"
    directory = RUNS / stamp
    directory.mkdir(parents=True)
    cap = json.loads(PRIOR.read_text("utf-8"))["cap_micro_dollars"]
    used = sum(
        json.loads(p.read_text("utf-8"))["spent_micro_dollars"]
        for p in LEDGERS.glob("live_probe-*.json")
    )
    allowed = min(PROBE_CAP - used, cap - build_time_spent(PRIOR, LEDGERS))
    if allowed <= 0:
        sys.exit("no room left in the probe slice; nothing was called")

    # Fail closed: a cap too small for one call. Nothing may be sent.
    refused_sent: list[dict[str, int]] = []
    closed_at = directory / "closed.ledger.json"
    refused = episode(directory / "closed", OffPeakLedger(closed_at, 1), refused_sent, closed_at)

    timeout = timeout_check(directory)

    LEDGERS.mkdir(parents=True, exist_ok=True)
    ledger_at = LEDGERS / f"live_probe-{stamp}.json"
    ledger = OffPeakLedger(ledger_at, allowed, at_peak_price=False)
    sent: list[dict[str, int]] = []
    outcome = episode(directory / "live", ledger, sent, ledger_at)

    [trace] = (directory / "live").rglob("trace.jsonl")
    run, spans = load_trace(trace)
    calls = [s for s in spans if s.kind == "model_call"]
    tokens = {
        field: sum(getattr(c.usage, field) for c in calls)
        for field in (
            "prompt_tokens",
            "cached_prompt_tokens",
            "completion_tokens",
            "reasoning_tokens",
        )
    }
    from_trace = sum(billed(c.model, c.usage, peak=False) for c in calls)

    # Redaction: hand the writers the real key and read back what reached the disk.
    with tempfile.TemporaryDirectory() as scratch:
        bait = Path(scratch) / "bait.jsonl"
        append_jsonl(bait, Note(text=f"Authorization: Bearer {key}"))
        planted_removed = not leaks([bait], key) and key not in redact(f"error: {key}")

    checks: dict[str, dict[str, object]] = {
        "reservation_before_call": {
            "calls": len(sent),
            "smallest_reservation_at_send": min((c["reserved_on_disk"] for c in sent), default=0),
            "passed": bool(sent)
            and all(c["reserved_on_disk"] >= c["least_possible_reservation"] for c in sent),
        },
        "redaction": {
            "planted_key_removed": planted_removed,
            "files_holding_key": leaks([directory, ledger_at], key),
            "passed": planted_removed and not leaks([directory, ledger_at], key),
        },
        "timeout_offline": timeout,
        "fail_closed_offline": {
            "stopped_by": refused.stopped_by,
            "requests_sent": len(refused_sent),
            "passed": bool(refused.stopped_by) and not refused_sent,
        },
        "token_and_dollar_logging": {
            "model_calls": len(calls),
            **tokens,
            "micro_dollars_from_trace": from_trace,
            "micro_dollars_in_ledger": ledger.spent,
            "cap_micro_dollars": allowed,
            "passed": tokens["prompt_tokens"] > 0
            and from_trace == ledger.spent
            and ledger.spent <= allowed,
        },
    }
    report = {
        "at": now.isoformat(timespec="seconds"),
        "episode": "baseline retail/9 trial 1",
        "model": run.model,
        "finished": len(outcome.finished),
        "reward": run.reward,
        "stopped_by": outcome.stopped_by,
        "checks": checks,
        "passed": bool(outcome.finished) and all(bool(c["passed"]) for c in checks.values()),
    }
    text = redact(json.dumps(report, indent=1))
    REPORT.write_text(text + "\n", "utf-8")
    print(text)
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()

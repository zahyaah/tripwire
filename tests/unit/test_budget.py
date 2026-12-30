from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tripwire.core.records import TokenUsage
from tripwire.cost.budget import (
    BudgetExhausted,
    OffPeakLedger,
    PeakHours,
    SpendLedger,
    billed,
    build_time_spent,
    is_peak,
    worst_case,
)

FLASH = "deepseek-flash"
_USAGE = TokenUsage(prompt_tokens=10_000, completion_tokens=100, cached_prompt_tokens=9_000)


def test_the_bill_prices_cache_hits_apart_and_halves_off_peak() -> None:
    # 1,000 x $0.30 + 9,000 x $0.006 + 100 x $1.20, per million.
    assert billed(FLASH, _USAGE) == 300 + 54 + 120
    assert billed(FLASH, _USAGE, peak=False) == (300 + 54 + 120) / 2


def test_worst_case_is_never_below_the_bill_of_the_same_call() -> None:
    usage = TokenUsage(prompt_tokens=5_000, completion_tokens=2_000)
    assert worst_case(FLASH, 5_000, 2_000) >= billed(FLASH, usage)


def test_a_call_that_could_pass_the_cap_is_refused_before_it_is_sent(tmp_path: Path) -> None:
    one = worst_case(FLASH, 10_000, 1_000)
    ledger = SpendLedger(tmp_path / "l.json", one)
    reserved = ledger.reserve(FLASH, 10_000, 1_000)
    ledger.settle(reserved, FLASH, _USAGE)
    with pytest.raises(BudgetExhausted, match="spend cap"):
        ledger.reserve(FLASH, 10_000, 1_000)
    assert ledger.spent == billed(FLASH, _USAGE)
    assert ledger.calls == 1


def test_gemini_is_priced_refused_at_the_cap_and_never_halved(tmp_path: Path) -> None:
    model = "gemini-3.1-flash-lite"
    usage = TokenUsage(prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert billed(model, usage) == billed(model, usage, peak=False) == 1_750_000
    ledger = SpendLedger(tmp_path / "l.json", worst_case(model, 1_000, 100) - 1)
    with pytest.raises(BudgetExhausted, match="spend cap"):
        ledger.reserve(model, 1_000, 100)
    assert (ledger.spent, ledger.calls) == (0, 0)


def test_an_unpriced_model_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BudgetExhausted, match="no live price"):
        SpendLedger(tmp_path / "l.json", 10**9).reserve("mystery", 1, 1)


def test_a_failed_call_is_charged_its_full_reservation(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "l.json", 10**6)
    reserved = ledger.reserve(FLASH, 1_000, 1_000)
    ledger.settle(reserved, FLASH, None)
    assert ledger.spent == reserved


def test_spend_survives_a_restart_and_a_crash_mid_call_counts_in_full(tmp_path: Path) -> None:
    path = tmp_path / "l.json"
    reserved = SpendLedger(path, 10**6).reserve(FLASH, 1_000, 1_000)  # never settled
    assert SpendLedger(path, 10**6).spent == reserved
    assert json.loads(path.read_text())["spent_micro_dollars"] == reserved


def test_the_cap_holds_under_concurrent_calls(tmp_path: Path) -> None:
    cap = worst_case(FLASH, 10_000, 1_000) * 3
    ledger = SpendLedger(tmp_path / "l.json", cap)
    highest = []

    def spend() -> None:
        try:
            for _ in range(50):
                reserved = ledger.reserve(FLASH, 10_000, 1_000)
                highest.append(ledger.spent)
                ledger.settle(reserved, FLASH, _USAGE)
        except BudgetExhausted:
            pass

    threads = [threading.Thread(target=spend) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not any(t.is_alive() for t in threads)
    assert max(highest) <= cap and ledger.spent <= cap


def test_a_refusal_by_the_shared_ledger_releases_the_reservation(tmp_path: Path) -> None:
    parent = SpendLedger(tmp_path / "all.json", 1)
    child = SpendLedger(tmp_path / "one.json", 10**6, parent=parent)
    with pytest.raises(BudgetExhausted):
        child.reserve(FLASH, 1_000, 1_000)
    assert child.spent == 0


@pytest.mark.parametrize(
    ("at", "peak"),
    [
        ("2026-12-23T02:00", True),
        ("2026-12-23T05:00", False),
        ("2026-12-23T09:59", True),
        ("2026-12-23T10:00", False),
        ("2026-12-26T02:00", False),  # Saturday
    ],
)
def test_peak_hours(at: str, peak: bool) -> None:
    assert is_peak(datetime.fromisoformat(at).replace(tzinfo=UTC)) is peak


def test_the_build_ledger_refuses_peak_hours_and_the_minutes_before(tmp_path: Path) -> None:
    for at, allowed in (("02:00", False), ("00:55", False), ("05:00", True)):
        clock = datetime.fromisoformat(f"2026-12-23T{at}").replace(tzinfo=UTC)
        ledger = OffPeakLedger(tmp_path / f"{at}.json", 10**6, clock=lambda c=clock: c)
        if allowed:
            ledger.reserve(FLASH, 100, 100)
        else:
            with pytest.raises(PeakHours):
                ledger.reserve(FLASH, 100, 100)
            assert ledger.spent == 0


def test_build_spend_adds_prior_entries_and_every_ledger(tmp_path: Path) -> None:
    prior = tmp_path / "prior.json"
    prior.write_text('{"prior": [{"micro_dollars": 5}, {"micro_dollars": 7}]}')
    (tmp_path / "ledgers").mkdir()
    (tmp_path / "ledgers" / "a.json").write_text('{"spent_micro_dollars": 30}')
    assert build_time_spent(prior, tmp_path / "ledgers") == 42


@pytest.mark.parametrize(
    "text",
    ['{"spent_micro_dollars": -1000000, "calls": 1}', '{"calls": 1}', "not json"],
)
def test_a_ledger_that_cannot_be_trusted_stops_the_run(tmp_path: Path, text: str) -> None:
    path = tmp_path / "ledger.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(BudgetExhausted, match="not a valid spend ledger"):
        SpendLedger(path, 250_000)

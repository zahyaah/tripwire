"""The live lane's hard spend cap.

`SpendLedger` is asked before every API call. It reserves the most that call could cost (every
request byte counted as a token, the full `max_tokens` of output, at the provider's peak price) and
refuses the call if that could pass the cap. After the call it replaces the reservation with the
billed cost. So the cap cannot be passed by one large call at the end, only approached.

The reservation is written to disk before the call is sent. A process killed mid-call leaves the
full reservation counted as spent, so a restart can overcount but never undercount.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tripwire.core.records import TokenUsage

MICRO = 1_000_000
_PROMPT_OVERHEAD_TOKENS = 1_000  # chat-template tokens the request body does not show


class BudgetExhausted(Exception):  # noqa: N818 - a stop signal, not an error
    """The next call could pass the cap. The run is incomplete and must not be scored."""


class _LedgerFile(BaseModel):
    """What a ledger file must hold. A negative figure would raise the cap."""

    spent_micro_dollars: int = Field(ge=0)
    calls: int = Field(ge=0)


class LiveRate(BaseModel):
    """Peak list price, micro-dollars per million tokens."""

    model_config = ConfigDict(frozen=True)

    prompt_miss: int
    prompt_hit: int
    completion: int
    half_off_peak: bool = True  # DeepSeek only


# api-docs.deepseek.com/quick_start/pricing, read 2026-12-23. A model missing here cannot be used
# in the live lane at all: an unpriced model cannot be capped.
LIVE_RATES: dict[str, LiveRate] = {
    "deepseek-flash": LiveRate(prompt_miss=300_000, prompt_hit=6_000, completion=1_200_000),
    "deepseek-v4-pro": LiveRate(prompt_miss=1_320_000, prompt_hit=44_000, completion=3_960_000),
    # ai.google.dev/gemini-api/docs/pricing, read 2026-12-30: $0.25 in, $1.50 out, all day.
    # A cached token is charged in full here, though listed at $0.025: that can only overstate.
    "gemini-3.1-flash-lite": LiveRate(
        prompt_miss=250_000, prompt_hit=250_000, completion=1_500_000, half_off_peak=False
    ),
}
_PEAK_HOURS_UTC = (range(1, 4), range(6, 10))
_WEEKEND = 5


def is_peak(at: datetime) -> bool:
    """Weekdays 01:00-04:00 and 06:00-10:00 UTC. Chinese public holidays are off-peak at the
    provider and counted as peak here, which can only overstate the bill."""
    at = at.astimezone(UTC)
    return at.weekday() < _WEEKEND and any(at.hour in hours for hours in _PEAK_HOURS_UTC)


def _rate(model: str) -> LiveRate:
    try:
        return LIVE_RATES[model]
    except KeyError:
        raise BudgetExhausted(
            f"no live price for {model!r}, so its spend cannot be capped; add it to LIVE_RATES"
        ) from None


def _ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def worst_case(model: str, request_bytes: int, max_tokens: int) -> int:
    """An upper bound in micro-dollars: a token is at least one byte."""
    rate = _rate(model)
    prompt = request_bytes + _PROMPT_OVERHEAD_TOKENS
    return _ceil_div(prompt * rate.prompt_miss + max_tokens * rate.completion, MICRO)


def billed(model: str, usage: TokenUsage, *, peak: bool = True) -> int:
    rate = _rate(model)
    hit = min(usage.cached_prompt_tokens, usage.prompt_tokens)
    cost = (
        (usage.prompt_tokens - hit) * rate.prompt_miss
        + hit * rate.prompt_hit
        + (usage.completion_tokens + usage.reasoning_tokens) * rate.completion
    )
    return _ceil_div(cost, MICRO if peak or not rate.half_off_peak else 2 * MICRO)


class SpendLedger:
    """Thread-safe and persistent. `parent`, when given, must also have room for every call.

    `at_peak_price=True` (the per-PR cap) always bills the peak price, so the cap means the same
    at any hour. `False` bills the price in force when the call was made.
    """

    def __init__(
        self,
        path: Path,
        cap_micro_dollars: int,
        *,
        at_peak_price: bool = True,
        parent: SpendLedger | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.cap = cap_micro_dollars
        self._path = path
        self._at_peak_price = at_peak_price
        self._parent = parent
        self._clock = clock
        self._open = 0  # reserved by calls in flight in this process
        self._settled = 0
        self.calls = 0
        self._changed = threading.Condition()
        if path.exists():
            try:
                saved = _LedgerFile.model_validate_json(path.read_text(encoding="utf-8"))
            except ValidationError as exc:
                raise BudgetExhausted(
                    f"{path} is not a valid spend ledger, so the spend so far is unknown"
                ) from exc
            self._settled, self.calls = saved.spent_micro_dollars, saved.calls

    @property
    def spent(self) -> int:
        """Billed so far, plus everything still reserved."""
        return self._settled + self._open

    def reserve(self, model: str, request_bytes: int, max_tokens: int) -> int:
        """Reserve a call's worst case, or raise. Waits when only calls still in flight stand in
        the way: they may settle for far less than they reserved."""
        amount = worst_case(model, request_bytes, max_tokens)
        with self._changed:
            while self.spent + amount > self.cap:
                if self._open == 0:
                    raise BudgetExhausted(
                        f"spend cap ${self.cap / MICRO:.2f}: ${self._settled / MICRO:.4f} spent, "
                        f"and the next call could cost ${amount / MICRO:.4f}"
                    )
                self._changed.wait()
            self._open += amount
            self.calls += 1
            self._save()
        if self._parent is not None:
            try:
                self._parent.reserve(model, request_bytes, max_tokens)
            except BudgetExhausted:
                self._close(amount, 0)
                raise
        return amount

    def settle(self, reserved: int, model: str, usage: TokenUsage | None) -> None:
        """Replace a reservation with the bill. No usage (a failed call) keeps the full
        reservation: the provider may have charged for it."""
        peak = self._at_peak_price or is_peak(self._clock())
        self._close(reserved, reserved if usage is None else billed(model, usage, peak=peak))
        if self._parent is not None:
            self._parent.settle(reserved, model, usage)

    def _close(self, reserved: int, cost: int) -> None:
        with self._changed:
            self._open -= reserved
            self._settled += cost
            self._save()
            self._changed.notify_all()

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(f"{self._path.suffix}.tmp-{os.getpid()}")
        state = {
            "cap_micro_dollars": self.cap,
            "spent_micro_dollars": self.spent,
            "calls": self.calls,
        }
        tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
        tmp.replace(self._path)


_MARGIN = timedelta(minutes=10)  # a call sent just before peak must not finish inside it


def blocked(at: datetime) -> bool:
    """Peak, or close enough that a call sent now could finish inside it. No paid build or CI
    call may start then. In IST, weekdays: 06:20-09:30 and 11:20-15:30 (start included)."""
    return is_peak(at) or is_peak(at + _MARGIN)


def next_off_peak(at: datetime) -> datetime:
    """`at` if a call may be sent then, else a later time (to 5 minutes) when one may."""
    while blocked(at):
        at += timedelta(minutes=5)
    return at


class PeakHours(BudgetExhausted):
    """A build-time or CI run may not call the model now."""


class OffPeakLedger(SpendLedger):
    """For evidence runs and the CI canary: refuses every call in or just before peak hours."""

    def reserve(self, model: str, request_bytes: int, max_tokens: int) -> int:
        now = self._clock()
        if blocked(now):
            raise PeakHours(f"peak hours at {now.astimezone(UTC):%a %H:%M} UTC; run off-peak")
        return super().reserve(model, request_bytes, max_tokens)


def build_time_spent(prior: Path, ledgers: Path) -> int:
    """Micro-dollars spent building this project: the recorded prior spend plus every evidence
    ledger, finished or not."""
    entries = json.loads(prior.read_text(encoding="utf-8"))["prior"]
    return sum(int(e["micro_dollars"]) for e in entries) + sum(
        int(json.loads(p.read_text(encoding="utf-8"))["spent_micro_dollars"])
        for p in sorted(ledgers.glob("*.json"))
    )

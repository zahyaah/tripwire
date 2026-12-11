"""Daily quotas, pacing, persistence, and 429 retry (SPEC-tau-adapter.md § Providers)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2 as httpx
import openai
import pytest

from tripwire.bench.quota import (
    DEFAULT_PROVIDERS,
    DailyQuotaReached,
    MissingApiKeyError,
    ProviderConfig,
    QuotaTracker,
    call_with_rate_limit_retry,
    make_client,
)


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


_PROVIDERS = {
    "capped": ProviderConfig(
        name="openrouter", base_url="http://x", api_key_env="K", requests_per_day=3
    ),
    "paced": ProviderConfig(
        name="openrouter",
        base_url="http://x",
        api_key_env="K",
        requests_per_day=100,
        requests_per_minute=20,
    ),
    "pacific": ProviderConfig(
        name="gemini",
        base_url="http://x",
        api_key_env="K",
        requests_per_day=1,
        quota_timezone="America/Los_Angeles",
    ),
    "local": ProviderConfig(name="ollama", base_url="http://x", api_key_env=None),
}


def _tracker(tmp_path: Path, clock: _FakeClock) -> QuotaTracker:
    return QuotaTracker(tmp_path / "quota.json", _PROVIDERS, clock=clock, sleep=clock.sleep)


def test_call_past_the_daily_cap_raises_before_counting(tmp_path: Path) -> None:
    clock = _FakeClock(datetime(2026, 12, 8, 10, tzinfo=UTC))
    tracker = _tracker(tmp_path, clock)
    for _ in range(3):
        tracker.before_call("capped", "m")
    with pytest.raises(DailyQuotaReached) as info:
        tracker.before_call("capped", "m")
    assert tracker.used("capped", "m") == 3
    assert info.value.resets_at == datetime(2026, 12, 9, tzinfo=UTC)


def test_models_have_separate_counters(tmp_path: Path) -> None:
    clock = _FakeClock(datetime(2026, 12, 8, 10, tzinfo=UTC))
    tracker = _tracker(tmp_path, clock)
    for _ in range(3):
        tracker.before_call("capped", "a")
    tracker.before_call("capped", "b")
    assert tracker.remaining("capped", "b") == 2


def test_counters_survive_a_restart(tmp_path: Path) -> None:
    clock = _FakeClock(datetime(2026, 12, 8, 10, tzinfo=UTC))
    for _ in range(3):
        _tracker(tmp_path, clock).before_call("capped", "m")
    with pytest.raises(DailyQuotaReached):
        _tracker(tmp_path, clock).before_call("capped", "m")


def test_counter_resets_at_midnight_utc(tmp_path: Path) -> None:
    clock = _FakeClock(datetime(2026, 12, 8, 23, 59, tzinfo=UTC))
    tracker = _tracker(tmp_path, clock)
    for _ in range(3):
        tracker.before_call("capped", "m")
    clock.now = datetime(2026, 12, 9, 0, 1, tzinfo=UTC)
    tracker.before_call("capped", "m")
    assert tracker.used("capped", "m") == 1


def test_gemini_style_counter_resets_at_midnight_pacific_not_utc(tmp_path: Path) -> None:
    # 2026-12-08 07:30 UTC is still 2026-12-07 in Pacific time (UTC-8).
    clock = _FakeClock(datetime(2026, 12, 8, 7, 30, tzinfo=UTC))
    tracker = _tracker(tmp_path, clock)
    tracker.before_call("pacific", "m")
    clock.now = datetime(2026, 12, 8, 7, 59, tzinfo=UTC)  # 23:59 Pacific, same quota day
    with pytest.raises(DailyQuotaReached) as info:
        tracker.before_call("pacific", "m")
    assert info.value.resets_at == datetime(2026, 12, 8, 8, tzinfo=UTC)
    clock.now = datetime(2026, 12, 8, 8, 1, tzinfo=UTC)  # 00:01 Pacific, new day
    tracker.before_call("pacific", "m")


def test_pacing_holds_21_calls_to_at_least_one_minute(tmp_path: Path) -> None:
    start = datetime(2026, 12, 8, 10, tzinfo=UTC)
    clock = _FakeClock(start)
    tracker = _tracker(tmp_path, clock)
    for _ in range(21):
        tracker.before_call("paced", "m")
    assert clock.now - start >= timedelta(minutes=1)
    assert len(clock.slept) == 1


def test_provider_without_caps_is_never_refused_or_paced(tmp_path: Path) -> None:
    clock = _FakeClock(datetime(2026, 12, 8, 10, tzinfo=UTC))
    tracker = _tracker(tmp_path, clock)
    for _ in range(500):
        tracker.before_call("local", "m")
    assert tracker.remaining("local", "m") is None
    assert clock.slept == []


def test_unknown_provider_fails_at_wiring_time(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, _FakeClock(datetime(2026, 12, 8, tzinfo=UTC)))
    with pytest.raises(ValueError, match="unknown provider"):
        tracker.hook("nope", "m")


def _rate_limit_error() -> openai.RateLimitError:
    request = httpx.Request("POST", "http://x")
    return openai.RateLimitError("429", response=httpx.Response(429, request=request), body=None)


def test_429_is_retried_with_backoff_then_becomes_daily_quota_reached() -> None:
    attempts: list[int] = []
    slept: list[float] = []

    def always_429() -> str:
        attempts.append(1)
        raise _rate_limit_error()

    with pytest.raises(DailyQuotaReached):
        call_with_rate_limit_retry(always_429, provider="p", model="m", sleep=slept.append)
    assert len(attempts) == 4  # first try + 3 retries
    assert slept == [10.0, 20.0, 40.0]


def test_429_then_success_returns_the_result() -> None:
    results = iter([_rate_limit_error(), "ok"])

    def flaky() -> str:
        item = next(results)
        if isinstance(item, Exception):
            raise item
        return item

    assert call_with_rate_limit_retry(flaky, provider="p", model="m", sleep=lambda _: None) == "ok"


def test_make_client_needs_the_key_but_not_for_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(MissingApiKeyError, match="OPENROUTER_API_KEY"):
        make_client(DEFAULT_PROVIDERS["openrouter"])
    assert make_client(DEFAULT_PROVIDERS["ollama"]).base_url.host == "localhost"


def test_committed_free_tier_limits(tmp_path: Path) -> None:
    openrouter, gemini = DEFAULT_PROVIDERS["openrouter"], DEFAULT_PROVIDERS["gemini"]
    assert (openrouter.requests_per_day, openrouter.requests_per_minute) == (50, 20)
    assert (openrouter.quota_timezone, gemini.quota_timezone) == ("UTC", "America/Los_Angeles")
    assert gemini.requests_per_day == 20
    clock = _FakeClock(datetime(2026, 12, 8, 7, tzinfo=UTC))  # 23:00 Pacific on 12-07
    tracker = QuotaTracker(tmp_path / "q.json", DEFAULT_PROVIDERS, clock=clock, sleep=clock.sleep)
    for _ in range(20):
        tracker.before_call("gemini", "a")
    with pytest.raises(DailyQuotaReached) as info:
        tracker.before_call("gemini", "a")
    assert info.value.resets_at == datetime(2026, 12, 8, 8, tzinfo=UTC)  # Pacific midnight
    tracker.before_call("gemini", "b")  # per model: another model has its own 20
    assert tracker.resets_at("openrouter") == datetime(2026, 12, 9, tzinfo=UTC)


def test_clients_never_retry_behind_the_quota_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SDK retries twice by default; the provider counts those requests and quota.json would
    # not, so the count would drift low. 429 retry is ours, and counted.
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert make_client(DEFAULT_PROVIDERS["openrouter"]).max_retries == 0
    assert make_client(DEFAULT_PROVIDERS["ollama"]).max_retries == 0

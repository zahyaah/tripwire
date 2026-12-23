"""Free-tier providers and their daily request quotas.

TripWire spends nothing on model calls: every call uses a free tier (Gemini, OpenRouter) or a
local model (Ollama). Free tiers limit requests per day and per minute, so budget here is a count
of requests, not dollars. `QuotaTracker.before_call` runs right before each real API call (wired
through `ModelGateway(before_call=...)`, never on replay) and either waits for the per-minute
pace, raises `DailyQuotaReached` before a request that would pass the daily cap, or counts the
request. Counts persist to a JSON file so a restarted process never overspends a day's quota.
"""

from __future__ import annotations

import json
import os
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from zoneinfo import ZoneInfo

import openai
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field

from tripwire.cost.budget import BudgetExhausted

ProviderName = Literal["gemini", "openrouter", "deepseek"]


class ProviderConfig(BaseModel):
    """One OpenAI-compatible endpoint and its free-tier limits. Limits are config, not code: a
    changed free tier is a one-line edit here or in `data/tau/configs.toml`."""

    model_config = ConfigDict(frozen=True)

    name: ProviderName
    base_url: str
    api_key_env: str
    requests_per_day: int | None = Field(default=None, ge=1)  # per model; None = no daily cap
    requests_per_minute: int | None = Field(default=None, ge=1)  # None = no pacing
    quota_timezone: str = "UTC"  # the daily counter resets at midnight in this zone


# Sources (checked 2026-12-07): Gemini 20 requests/day per model, per project — ADR-0001, hit
# during recording on 2026-09-23; daily quotas reset at midnight Pacific (ai.google.dev rate-limit
# docs). OpenRouter `:free` models: 50 requests/day for accounts under $10 of lifetime credit
# purchases, 20 requests/minute; resets at midnight UTC (openrouter.ai/docs/api-reference/limits).
DEFAULT_PROVIDERS: Mapping[str, ProviderConfig] = MappingProxyType(
    {
        "gemini": ProviderConfig(
            name="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            api_key_env="GEMINI_API_KEY",
            requests_per_day=20,
            quota_timezone="America/Los_Angeles",
        ),
        "openrouter": ProviderConfig(
            name="openrouter",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            requests_per_day=50,
            requests_per_minute=20,
        ),
        # Paid, pay-as-you-go (the gateway refuses a call with no spend guard): no daily cap, no pacing (2,500 concurrent requests, no RPM limit).
        # Base URL and prices read from api-docs.deepseek.com on 2026-12-23.
        "deepseek": ProviderConfig(
            name="deepseek",
            base_url="https://api.deepseek.com",
            api_key_env="DEEPSEEK_API_KEY",
        ),
    }
)


class DailyQuotaReached(Exception):  # noqa: N818 - a stop signal, not an error
    """The next request would pass a provider-model's daily cap, or the provider kept answering
    429 after retries. Not an agent failure: an episode cut by this is discarded, never scored."""

    def __init__(self, provider: str, model: str, resets_at: datetime | None) -> None:
        self.provider = provider
        self.model = model
        self.resets_at = resets_at
        when = f"; resets at {resets_at.isoformat()}" if resets_at else ""
        super().__init__(f"daily quota reached for {provider}/{model}{when}")


# What ends an episode without scoring it: a daily quota, or a request that failed for reasons
# outside the agent (APITimeoutError is an APIConnectionError; InternalServerError is any 5xx).
TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    openai.APIConnectionError,
    openai.InternalServerError,
)
# Stops the whole suite, not one episode: nothing after it could run either.
HARD_STOPS: tuple[type[Exception], ...] = (DailyQuotaReached, BudgetExhausted)
EPISODE_STOPS: tuple[type[Exception], ...] = (*HARD_STOPS, *TRANSIENT_ERRORS)


class MissingApiKeyError(Exception):
    """A provider needs an API key and its environment variable is unset."""


CALL_TIMEOUT_S = 120.0  # the SDK default is 600: one hung call would outlast a CI job


def make_client(provider: ProviderConfig) -> OpenAI:
    """An `openai` client for the provider's OpenAI-compatible endpoint."""
    key = os.environ.get(provider.api_key_env)
    if not key:
        raise MissingApiKeyError(
            f"{provider.name} needs {provider.api_key_env} set (record/live modes only; "
            "replay needs no key)"
        )
    # No hidden SDK retries: the provider counts them and quota.json would not. 429 retry is
    # call_with_rate_limit_retry's, and every attempt passes the quota hook.
    return OpenAI(api_key=key, base_url=provider.base_url, max_retries=0, timeout=CALL_TIMEOUT_S)


class _Counter(BaseModel):
    day: str  # ISO date in the provider's quota timezone
    count: int = Field(ge=0)


class QuotaTracker:
    """Counts requests per provider-model per quota day, paces per-minute limits, and refuses a
    request that would pass the daily cap.

    `clock` and `sleep` are injectable so tests run on a fake clock.
    """

    def __init__(
        self,
        path: Path,
        providers: Mapping[str, ProviderConfig] = DEFAULT_PROVIDERS,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._path = path
        self._providers = providers
        self._clock = clock
        self._sleep = sleep
        self._recent: dict[str, deque[datetime]] = {}
        self._counters: dict[str, _Counter] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._counters = {k: _Counter.model_validate(v) for k, v in raw.items()}

    def _provider(self, name: str) -> ProviderConfig:
        try:
            return self._providers[name]
        except KeyError:
            raise ValueError(f"unknown provider {name!r}") from None

    def _quota_day(self, provider: ProviderConfig, now: datetime) -> str:
        return now.astimezone(ZoneInfo(provider.quota_timezone)).date().isoformat()

    def resets_at(self, provider_name: str) -> datetime | None:
        """The next midnight in the provider's quota timezone, or None if it has no daily cap."""
        provider = self._provider(provider_name)
        if provider.requests_per_day is None:
            return None
        local = self._clock().astimezone(ZoneInfo(provider.quota_timezone))
        next_midnight = (local + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return next_midnight.astimezone(UTC)

    def used(self, provider_name: str, model: str) -> int:
        provider = self._provider(provider_name)
        counter = self._counters.get(f"{provider_name}/{model}")
        if counter is None or counter.day != self._quota_day(provider, self._clock()):
            return 0
        return counter.count

    def remaining(self, provider_name: str, model: str) -> int | None:
        cap = self._provider(provider_name).requests_per_day
        return None if cap is None else max(cap - self.used(provider_name, model), 0)

    def before_call(self, provider_name: str, model: str) -> None:
        """Wait for the per-minute pace, refuse past the daily cap, then count the request.

        Counted before the request is sent, because a provider may count a failed attempt too
        (OpenRouter's limits page does not say it doesn't). Overcounting wastes a request;
        undercounting can lock the account out for the rest of the day.
        """
        provider = self._provider(provider_name)
        remaining = self.remaining(provider_name, model)
        if remaining == 0:
            raise DailyQuotaReached(provider_name, model, self.resets_at(provider_name))
        if provider.requests_per_minute is not None:
            self._pace(f"{provider_name}/{model}", provider.requests_per_minute)
        now = self._clock()
        key = f"{provider_name}/{model}"
        self._counters[key] = _Counter(
            day=self._quota_day(provider, now), count=self.used(provider_name, model) + 1
        )
        self._save()

    def hook(self, provider_name: str, model: str) -> Callable[[], None]:
        """A zero-argument callable for `ModelGateway(before_call=...)`."""
        self._provider(provider_name)  # fail at wiring time, not on the first call
        return lambda: self.before_call(provider_name, model)

    def _pace(self, key: str, per_minute: int) -> None:
        recent = self._recent.setdefault(key, deque())
        window = timedelta(minutes=1)
        while True:
            now = self._clock()
            while recent and now - recent[0] >= window:
                recent.popleft()
            if len(recent) < per_minute:
                recent.append(now)
                return
            self._sleep((recent[0] + window - now).total_seconds())

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(f"{self._path.suffix}.tmp-{os.getpid()}")
        tmp.write_text(
            json.dumps({k: v.model_dump() for k, v in sorted(self._counters.items())}, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self._path)


RETRY_DELAYS_S = (10.0, 20.0, 40.0)


def call_with_rate_limit_retry[T](
    fn: Callable[[], T],
    *,
    provider: str,
    model: str,
    resets_at: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call `fn`, retrying HTTP 429 after each delay in `RETRY_DELAYS_S`. A free tier that still
    refuses is treated as out of quota for the day: `DailyQuotaReached`, so the episode is
    discarded rather than scored. Each attempt passes the gateway's quota hook, so each counts."""
    for delay in RETRY_DELAYS_S:
        try:
            return fn()
        except openai.RateLimitError:
            sleep(delay)
    try:
        return fn()
    except openai.RateLimitError:
        raise DailyQuotaReached(provider, model, resets_at) from None

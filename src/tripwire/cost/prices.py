"""Price a model call from reported usage against a versioned price table.

Money is integer micro-dollars (1 micro-dollar = 1e-6 USD) end to end, never a float, so sums
never drift. Rates are stored as micro-dollars per million tokens, also an integer, so
`price_call` never introduces a floating-point rounding step of its own.

An *unknown* model raises (a silent zero would turn a real cost
regression into a passing build); a *known* free-tier/preview model is an explicit zero-price
row, which is a documented fact about that model, not a gap in the table.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tripwire.core.records import TokenUsage


class UnknownModelError(Exception):
    """`price_call` was asked to price a model with no entry in the table.

    Raised even when the caller "knows" the call must have cost something — an unpriced model is
    a gap in the table, not a signal to guess.
    """


class PriceEntry(BaseModel):
    """One priced (or explicitly free) model, as of a given date.

    `billable=False` marks a *known* free-tier/preview model — distinct
    from the model being absent from the table entirely, which is `UnknownModelError`.
    """

    model_config = ConfigDict(frozen=True)

    model: str
    as_of: date
    prompt_micro_dollars_per_million: int = Field(ge=0)
    completion_micro_dollars_per_million: int = Field(ge=0)
    billable: bool = True

    @model_validator(mode="after")
    def _free_rows_price_at_zero(self) -> PriceEntry:
        if not self.billable and (
            self.prompt_micro_dollars_per_million != 0
            or self.completion_micro_dollars_per_million != 0
        ):
            raise ValueError(
                f"{self.model}: billable=False but a nonzero rate is set — "
                "a free-tier row must price at exactly zero, not silently discount"
            )
        return self


# A MappingProxyType, not a plain dict: PriceEntry is frozen, but a bare module-level dict would
# still let any importer mutate the table itself (`PRICE_TABLE["x"] = ...`) and leak state across
# unrelated callers. The proxy makes that a TypeError instead of a silent global mutation.
#
# Provider swap #2 (2026-09-23): Anthropic -> NVIDIA -> Gemini. Model
# confirmed live via client.models.list() against the real API (not docs — the docs-listed
# "gemini-3-flash" 404'd; the real stable id is "gemini-3-flash-preview"). `billable=False` here is
# the user's own statement that their Google AI Studio key is on the free tier, not a fetched
# pricing page — same documented-assumption status the NVIDIA entry had, and just as much in
# need of reconfirming if the key's tier ever changes.
PRICE_TABLE: Mapping[str, PriceEntry] = MappingProxyType(
    {
        # DeepSeek Flash, off-peak rates (api-docs.deepseek.com, 2026-12-23): $0.15 per million
        # input tokens on a cache miss, $0.60 output. Cache hits ($0.003) and peak hours (double)
        # are not modelled, so this is a rough figure; the DeepSeek dashboard has the real bill.
        "deepseek-flash": PriceEntry(
            model="deepseek-flash",
            as_of=date(2026, 12, 23),
            prompt_micro_dollars_per_million=150_000,
            completion_micro_dollars_per_million=600_000,
        ),
        "deepseek-v4-pro": PriceEntry(
            model="deepseek-v4-pro",
            as_of=date(2026, 12, 23),
            prompt_micro_dollars_per_million=660_000,
            completion_micro_dollars_per_million=1_980_000,
        ),
        "gemini-3-flash-preview": PriceEntry(
            model="gemini-3-flash-preview",
            as_of=date(2026, 9, 23),
            prompt_micro_dollars_per_million=0,
            completion_micro_dollars_per_million=0,
            billable=False,
        ),
        "gemini-3.6-flash": PriceEntry(
            model="gemini-3.6-flash",
            as_of=date(2026, 9, 24),
            prompt_micro_dollars_per_million=0,
            completion_micro_dollars_per_million=0,
            billable=False,
        ),
        "gemini-3.1-flash-lite": PriceEntry(
            model="gemini-3.1-flash-lite",
            as_of=date(2026, 9, 24),
            prompt_micro_dollars_per_million=0,
            completion_micro_dollars_per_million=0,
            billable=False,
        ),
    }
)


def _round_half_up(numerator: int, denominator: int) -> int:
    """Integer division rounding half up. Never negative here: tokens and rates are both >= 0."""
    return (numerator + denominator // 2) // denominator


def price_call(
    model: str, usage: TokenUsage, *, table: Mapping[str, PriceEntry] | None = None
) -> int:
    """Price one model call in micro-dollars, rounding half-up once on the summed cost.

    Raises `UnknownModelError` for a model with no table entry. A known free-tier model
    (`billable=False`) returns 0 without raising — that is an explicit, documented fact about the
    entry, not a fallback.

    Prompt and completion cost are summed as exact numerators over a shared denominator *before*
    rounding, not rounded independently and then added: rounding each component down separately
    can only ever lose fractional micro-dollars, never gain them, which silently biases every
    multi-component price toward undercounting. Rounding the sum once removes that bias.
    """
    # `table if table is not None else PRICE_TABLE`, not `table or PRICE_TABLE`: an explicitly
    # passed empty table (`table={}`) is a real, distinct request — "price against nothing" — and
    # must raise UnknownModelError, not silently fall through to the production table because an
    # empty dict is falsy.
    active_table = table if table is not None else PRICE_TABLE
    entry = active_table.get(model)
    if entry is None:
        raise UnknownModelError(
            f"no price table entry for model {model!r} — add one to PRICE_TABLE "
            "before pricing calls to it"
        )
    # reasoning_tokens (TokenUsage's hidden-thinking-token gap, see records.py) is priced at the
    # completion rate: it is generation-side compute the same way visible completion tokens are,
    # just not itemized separately by the API. Zero for a provider that reports a total that
    # already equals prompt + completion, so this is a no-op everywhere except Gemini 3.
    billable_completion_tokens = usage.completion_tokens + usage.reasoning_tokens
    numerator = (
        usage.prompt_tokens * entry.prompt_micro_dollars_per_million
        + billable_completion_tokens * entry.completion_micro_dollars_per_million
    )
    return _round_half_up(numerator, 1_000_000)

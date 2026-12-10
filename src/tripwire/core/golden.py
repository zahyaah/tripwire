"""How one expected tool argument is checked (`tripwire.assertions.matchers`)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

MatcherKind = Literal["exact", "subset", "regex"]


class ArgMatcher(BaseModel):
    """`subset` is the default for free-text and nested arguments; `exact` and `regex` are
    opt-in per argument."""

    model_config = ConfigDict(extra="forbid")

    matcher: MatcherKind = "subset"
    value: Any

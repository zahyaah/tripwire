"""Run and span ids. Run ids sort by creation time, so a plain string sort is chronological."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime


def new_run_id() -> str:
    return f"run_{datetime.now(UTC):%Y%m%dT%H%M%S%f}-{secrets.token_hex(3)}"


def new_span_id() -> str:
    return f"sp_{secrets.token_hex(8)}"

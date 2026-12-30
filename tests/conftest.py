import os
from datetime import UTC, datetime

import pytest

# Typer colours help text under GitHub Actions, splitting flag names with escape codes. Set
# before typer is imported; subprocesses inherit it.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"


@pytest.fixture(autouse=True)
def _off_peak_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stubbed paid calls must not depend on the hour the tests run. A Saturday is off-peak."""
    monkeypatch.setattr("tripwire.llm.gateway._utc_now", lambda: datetime(2026, 12, 26, tzinfo=UTC))

"""The guards around keys and money."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tripwire.bench.quota import CALL_TIMEOUT_S, DEFAULT_PROVIDERS, ProviderName, make_client
from tripwire.core.redact import REDACTED, redact
from tripwire.core.store import append_jsonl
from tripwire.llm.gateway import GatewayError, ModelRequest, _call_api

_FAKE = "sk-test0123456789abcdefgh"


def test_a_key_value_and_anything_key_shaped_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "not-shaped-like-a-key-42")
    text = redact(f"a not-shaped-like-a-key-42 b {_FAKE} c Bearer abcdefghijklmnop")
    assert text == f"a {REDACTED} b {REDACTED} c Bearer {REDACTED}"
    assert redact("task-123 skirting risk-assessment") == "task-123 skirting risk-assessment"


def test_a_key_in_a_traced_value_never_reaches_disk(tmp_path: Path) -> None:
    from pydantic import BaseModel

    class Note(BaseModel):
        error: str

    append_jsonl(tmp_path / "n.jsonl", Note(error=f"401 for {_FAKE}"))
    assert _FAKE not in (tmp_path / "n.jsonl").read_text()


@pytest.mark.parametrize("provider", ["deepseek", "gemini"])
def test_a_paid_call_without_a_spend_guard_is_never_sent(provider: ProviderName) -> None:
    sent: list[Any] = []
    client: Any = SimpleNamespace(
        base_url=DEFAULT_PROVIDERS[provider].base_url,
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **k: sent.append(k))),
    )
    with pytest.raises(GatewayError, match="no spend reservation"):
        _call_api(client, ModelRequest(model="deepseek-flash", messages=[], max_tokens=1), None)
    assert sent == []


def test_every_client_has_a_call_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", _FAKE)
    assert make_client(DEFAULT_PROVIDERS["deepseek"]).timeout == CALL_TIMEOUT_S

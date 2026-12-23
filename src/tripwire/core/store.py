"""Append-only JSONL files: traces (`TraceWriter`, `load_trace`) and label/score stores.

A trace line is `{"record_type": "run" | "span", ...}`. The run record is written at the start and
again at the end; the reader keeps the last one. A crash leaves a readable prefix, so a truncated
final line is skipped with a warning rather than failing the whole file.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from types import TracebackType
from typing import Self

from pydantic import BaseModel, TypeAdapter, ValidationError

from tripwire.core.records import RunRecord, Span
from tripwire.core.redact import redact

_SPAN: TypeAdapter[Span] = TypeAdapter(Span)


class TraceError(Exception):
    """A trace file is unreadable: malformed mid-file, or no run record."""


class TraceWriter:
    """Flushes every line, so a crashed process still leaves a readable trace."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")

    def write_run(self, run: RunRecord) -> None:
        self._write({"record_type": "run", **run.model_dump(mode="json")})

    def append(self, span: Span) -> None:
        self._write({"record_type": "span", **span.model_dump(mode="json")})

    def _write(self, line: dict[str, object]) -> None:
        self._file.write(redact(json.dumps(line, separators=(",", ":"))) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()


def load_trace(path: Path) -> tuple[RunRecord, list[Span]]:
    run: RunRecord | None = None
    spans: list[Span] = []
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for number, line in enumerate(lines, start=1):
        try:
            body = json.loads(line)
            match body.pop("record_type", None):
                case "run":
                    run = RunRecord.model_validate(body)
                case "span":
                    spans.append(_SPAN.validate_python(body))
                case other:
                    raise TraceError(f"{path}:{number}: unknown record_type {other!r}")
        except (json.JSONDecodeError, ValidationError) as exc:
            if number < len(lines):
                raise TraceError(f"{path}:{number}: {exc}") from exc
            warnings.warn(f"{path}: skipped a truncated final line", stacklevel=2)
    if run is None:
        raise TraceError(f"{path}: no run record")
    return run, spans


def read_jsonl[T: BaseModel](path: Path, model: type[T]) -> list[T]:
    """Every line of an append-only JSONL file; a missing file is empty."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [model.model_validate_json(line) for line in lines if line.strip()]


def append_jsonl(path: Path, item: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(redact(item.model_dump_json()) + "\n")

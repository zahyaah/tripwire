"""Strip API keys from anything about to be written to disk or printed.

Two nets: the exact values of the key variables in this process, and anything shaped like a key.
"""

from __future__ import annotations

import os
import re

_KEY_VARIABLES = ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
_KEY_SHAPE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{30,})|(?<=Bearer )\S{12,}")
_MIN_LENGTH = 8  # a shorter "key" is a stub, and replacing it would mangle ordinary text
REDACTED = "[REDACTED]"


def redact(text: str) -> str:
    for variable in _KEY_VARIABLES:
        value = os.environ.get(variable, "")
        if len(value) >= _MIN_LENGTH:
            text = text.replace(value, REDACTED)
    return _KEY_SHAPE.sub(REDACTED, text)

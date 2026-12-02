"""Keep API keys and other secrets out of everything the replay tool writes.

Two layers:
- header-like keys (Authorization, api_key, ...) are replaced by "[REDACTED]"
  wherever they appear in a saved request;
- every file is scanned before it is written, and the write is refused if a
  secret-looking string (sk-ant-..., sk-or-..., a bearer token, or the value
  of a secret environment variable) is still in it.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Mapping, Optional

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"^(authorization|proxy-authorization|x-api-key|api[-_]?key|cookie|set-cookie"
    r"|openai-organization|openai-project|x-goog-api-key)$",
    re.IGNORECASE,
)

SECRET_PATTERNS = (
    ("an Anthropic-style key (sk-ant-...)", re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}")),
    ("an OpenRouter-style key (sk-or-...)", re.compile(r"sk-or-[A-Za-z0-9_\-]{6,}")),
    ("an OpenAI project key (sk-proj-...)", re.compile(r"sk-proj-[A-Za-z0-9_\-]{6,}")),
    ("an API key (sk-...)", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("a bearer token", re.compile(r"\bBearer\s+(?=[A-Za-z0-9._~+/\-]*\d)[A-Za-z0-9._~+/\-]{20,}")),
    ("an AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)

_SECRET_ENV_NAME = re.compile(r"(key|token|secret|password|passwd)", re.IGNORECASE)
_MIN_LITERAL = 12


def redact_sensitive_keys(value):
    """Return a copy of ``value`` with header-like keys replaced by REDACTED."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.match(key) and item is not None:
                out[key] = REDACTED
            else:
                out[key] = redact_sensitive_keys(item)
        return out
    if isinstance(value, list):
        return [redact_sensitive_keys(item) for item in value]
    return value


class SecretScanner:
    """Finds secret-looking strings without ever echoing them."""

    def __init__(self, literals: Iterable[str] = ()):
        found = {s for s in literals if isinstance(s, str) and len(s) >= _MIN_LITERAL}
        self._literals = sorted(found, key=len, reverse=True)

    @classmethod
    def from_environ(cls, environ: Optional[Mapping[str, str]] = None, extra: Iterable[str] = ()):
        environ = os.environ if environ is None else environ
        values = [v for k, v in environ.items() if _SECRET_ENV_NAME.search(k)]
        return cls(list(values) + list(extra))

    def find(self, text: str) -> Optional[str]:
        """Describe the first secret-looking string in ``text``, or return None."""
        for literal in self._literals:
            position = text.find(literal)
            if position >= 0:
                return f"the value of a secret environment variable (at character {position})"
        for label, pattern in SECRET_PATTERNS:
            match = pattern.search(text)
            if match:
                return f"{label} (at character {match.start()})"
        return None

    def mask(self, text: str) -> str:
        """Replace every secret-looking string in ``text`` by REDACTED."""
        for literal in self._literals:
            text = text.replace(literal, REDACTED)
        for _, pattern in SECRET_PATTERNS:
            text = pattern.sub(REDACTED, text)
        return text

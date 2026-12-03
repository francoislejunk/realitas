"""Room for the AI's thinking, and the private thinking log (cards #389, #390, #392).

The AI returns two separate parts for every request: its private thinking
(message.reasoning_content) and the real answer (message.content). Both share
one max_tokens limit, so thinking could use the whole limit and leave the
answer cut off or empty.

openrouter_config.create_client() wraps every client so that each request:
- gets the caller's own max_tokens plus THINKING_ROOM[AI_THINKING] tokens;
- sends reasoning_effort only when AI_THINKING is set (unset = model default);
- writes one entry to the private log, logs/ai_thinking/<YYYY-MM-DD>.jsonl;
- hands the app only the answer: the thinking is removed from the message.

This module only holds the helpers. The wrapper itself lives in
openrouter_config.py, because the replay tool skips that file when it names the
caller of a model call (replay/calls.py, WRAPPER_FILES).

Each entry also holds the request messages sent to the AI and duration_s, the
wall-clock seconds around the request (card #394: Frank's private box on the
web page shows both). Every string is masked with the replay tool's
SecretScanner before it is written, so the API key never reaches the log.
The log is never printed, and a failed write is ignored. Importing this module
reads no clock and writes no file.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

# The values AI_THINKING may take (openrouter_config.py). None sends nothing.
THINKING_LEVELS = (None, "off", "low", "high", "max")

# Extra tokens added on top of each caller's own max_tokens. The 4000 for the
# model default (low) comes from the recorded market walk: the longest thinking
# was 11,000-14,000 characters, about 2,100-2,700 tokens. high and max are
# estimates; the log shows how much is really used. Billing is per token used.
THINKING_ROOM = {None: 4000, "low": 4000, "high": 8000, "max": 16000, "off": 0}

REPO_ROOT = Path(__file__).resolve().parent
LOG_DIR = REPO_ROOT / "logs" / "ai_thinking"

# Frames skipped when naming the caller: the wrapper and these helpers.
HELPER_FILES = ("openrouter_config.py", "ai_thinking.py")
THINKING_FIELDS = ("reasoning_content", "reasoning")
_SITE_MARKERS = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)

_write_lock = threading.Lock()


def check_setting(setting) -> None:
    """Refuse any AI_THINKING value the provider does not know."""
    if setting not in THINKING_LEVELS:
        raise ValueError(
            f"AI_THINKING is {setting!r} in openrouter_config.py; "
            "use None (model default), 'off', 'low', 'high' or 'max'"
        )


def _is_omitted(value) -> bool:
    return value is None or type(value).__name__ in ("NotGiven", "Omit")


def shape_request(kwargs: dict, setting) -> Tuple[dict, dict]:
    """Return the request to send and what was changed (for the log)."""
    check_setting(setting)
    shaped = dict(kwargs)
    asked = shaped.get("max_tokens")
    if _is_omitted(asked):
        asked = None  # no limit of its own: the provider default applies, as before
    else:
        shaped["max_tokens"] = asked + THINKING_ROOM[setting]
    if setting is not None:
        shaped["reasoning_effort"] = setting
    return shaped, {
        "answer_limit": asked,
        "limit_sent": shaped["max_tokens"] if asked is not None else None,
        "reasoning_effort_sent": setting,
    }


def find_caller() -> str:
    """Name the repository line that asked for the model call."""
    root = os.path.join(str(REPO_ROOT), "")
    frame = sys._getframe(1)
    while frame is not None:
        filename = os.path.realpath(frame.f_code.co_filename)
        inside = filename.startswith(root) and not any(m in filename for m in _SITE_MARKERS)
        helper = os.path.dirname(filename) == str(REPO_ROOT) and os.path.basename(filename) in HELPER_FILES
        if inside and not helper:
            relative = os.path.relpath(filename, str(REPO_ROOT)).replace(os.sep, "/")
            return f"{relative}:{frame.f_lineno} in {frame.f_code.co_name}"
        frame = frame.f_back
    return "<unknown>"


def _message(response):
    choices = getattr(response, "choices", None) or []
    return getattr(choices[0], "message", None) if choices else None


def _thinking_of(message) -> Optional[str]:
    for name in THINKING_FIELDS:
        text = getattr(message, name, None)
        if text:
            return text
    return None


def strip_thinking(response) -> None:
    """Remove the thinking from every message, so app code only sees the answer."""
    for choice in getattr(response, "choices", None) or []:
        message = getattr(choice, "message", None)
        for name in THINKING_FIELDS:
            if getattr(message, name, None) is not None:
                try:
                    setattr(message, name, None)
                except Exception:
                    pass


def _utc(seconds) -> str:
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain(value):
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return value


def _plain_deep(value):
    """JSON-ready copy of the request messages; anything unknown becomes its text."""
    value = _plain(value)
    if isinstance(value, dict):
        return {str(key): _plain_deep(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_deep(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def clock() -> float:
    """Wall-clock seconds for duration_s.

    Inside a run of the replay tool the simulation's clock is pinned, and every
    reading made from repository code would move it on and shift what the
    simulation sees. The tool keeps the real perf_counter for its own timing;
    that one is used here, so the pinned clock is never read.
    """
    pins = sys.modules.get("replay.pins")
    real = getattr(pins, "real_perf_counter", None)
    return (real or time.perf_counter)()


def run_mode() -> str:
    """'record', 'replay' or 'live' inside a run of the replay tool (python3 -m replay), else 'normal'.

    Read from the replay tool's hook on openai's create(), which holds the Door and
    its mode; a replayed entry repeats the recorded answer, it is not a new one.
    """
    calls = sys.modules.get("replay.calls")
    if calls is None:
        return "normal"
    try:
        hook = calls.door_class().create
    except Exception:
        return "normal"
    for cell in getattr(hook, "__closure__", None) or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if isinstance(value, calls.Door):
            return value.mode
    return "normal"


def log_call(caller: str, request: dict, sent: dict, setting, *, response=None, error=None,
             seconds: Optional[float] = None) -> None:
    """Append one entry for this request to the private log. Never raises, never prints.

    ``seconds`` is the wall-clock time the request took (see clock()); None when unknown.
    """
    try:
        created = getattr(response, "created", None)
        # The provider's own time stamp: in a pinned replay run the clock is not read at all.
        moment = created if isinstance(created, (int, float)) and created > 0 else time.time()
        message = _message(response)
        choices = getattr(response, "choices", None) or []
        entry = {
            "time": _utc(moment),
            "run_mode": run_mode(),
            "pid": os.getpid(),
            "caller": caller,
            "model": request.get("model"),
            "thinking_setting": setting,
            "reasoning_effort_sent": sent.get("reasoning_effort_sent"),
            "answer_limit": sent.get("answer_limit"),
            "limit_sent": sent.get("limit_sent"),
            "finish_reason": getattr(choices[0], "finish_reason", None) if choices else None,
            "usage": _plain(getattr(response, "usage", None)),
            "thinking": _thinking_of(message),
            "answer": getattr(message, "content", None),
            "error": f"{type(error).__name__}: {error}" if error is not None else None,
            "request": {"messages": _plain_deep(request.get("messages"))},
            "duration_s": round(seconds, 3) if isinstance(seconds, (int, float)) else None,
        }
        write_entry(entry)
    except Exception:
        pass


def _masked(value, scanner):
    if isinstance(value, str):
        return scanner.mask(value)
    if isinstance(value, dict):
        return {key: _masked(item, scanner) for key, item in value.items()}
    if isinstance(value, list):
        return [_masked(item, scanner) for item in value]
    return value


def write_entry(entry: dict) -> None:
    """Mask secrets, then append the entry to logs/ai_thinking/<day>.jsonl. Failures are ignored."""
    try:
        from replay.redact import SecretScanner  # no scanner, no entry: a secret is never risked

        line = json.dumps(_masked(entry, SecretScanner.from_environ(os.environ)), ensure_ascii=False, default=str)
        day = str(entry.get("time") or "")[:10] or "undated"
        with _write_lock:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_DIR / f"{day}.jsonl", "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:
        pass

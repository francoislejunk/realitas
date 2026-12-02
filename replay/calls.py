"""The single model-call door: every chat completion in the process passes through here.

All Realitas clients are ``openai.OpenAI`` instances (built in openrouter_config.py),
and every call site ends in ``client.chat.completions.create``. Wrapping
``Completions.create`` once therefore sees every model call, whether it is made
directly, through ``robust_llm_call`` or through ``retry_with_backoff``.

RECORD: call the real API, save request + full response, hand the answer back.
REPLAY: compare the request with the recording; serve the recorded answer, or
stop the process at once (os._exit) so no retry loop can swallow the mismatch.
LIVE: like RECORD, but every call is also timed and reported to the live log
(replay/live.py), and a failed or retried call is measured, not rejected.
"""
from __future__ import annotations

import functools
import importlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from . import EXIT_EXTRA_CALL, EXIT_MISMATCH, EXIT_MISSING_CALL, EXIT_SECRET, EXIT_SETUP
from .pins import transport_window
from .redact import SecretScanner, redact_sensitive_keys
from .store import Normalizer, dumps_line

# Where openai keeps the chat-completions resource (newer releases first).
DOOR_MODULES = ("openai.resources.chat.completions.completions", "openai.resources.chat.completions")
DOOR_CLASS = "Completions"

# Keyword arguments that only steer the HTTP request; saved, but not compared.
TRANSPORT_KEYS = ("timeout", "extra_headers", "extra_query")
# Errors a call may be recorded as raising (the caller's own code was wrong; no HTTP request).
RECORDABLE_RAISES = {"builtins.TypeError": TypeError, "builtins.ValueError": ValueError}
# Frames skipped when naming the caller: the retry helpers all live here.
WRAPPER_FILES = ("openrouter_config.py",)
_SITE_MARKERS = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)


def format_caller(caller: Optional[dict]) -> str:
    if not caller:
        return "<unknown>"
    return f"{caller.get('file')}:{caller.get('line')} in {caller.get('function')}"


class CallerFinder:
    """Names the repository line that asked for a model call."""

    def __init__(self, repo_root, own_dir):
        self._repo_root = os.path.realpath(str(repo_root))
        self._repo = tuple({os.path.join(str(repo_root), ""), os.path.join(self._repo_root, "")})
        self._repo_dirs = {str(repo_root), self._repo_root}
        self._own_dirs = {str(own_dir), os.path.realpath(str(own_dir))}

    def _is_caller(self, filename: str) -> bool:
        if not filename.startswith(self._repo) or any(m in filename for m in _SITE_MARKERS):
            return False
        directory = os.path.dirname(filename)
        if directory in self._own_dirs:
            return False
        return not (directory in self._repo_dirs and os.path.basename(filename) in WRAPPER_FILES)

    def find(self) -> dict:
        frame = sys._getframe(1)
        while frame is not None:
            filename = frame.f_code.co_filename
            if self._is_caller(filename):
                relative = os.path.relpath(os.path.realpath(filename), self._repo_root)
                return {"file": relative.replace(os.sep, "/"), "line": frame.f_lineno,
                        "function": frame.f_code.co_name}
            frame = frame.f_back
        return {"file": "<unknown>", "line": 0, "function": "<unknown>"}


def _json_default(obj):
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=repr)
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).decode("utf-8", "replace")
    try:
        return list(obj)
    except TypeError:
        return repr(obj)


def _plain(value):
    return json.loads(json.dumps(value, default=_json_default, ensure_ascii=False))


def _is_omitted(value) -> bool:
    return type(value).__name__ in ("NotGiven", "Omit")


def capture_request(kwargs: dict, normalizer: Normalizer) -> Tuple[dict, dict]:
    """Split create() keyword arguments into the compared request and transport-only settings."""
    params, transport = {}, {}
    for key in sorted(kwargs):
        if key in ("model", "messages"):
            continue
        value = kwargs[key]
        if _is_omitted(value):
            continue
        (transport if key in TRANSPORT_KEYS else params)[key] = value
    request = {"model": kwargs.get("model"), "messages": kwargs.get("messages"), "params": params}
    request = normalizer.value(redact_sensitive_keys(_plain(request)))
    transport = normalizer.value(redact_sensitive_keys(_plain(transport)))
    return request, transport


def first_difference(recorded: dict, live: dict) -> Optional[Tuple[str, str]]:
    """Return (field path, explanation) of the first difference, checking model, messages, params."""
    for key in ("model", "messages", "params"):
        found = _diff(recorded.get(key), live.get(key), key)
        if found:
            return found
    return None


def _short(value) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _window(text: str, index: int) -> str:
    return text[max(0, index - 30):index + 50]


def _diff(a, b, path: str) -> Optional[Tuple[str, str]]:
    if isinstance(a, bool) or isinstance(b, bool):
        if type(a) is type(b) and a == b:
            return None
        return path, f"recorded {_short(a)}, live {_short(b)}"
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return None if a == b else (path, f"recorded {a!r}, live {b!r}")
    if type(a) is not type(b):
        return path, f"recorded {type(a).__name__} {_short(a)}, live {type(b).__name__} {_short(b)}"
    if isinstance(a, dict):
        for key in sorted(set(a) | set(b), key=str):
            sub = f"{path}.{key}"
            if key not in a:
                return sub, "present in the live request but not in the recording"
            if key not in b:
                return sub, "present in the recording but missing from the live request"
            found = _diff(a[key], b[key], sub)
            if found:
                return found
        return None
    if isinstance(a, list):
        for index in range(min(len(a), len(b))):
            found = _diff(a[index], b[index], f"{path}[{index}]")
            if found:
                return found
        if len(a) != len(b):
            return path, f"recorded {len(a)} items, live {len(b)} items"
        return None
    if isinstance(a, str):
        if a == b:
            return None
        index = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        return path, (f"first difference at character {index}: "
                      f"recorded {_window(a, index)!r}, live {_window(b, index)!r}")
    return None if a == b else (path, f"recorded {_short(a)}, live {_short(b)}")


def door_class():
    """The openai class whose create() every chat completion goes through."""
    for name in DOOR_MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        found = getattr(module, DOOR_CLASS, None)
        if isinstance(found, type) and hasattr(found, "create"):
            return found
    raise ImportError("cannot find openai's chat Completions class; is the openai package installed?")


def _base_url(resource) -> Optional[str]:
    """The provider address of the client that made the call."""
    url = getattr(getattr(resource, "_client", None), "base_url", None)
    return str(url).rstrip("/") if url is not None else None


def _answer_text(dump: dict):
    try:
        return dump["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None


class Door:
    """Records or replays model calls. ``fatal(code, message)`` must not return."""

    def __init__(self, *, mode: str, callers: CallerFinder, normalizer: Normalizer,
                 scanner: SecretScanner, pins, fatal: Callable[[int, str], None],
                 calls_path: Optional[Path] = None, recorded: Optional[List[dict]] = None, live=None):
        if mode not in ("record", "replay", "live") or (mode == "live") != (live is not None):
            raise ValueError(mode)
        self.mode = mode
        self.live = live
        self.callers = callers
        self.normalizer = normalizer
        self.scanner = scanner
        self.pins = pins
        self.fatal = fatal
        self.calls_path = Path(calls_path) if calls_path else None
        self.recorded = list(recorded or [])
        self.count = 0
        self.failed: List[int] = []
        self.pin_drift: Optional[dict] = None
        self._completion_type = None
        self._local = threading.local()

    def install(self) -> None:
        target = door_class()
        original = target.create
        door = self

        @functools.wraps(original)
        def create(resource, *args, **kwargs):
            return door.handle(resource, original, args, kwargs)

        target.create = create
        from openai.types.chat import ChatCompletion

        self._completion_type = ChatCompletion
        if self.mode in ("record", "live"):
            self._hook_retries()
            self._hook_http_attempts()
            if self.calls_path is not None:
                self.calls_path.write_text("", encoding="utf-8")

    def _hook_retries(self) -> None:
        """openai retries some failures by itself (status 408/409/429/5xx, timeouts,
        connection errors). The simulation never sees those retries, but a recording
        made through one is not a clean call, so every retry marks the call failed.

        Covers the known layouts: _should_retry() decides on a status code (all
        1.x-3.x releases); the retry itself goes through _sleep_for_retry()
        (newer 1.x, 2.x, 3.x) or _retry_request() (older 1.x)."""
        base = importlib.import_module("openai._base_client")
        client = getattr(base, "SyncAPIClient", None)
        if client is None:
            raise ImportError("openai._base_client.SyncAPIClient not found; cannot watch openai's retries")
        door = self
        hooked = []

        def watch(name: str, reason: str, only_when_true: bool, is_retry: bool = False):
            original = getattr(client, name, None)
            if original is None:
                return

            @functools.wraps(original)
            def watched(*args, **kwargs):
                result = original(*args, **kwargs)
                if result or not only_when_true:
                    door._note_retry(reason, is_retry=is_retry)
                return result

            setattr(client, name, watched)
            hooked.append(name)

        watch("_should_retry", "openai judged the response retryable", only_when_true=True)
        watch("_sleep_for_retry", "openai retried the request", only_when_true=False, is_retry=True)
        watch("_retry_request", "openai retried the request", only_when_true=False, is_retry=True)
        if not any(name in hooked for name in ("_sleep_for_retry", "_retry_request")):
            raise ImportError("this openai version has no known retry method; cannot record safely")

    def _hook_http_attempts(self) -> None:
        """Count how often a call reaches openai's HTTP layer (SyncAPIClient.request,
        or _request in layouts without it). A call that raises before any attempt
        failed inside the caller's own code, not at the provider."""
        base = importlib.import_module("openai._base_client")
        client = getattr(base, "SyncAPIClient", None)
        name = next((n for n in ("request", "_request") if client is not None and hasattr(client, n)), None)
        if name is None:
            raise ImportError("openai._base_client.SyncAPIClient has neither request() nor _request(); "
                              "cannot tell local errors from provider errors")
        original = getattr(client, name)
        door = self

        @functools.wraps(original)
        def counted(*args, **kwargs):
            if getattr(door._local, "active", False):
                door._local.attempts = getattr(door._local, "attempts", 0) + 1
            return original(*args, **kwargs)

        setattr(client, name, counted)

    def _note_retry(self, reason: str, is_retry: bool = False) -> None:
        if not getattr(self._local, "active", False):
            return
        if is_retry:  # counted for the live timing; newer openai retries inside one request() call
            self._local.retries = getattr(self._local, "retries", 0) + 1
        if not getattr(self._local, "retried", None):
            self._local.retried = reason

    def handle(self, resource, original, args, kwargs):
        caller = self.callers.find()
        number = self.count + 1
        if kwargs.get("stream"):
            self.fatal(EXIT_SETUP, f"STOPPED at call #{number} ({format_caller(caller)}): "
                                   "streamed answers are not supported by the replay tool")
        if "messages" in kwargs and not isinstance(kwargs["messages"], (list, tuple)):
            kwargs = dict(kwargs)
            kwargs["messages"] = list(kwargs["messages"])
        request, transport = capture_request(kwargs, self.normalizer)
        pins = self.pins.counters()
        if self.mode == "live":
            return self._live(number, caller, request, transport, pins, resource, original, args, kwargs)
        if self.mode == "record":
            return self._record(number, caller, request, transport, pins, resource, original, args, kwargs)
        return self._replay(number, caller, request, pins)

    # -- LIVE -------------------------------------------------------------------------

    def _live(self, number, caller, request, transport, pins, resource, original, args, kwargs):
        """A RECORD call that is also timed and reported to the live log, whatever its end."""
        started = self.live.clock()
        base_url = _base_url(resource)
        self._local.entry = None
        self._local.api_seconds = None
        # Logged before sending: if the run is stopped while waiting, the call still shows.
        self.live.call_start(seq=number, started=started, model=request.get("model"), base_url=base_url,
                             caller=caller)
        try:
            return self._record(number, caller, request, transport, pins, resource, original, args, kwargs)
        finally:
            attempts = getattr(self._local, "attempts", 0)
            retries = getattr(self._local, "retries", 0)
            self.live.call(self._local.entry, started=started, finished=self.live.clock(),
                           api_seconds=self._local.api_seconds,
                           http_attempts=max(attempts, 1 + retries) if attempts else 0, retries=retries,
                           retry_reason=getattr(self._local, "retried", None), base_url=base_url, seq=number)

    # -- RECORD -----------------------------------------------------------------------

    def _record(self, number, caller, request, transport, pins, resource, original, args, kwargs):
        self.count = number
        entry = {"seq": number, "caller": caller, "request": request, "transport": transport, "pins": pins}
        self._local.entry = entry
        self._local.active = True
        self._local.retried = None
        self._local.retries = 0
        self._local.attempts = 0
        sent_at = self.live.clock() if self.live is not None else None
        try:
            with transport_window():
                try:
                    response = original(resource, *args, **kwargs)
                finally:
                    if sent_at is not None:
                        self._local.api_seconds = self.live.clock() - sent_at
        except Exception as exc:
            if self._is_local_caller_bug(exc):
                # The caller's own code is wrong (e.g. create() without model=): openai refuses
                # before any HTTP request. That is what the build does today, so it is recorded
                # as an accepted call that raised, and replay raises the same error.
                entry["ok"] = True
                entry["http_attempts"] = 0
                entry["raised"] = {
                    "type": f"builtins.{type(exc).__name__}",
                    "message": self.scanner.mask(self.normalizer.text(str(exc))),
                }
                self._write(entry)
                raise
            self._fail(entry, type_name=f"{type(exc).__module__}.{type(exc).__qualname__}",
                       status_code=getattr(exc, "status_code", None), message=str(exc))
            raise
        finally:
            self._local.active = False

        dump, rebuilt, problem = None, None, None
        try:
            dump = response.model_dump(mode="json", warnings=False)
        except Exception as exc:
            problem = ("unreadable_response", f"the response could not be read: {exc}")
        if dump is not None:
            if dump.get("error"):
                problem = ("error_in_response", "the response carries an error: " + dumps_line(dump.get("error")))
            elif not dump.get("choices"):
                problem = ("no_choices", "the response has no choices")
            else:
                try:
                    rebuilt = self._completion_type.model_validate(dump)
                except Exception as exc:
                    problem = ("invalid_response", f"the response does not validate: {exc}")
        if problem is None and self._local.retried:
            if self.mode == "live":
                # A live run measures the retry; only a recording needs first-try answers.
                entry["internal_retry"] = self._local.retried
            else:
                problem = ("internal_retry", f"{self._local.retried}; a recording must be made of first-try answers")
        if problem is not None:
            if dump is not None:
                entry["response"] = dump
            self._fail(entry, type_name=problem[0], status_code=None, message=problem[1])
            # The simulation gets exactly what the API gave it; the recording is rejected at the end.
            return response

        entry["ok"] = True
        entry["response"] = dump
        entry["answer_text"] = _answer_text(dump)
        entry["usage"] = dump.get("usage")
        self._write(entry)
        # Hand back the object rebuilt from the saved data, exactly as replay will.
        return rebuilt

    def _is_local_caller_bug(self, exc: Exception) -> bool:
        """Exactly TypeError/ValueError, not an openai.APIError, and no HTTP attempt was made."""
        if type(exc) not in RECORDABLE_RAISES.values():
            return False
        api_error = getattr(importlib.import_module("openai"), "APIError", None)
        if api_error is not None and isinstance(exc, api_error):
            return False
        return getattr(self._local, "attempts", 0) == 0

    def _fail(self, entry: dict, *, type_name: str, status_code, message: str) -> None:
        entry["ok"] = False
        entry["error"] = {
            "type": type_name,
            "status_code": status_code,
            "message": self.scanner.mask(self.normalizer.text(message)),
        }
        self.failed.append(entry["seq"])
        self._write(entry)

    def _write(self, entry: dict) -> None:
        for field in ("request", "transport", "response", "answer_text", "error", "caller"):
            if field in entry:
                problem = self.scanner.find(dumps_line(entry[field]))
                if problem:
                    self.fatal(EXIT_SECRET, (
                        f"RECORD STOPPED at call #{entry['seq']} ({format_caller(entry.get('caller'))}): "
                        f"refusing to save {problem} found in field '{field}'. Nothing from this call was written."
                    ))
        line = dumps_line(entry)
        problem = self.scanner.find(line)
        if problem:
            self.fatal(EXIT_SECRET, f"RECORD STOPPED at call #{entry['seq']}: refusing to save {problem}.")
        with open(self.calls_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    # -- REPLAY -----------------------------------------------------------------------

    def _replay(self, number, caller, request, pins):
        if number > len(self.recorded):
            self.fatal(EXIT_EXTRA_CALL, "\n".join([
                f"REPLAY STOPPED at call #{number}: the code asked for more model calls than the recording holds.",
                f"  first differing field: call count (the recording ends after call #{len(self.recorded)})",
                f"  live caller: {format_caller(caller)}",
                f"  live model:  {request.get('model')!r}",
            ]))
        recorded = self.recorded[number - 1]
        found = first_difference(recorded["request"], request)
        if found:
            field, detail = found
            self.fatal(EXIT_MISMATCH, "\n".join([
                f"REPLAY STOPPED at call #{number}: the request differs from the recording.",
                f"  first differing field: {field}",
                f"  {detail}",
                f"  live caller:     {format_caller(caller)}",
                f"  recorded caller: {format_caller(recorded.get('caller'))}",
            ]))
        self.count = number
        if self.pin_drift is None and recorded.get("pins") not in (None, pins):
            self.pin_drift = {"call": number, "recorded": recorded.get("pins"), "live": pins}
        if "raised" in recorded:
            raised = recorded["raised"] or {}
            error_type = RECORDABLE_RAISES.get(raised.get("type"))
            if error_type is None:
                self.fatal(EXIT_SETUP, f"REPLAY STOPPED at call #{number}: unknown recorded exception "
                                       f"{raised.get('type')!r} (only {', '.join(RECORDABLE_RAISES)} are replayed)")
            raise error_type(raised.get("message", ""))
        return self._completion_type.model_validate(recorded["response"])

    def check_all_used(self) -> None:
        if self.mode != "replay" or self.count >= len(self.recorded):
            return
        missing = self.recorded[self.count]
        self.fatal(EXIT_MISSING_CALL, "\n".join([
            f"REPLAY FAILED: the run ended after call #{self.count}, but the recording holds {len(self.recorded)} calls.",
            f"  first differing field: call count (call #{self.count + 1} was never made)",
            f"  recorded caller of call #{self.count + 1}: {format_caller(missing.get('caller'))}",
            f"  recorded model: {missing.get('request', {}).get('model')!r}",
        ]))

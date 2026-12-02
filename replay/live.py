"""Live timing: play a walk against the real model and measure every turn.

    python3 -m replay live                  # real, paid model calls; needs the AI key
    python3 -m replay timings <run-folder>  # rebuild timings.json and summary.txt offline

The child runs exactly like a recording (same pins, same headless settings, same
model-call door), but nothing is saved as a recording and a failed call is
measured instead of rejecting the run. See docs/live-timing.md.

A turn starts when a scripted input is handed to the simulation and ends when
the simulation next asks for input: the time the player waits for the next
prompt. Every model call belongs to the turn in which it started.

Cost of a call, in this order:
  1. usage.cost in the answer                          "provider-reported"
  2. the provider's price list, read once before the run "provider price list"
  3. replay/prices.json, the one hand-kept price table   "price table"
  4. otherwise unknown; never 0
A failed call, a call still waiting when the run stopped, and the earlier attempts
of a call that was retried inside openai have no known cost.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Callable, Optional, Tuple

from . import EXIT_MEANING
from .store import dumps_line, dumps_pretty

FORMAT = "realitas-live-timing/1"
DETAIL = "detail"
EVENTS = "events.jsonl"
META = "meta.json"
RESULT = "timings.json"
SUMMARY = "summary.txt"
ERROR_FILE = "error.txt"
PRICES_FILE = Path(__file__).resolve().parent / "prices.json"
DEFAULT_TIMINGS = Path(__file__).resolve().parent / "timings"
TARGET_SECONDS = 10.0
MAX_SECONDS = 1800.0
PRICE_FETCH_TIMEOUT = 15.0
SLOWEST_CALLS = 5
TOKENS_PER_PRICE_UNIT = 1_000_000
# httpx transport for the price-list request; None means the real network. Tests put a fake here.
PRICE_LIST_TRANSPORT = None

SOURCE_PROVIDER = "provider-reported"
SOURCE_PRICE_LIST = "provider price list"
SOURCE_TABLE = "price table"
SOURCE_NOT_SENT = "not sent"
UNKNOWN = "unknown"
SOURCE_ORDER = [SOURCE_PROVIDER, SOURCE_PRICE_LIST, SOURCE_TABLE, UNKNOWN]
# How the simulation's own outcome reads when it ended normally (see replay/_child.py).
COMPLETE_OUTCOMES = ("returned", "SystemExit(None)", "SystemExit(0)")
# Price fields: US dollars per 1M tokens (Refuseless-style, and the price table), or
# US dollars per token as strings (OpenRouter-style); (input, cached input, output).
PER_MILLION_FIELDS = ("input_per_m", "cached_input_per_m", "output_per_m")
PER_TOKEN_FIELDS = ("prompt", "input_cache_read", "completion")
FORMAT_PER_MILLION = "US dollars per 1M tokens"
FORMAT_PER_TOKEN = "US dollars per token (OpenRouter style)"


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


# -- child side: the event log ----------------------------------------------------------


class LiveLog:
    """Writes one line per input and per model call to events.jsonl at once, so a run
    stopped half-way still leaves everything measured up to that moment."""

    def __init__(self, path: Path, clock: Callable[[], float], scanner=None):
        self.path = Path(path)
        self.clock = clock
        self.scanner = scanner
        self.phase = 0
        self._lock = threading.Lock()
        self._start = clock()
        self.path.write_text("", encoding="utf-8")

    def start(self) -> None:
        """Time 0: the moment the simulation starts."""
        self._start = self.clock()
        self._emit({"event": "start"}, at=self._start)

    def now(self) -> float:
        return self.clock() - self._start

    def _emit(self, record: dict, at: Optional[float] = None) -> None:
        moment = self.clock() if at is None else at
        record = dict(record, t=round(moment - self._start, 6))
        line = dumps_line(record)
        if self.scanner is not None and self.scanner.find(line):
            line = self.scanner.mask(line)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def ask(self, index: int) -> None:
        """The simulation asks for scripted input number ``index``: the current step ends."""
        self._emit({"event": "ask", "index": index})

    def give(self, index: int, text: str) -> None:
        """Scripted input number ``index`` is handed over: its step starts."""
        self.phase = index
        self._emit({"event": "give", "index": index, "text": text})

    def call_start(self, *, seq: int, started: float, model: Optional[str], base_url: Optional[str],
                   caller: Optional[dict]) -> None:
        """Written before the call is sent, so a run stopped mid-call still shows that call."""
        self._emit({"event": "call_start", "seq": seq, "phase": self.phase,
                    "start": round(started - self._start, 6), "model": model, "base_url": base_url,
                    "caller": caller}, at=started)

    def call(self, entry: Optional[dict], *, started: float, finished: float, api_seconds: Optional[float],
             http_attempts: int, retries: int = 0, retry_reason: Optional[str] = None,
             base_url: Optional[str] = None, seq: Optional[int] = None) -> None:
        entry = entry or {}
        response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
        error = entry.get("error") or None
        raised = entry.get("raised") or None
        self._emit({
            "event": "call",
            "seq": entry.get("seq", seq),
            "phase": self.phase,
            "start": round(started - self._start, 6),
            "seconds": round(finished - started, 6),
            "api_seconds": None if api_seconds is None else round(api_seconds, 6),
            "ok": bool(entry.get("ok")),
            "sent": http_attempts > 0,
            "http_attempts": http_attempts,
            "retries": retries,
            "internal_retry": retry_reason,
            "error": error,
            "raised": raised.get("type") if isinstance(raised, dict) else None,
            "model": (entry.get("request") or {}).get("model"),
            "served_model": response.get("model"),
            "base_url": base_url,
            "caller": entry.get("caller"),
            "usage": entry.get("usage") or response.get("usage"),
        }, at=finished)

    def end(self, *, outcome: str, inputs_consumed: int, inputs_total: int) -> None:
        self._emit({"event": "end", "outcome": outcome, "inputs_consumed": inputs_consumed,
                    "inputs_total": inputs_total})


# -- prices -------------------------------------------------------------------------------


def _number(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if number != number or number < 0 or number == float("inf"):
        return None
    return number


def parse_rates(pricing) -> Optional[dict]:
    """USD per 1M tokens from a price-list or price-table entry, or None if it cannot be used.

    Reads input_per_m / cached_input_per_m / output_per_m (per 1M tokens), or else
    OpenRouter's prompt / input_cache_read / completion (per token, often strings).
    A currency other than USD is unusable; no currency is read as USD."""
    if not isinstance(pricing, dict):
        return None
    currency = pricing.get("currency")
    if currency is not None and str(currency).strip().upper() != "USD":
        return None
    if any(pricing.get(field) is not None for field in PER_MILLION_FIELDS):
        values, scale, form = [_number(pricing.get(field)) for field in PER_MILLION_FIELDS], 1, FORMAT_PER_MILLION
    else:
        values, scale, form = ([_number(pricing.get(field)) for field in PER_TOKEN_FIELDS],
                               TOKENS_PER_PRICE_UNIT, FORMAT_PER_TOKEN)
    rates = {field: None if value is None else round(value * scale, 9)
             for field, value in zip(PER_MILLION_FIELDS, values)}
    if rates["input_per_m"] is None or rates["output_per_m"] is None:
        return None
    rates["format"] = form
    return rates


def _httpx():
    try:
        import httpx2 as httpx
    except ImportError:  # plain openai releases use httpx
        import httpx
    return httpx


def fetch_price_list(base_url: str, api_key: str, model: str, *, transport=None,
                     timeout: float = PRICE_FETCH_TIMEOUT, mask: Optional[Callable[[str], str]] = None) -> dict:
    """GET <base_url>/models once and read data[i].pricing for ``model``.

    Never raises: when the list cannot be read, the next price source is used."""
    base = _base(base_url)
    result = {"url": base + "/models", "base_url": base, "model": model, "fetched_at": utc_now(),
              "status": "failed", "pricing": None, "rates": None, "error": None}
    try:
        httpx = _httpx()
        with httpx.Client(transport=transport, timeout=timeout) as client:
            response = client.get(result["url"], headers={"Authorization": f"Bearer {api_key}",
                                                          "Accept": "application/json"})
        if response.status_code != 200:
            result["error"] = f"HTTP {response.status_code}"
            return result
        body = response.json()
        listed = body.get("data") if isinstance(body, dict) else None
        found = next((item for item in listed or [] if isinstance(item, dict) and item.get("id") == model), None)
        if found is None:
            result["status"] = "model_not_listed"
            return result
        pricing = found.get("pricing")
        if not isinstance(pricing, dict) or not pricing:
            result["status"] = "no_pricing"
            return result
        result["pricing"] = pricing
        rates = parse_rates(pricing)
        if rates is None:
            result["status"] = "unusable_pricing"
            return result
        result["rates"] = rates
        result["status"] = "ok"
    except Exception as exc:  # a price list must never stop the run
        message = f"{type(exc).__name__}: {exc}"
        result["error"] = mask(message) if mask else message
        result["status"] = "failed"
    return result


def load_price_table(path: Path) -> dict:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("prices") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ValueError("it has no 'prices' list")
    except (OSError, ValueError) as exc:
        return {"file": str(path), "entries": [], "error": f"{type(exc).__name__}: {exc}"}
    return {"file": str(path), "entries": [e for e in entries if isinstance(e, dict)], "error": None}


def _base(url) -> str:
    return str(url or "").rstrip("/")


class Pricing:
    """Price per model: the fetched provider price list first, then the price table."""

    def __init__(self, price_list: Optional[dict], table: Optional[dict]):
        self.price_list = price_list or {}
        self.table = table or {"entries": []}

    def table_entry(self, base_url, model) -> Optional[dict]:
        for entry in self.table.get("entries", []):
            if _base(entry.get("base_url")) == _base(base_url) and entry.get("model") == model:
                return entry
        return None

    def rates(self, base_url, model) -> Tuple[Optional[dict], Optional[str]]:
        listed = self.price_list
        if (listed.get("status") == "ok" and listed.get("rates")
                and _base(listed.get("base_url")) == _base(base_url) and listed.get("model") == model):
            return listed["rates"], SOURCE_PRICE_LIST
        rates = parse_rates(self.table_entry(base_url, model))
        if rates is not None:
            return rates, SOURCE_TABLE
        return None, None


def cached_tokens(usage: dict) -> int:
    details = usage.get("prompt_tokens_details")
    value = details.get("cached_tokens") if isinstance(details, dict) else None
    if value is None:
        value = usage.get("prompt_cache_hit_tokens")  # DeepSeek's own name for it
    number = _number(value)
    return int(number) if number is not None else 0


def call_cost(call: dict, pricing: Pricing) -> Tuple[Optional[float], str]:
    """(US dollars or None, source). None means unknown, never 0."""
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    reported = _number(usage.get("cost"))
    if reported is not None:
        return reported, SOURCE_PROVIDER
    if not call.get("sent"):
        return 0.0, SOURCE_NOT_SENT
    if not call.get("ok"):
        return None, UNKNOWN
    prompt, completion = _number(usage.get("prompt_tokens")), _number(usage.get("completion_tokens"))
    if prompt is None or completion is None:
        return None, UNKNOWN
    rates, source = pricing.rates(call.get("base_url"), call.get("model"))
    if rates is None:
        return None, UNKNOWN
    cached = min(cached_tokens(usage), prompt)
    cached_rate = rates.get("cached_input_per_m")
    if cached_rate is None:  # no cached price given: cached tokens cost the full input price
        cached_rate = rates["input_per_m"]
    dollars = ((prompt - cached) * rates["input_per_m"] + cached * cached_rate
               + completion * rates["output_per_m"]) / TOKENS_PER_PRICE_UNIT
    return dollars, source


# -- parent side: from events to the result ---------------------------------------------


def read_events(path: Path) -> Tuple[list, int]:
    """Events in order; a damaged line (e.g. the last one of a killed run) is skipped and counted."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return [], 0
    events, damaged = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            damaged += 1
            continue
        if isinstance(record, dict):
            events.append(record)
    return events, damaged


def step_kind(index: int, setup_inputs: int, inputs_total: int) -> Tuple[str, Optional[int]]:
    if index == 0:
        return "startup", None
    if index <= setup_inputs:
        return "setup", None
    if index == inputs_total:
        return "shutdown", None
    return "turn", index - setup_inputs


def unpriced_attempts(call: dict) -> int:
    """HTTP attempts before the one that answered: the provider may have billed them, but
    only the answer's usage is known."""
    if not call.get("sent") or not call.get("ok"):
        return 0
    return max(0, int(call.get("http_attempts") or 0) - 1)


def _new_totals() -> dict:
    return {"calls": 0, "failed_calls": 0, "unfinished_calls": 0, "not_sent": 0, "retried_calls": 0,
            "http_attempts": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0,
            "api_seconds": 0.0, "tool_seconds": 0.0, "cost_usd": None, "cost_usd_known": 0.0,
            "unknown_cost_calls": 0}


def _add_call(totals: dict, call: dict, cost: Optional[float]) -> None:
    # Calls counts what reached the provider; failed and unfinished calls are among them.
    if call.get("sent"):
        totals["calls"] += 1
        if call.get("in_flight"):
            totals["unfinished_calls"] += 1
        elif not call.get("ok"):
            totals["failed_calls"] += 1
    else:
        totals["not_sent"] += 1
    attempts = int(call.get("http_attempts") or 0)
    if call.get("retries") or call.get("internal_retry") or attempts > 1:
        totals["retried_calls"] += 1
    totals["http_attempts"] += attempts
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    totals["prompt_tokens"] += int(_number(usage.get("prompt_tokens")) or 0)
    totals["cached_tokens"] += cached_tokens(usage)
    totals["completion_tokens"] += int(_number(usage.get("completion_tokens")) or 0)
    api = _number(call.get("api_seconds"))
    if api is not None:
        totals["api_seconds"] += api
        totals["tool_seconds"] += max(0.0, float(call.get("seconds") or 0) - api)
    if cost is not None:
        totals["cost_usd_known"] += cost
    if cost is None or unpriced_attempts(call):  # known part counted above; the rest is unknown
        totals["unknown_cost_calls"] += 1


def _merge(into: dict, other: dict) -> None:
    for key in ("calls", "failed_calls", "unfinished_calls", "not_sent", "retried_calls", "http_attempts",
                "prompt_tokens", "cached_tokens", "completion_tokens", "api_seconds", "tool_seconds",
                "cost_usd_known", "unknown_cost_calls"):
        into[key] += other[key]


def _finish_totals(totals: dict) -> dict:
    totals["api_seconds"] = round(totals["api_seconds"], 3)
    totals["tool_seconds"] = round(totals["tool_seconds"], 3)
    totals["cost_usd_known"] = round(totals["cost_usd_known"], 6)
    totals["cost_usd"] = None if totals["unknown_cost_calls"] else totals["cost_usd_known"]
    return totals


def _caller_text(caller) -> str:
    if not isinstance(caller, dict):
        return "<unknown>"
    return f"{caller.get('file')}:{caller.get('line')} in {caller.get('function')}"


def _cost_headline(sources: Counter, pricing: Pricing, configured: dict, retried: int, unfinished: int) -> str:
    priced = [source for source in SOURCE_ORDER[:-1] if sources.get(source)]
    parts = []
    for source in priced:
        if source == SOURCE_PRICE_LIST:
            listed = pricing.price_list
            parts.append(f"{source} ({listed.get('url')}, read {listed.get('fetched_at')})")
        elif source == SOURCE_TABLE:
            entry = pricing.table_entry(configured.get("base_url"), configured.get("model")) or {}
            label = entry.get("source") or "no source given"
            parts.append(f"{source} ({Path(pricing.table.get('file', 'prices.json')).name}: {label})")
        else:
            parts.append(source)
    if sources.get(UNKNOWN):
        parts.append(f"{sources[UNKNOWN]} call(s) with unknown cost")
    if unfinished:
        parts.append(f"{unfinished} of them still waiting for the model when the run stopped")
    if retried:
        parts.append(f"{retried} call(s) answered only after a retry; the earlier attempts are not priced")
    return "; ".join(parts) if parts else "no model calls"


def build_result(run_dir: Path, prices_path: Path = PRICES_FILE) -> dict:
    run_dir = Path(run_dir)
    detail = run_dir / DETAIL
    meta = json.loads((detail / META).read_text(encoding="utf-8"))
    events, damaged = read_events(detail / EVENTS)
    inputs = meta.get("inputs") or []
    setup_inputs = int(meta.get("setup_inputs", 1))
    target = float(meta.get("target_seconds", TARGET_SECONDS))
    configured = meta.get("ai") or {}
    pricing = Pricing(meta.get("price_list"), load_price_table(prices_path))

    asks = {}
    for event in events:
        if event.get("event") == "ask":
            asks.setdefault(event.get("index"), float(event.get("t", 0)))
    gives = [event for event in events if event.get("event") == "give"]
    end = next((event for event in events if event.get("event") == "end"), None)
    last_t = max((float(event.get("t", 0)) for event in events), default=0.0)

    phases, by_index = [], {}
    for index, started, text in [(0, 0.0, None)] + [(g.get("index"), float(g.get("t", 0)), g.get("text"))
                                                      for g in gives]:
        ended = asks.get(index + 1)
        if ended is None and end is not None:
            ended = float(end.get("t", 0))
        kind, turn = step_kind(index, setup_inputs, len(inputs))
        phase = {"index": index, "kind": kind, "turn": turn,
                 "label": f"turn {turn}" if kind == "turn" else kind,
                 "input": text, "finished": ended is not None,
                 "seconds": round((ended if ended is not None else last_t) - started, 3),
                 "over_target": False, "_totals": _new_totals()}
        phase["over_target"] = kind == "turn" and phase["seconds"] > target
        phases.append(phase)
        by_index[index] = phase

    calls = [event for event in events if event.get("event") == "call"]
    ended_calls = {call.get("seq") for call in calls}
    for begun in events:
        # Sent, but no answer was logged: the run stopped while it waited. Its cost is unknown.
        if begun.get("event") == "call_start" and begun.get("seq") not in ended_calls:
            calls.append({"seq": begun.get("seq"), "phase": begun.get("phase"), "start": begun.get("start"),
                          "seconds": round(last_t - float(begun.get("start") or 0), 6), "api_seconds": None,
                          "ok": False, "sent": True, "in_flight": True, "http_attempts": 1, "retries": 0,
                          "model": begun.get("model"), "base_url": begun.get("base_url"),
                          "caller": begun.get("caller"), "usage": None})
    sources = Counter()
    retried_unpriced = 0
    models = {"base_urls": Counter(), "requested": Counter(), "served": Counter()}
    slow = []
    for call in calls:
        cost, source = call_cost(call, pricing)
        if call.get("sent"):
            if cost is not None and unpriced_attempts(call):
                retried_unpriced += 1
            sources[source] += 1
            models["base_urls"][call.get("base_url") or "<unknown>"] += 1
            models["requested"][call.get("model") or "<unknown>"] += 1
            if call.get("served_model"):
                models["served"][call["served_model"]] += 1
        phase = by_index.get(call.get("phase"))
        if phase is None:  # cannot happen with a well-formed log; keep the call in the totals anyway
            phase = phases[-1]
        _add_call(phase["_totals"], call, cost)
        slow.append({"seq": call.get("seq"), "step": phase["label"], "seconds": round(float(call.get("seconds") or 0), 3),
                     "api_seconds": call.get("api_seconds"), "ok": call.get("ok"),
                     "in_flight": bool(call.get("in_flight")), "caller": _caller_text(call.get("caller"))})

    totals, turn_totals = _new_totals(), _new_totals()
    for phase in phases:
        part = phase.pop("_totals")
        _merge(totals, part)
        if phase["kind"] == "turn":
            _merge(turn_totals, part)
        phase.update(_finish_totals(part))
    totals["seconds"] = round(float(end.get("t", 0)) if end else last_t, 3)
    turns = [phase for phase in phases if phase["kind"] == "turn"]
    seconds = [phase["seconds"] for phase in turns]
    slowest = max(turns, key=lambda phase: phase["seconds"], default=None)
    turn_summary = dict(_finish_totals(turn_totals), **{
        "count": len(turns),
        "expected": max(0, len(inputs) - setup_inputs - 1),
        "target_seconds": target,
        "seconds_total": round(sum(seconds), 3),
        "seconds_mean": round(sum(seconds) / len(seconds), 3) if seconds else None,
        "seconds_max": slowest["seconds"] if slowest else None,
        "slowest_turn": slowest["turn"] if slowest else None,
        "over_target": [phase["turn"] for phase in turns if phase["over_target"]],
    })

    reasons = []
    exit_info = meta.get("exit") or {}
    if exit_info.get("timed_out"):
        reasons.append(f"stopped after --max-seconds {meta.get('max_seconds')}")
    elif exit_info.get("interrupted"):
        reasons.append("interrupted (Ctrl-C)")
    elif exit_info.get("code") not in (None, 0):
        code = exit_info["code"]
        reasons.append(f"exit code {code}: {EXIT_MEANING.get(code, 'the run stopped')}")
    if end is None:
        reasons.append("the run did not reach its end")
    else:
        if end.get("inputs_consumed") != end.get("inputs_total"):
            reasons.append(f"used {end.get('inputs_consumed')} of {end.get('inputs_total')} scripted inputs")
        if end.get("outcome") not in COMPLETE_OUTCOMES:
            reasons.append(f"the simulation ended with: {end.get('outcome')}")
    if "exit" not in meta:
        reasons.append("the run has not finished (no exit recorded)")
    error_file = detail / ERROR_FILE
    if error_file.is_file():
        first = next((line for line in error_file.read_text(encoding="utf-8").splitlines() if line.strip()), "")
        if first:
            reasons.append(first.strip())

    return {
        "format": FORMAT,
        "status": "incomplete" if reasons else "complete",
        "status_reasons": reasons,
        "started_at": meta.get("started_at"),
        "finished_at": exit_info.get("finished_at"),
        "walk": meta.get("walk"),
        "entry": meta.get("entry"),
        "outcome": end.get("outcome") if end else None,
        "ai": {
            "configured": configured,
            "base_urls_used": dict(sorted(models["base_urls"].items())),
            "models_requested": dict(sorted(models["requested"].items())),
            "models_served": dict(sorted(models["served"].items())),
        },
        "pricing": {
            "order": SOURCE_ORDER,
            "headline": _cost_headline(sources, pricing, configured, retried_unpriced, totals["unfinished_calls"]),
            "retried_calls_not_fully_priced": retried_unpriced,
            "calls_by_source": dict(sorted(sources.items())),
            "price_list": meta.get("price_list"),
            "price_table": {
                "file": pricing.table.get("file"),
                "error": pricing.table.get("error"),
                "entry": pricing.table_entry(configured.get("base_url"), configured.get("model")),
            },
            "unit": "US dollars; rates are per 1M tokens (per-token price lists are converted)",
        },
        "steps": phases,
        "turns": turn_summary,
        "totals": _finish_totals(totals),
        "slowest_calls": sorted(slow, key=lambda call: -call["seconds"])[:SLOWEST_CALLS],
        "events_damaged": damaged,
    }


# -- printing and saving ----------------------------------------------------------------


def _money(cost: Optional[float], known: float) -> str:
    if cost is not None:
        return f"{cost:.6f}"
    if known:
        return f"{known:.6f}+?"
    return UNKNOWN


def _short(text, width: int = 48) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 3] + "..."


def _names(counter: dict) -> str:
    if not counter:
        return "(none)"
    return ", ".join(f"{name} ({count})" for name, count in counter.items())


def format_summary(result: dict) -> str:
    ai, turns, totals = result["ai"], result["turns"], result["totals"]
    lines = [
        f"Live timing of {result.get('walk')}, started {result.get('started_at')}",
        "Status: " + result["status"] + (f" ({'; '.join(result['status_reasons'])})"
                                          if result["status_reasons"] else ""),
        f"Provider: {_names(ai['base_urls_used'])}",
        f"Model asked: {_names(ai['models_requested'])}; model that answered: {_names(ai['models_served'])}",
        f"Cost source: {result['pricing']['headline']}",
        "",
        f"{'Step':<10} {'Seconds':>8} {'Calls':>5} {'Failed':>6} {'Retried':>7} {'Prompt tok':>10} "
        f"{'Cached':>8} {'Compl. tok':>10} {'Cost USD':>12}   Input",
    ]

    def row(label, seconds, part, mark, text):
        return (f"{label:<10} {seconds:>8.2f} {part['calls']:>5} {part['failed_calls']:>6} "
                f"{part['retried_calls']:>7} {part['prompt_tokens']:>10,} {part['cached_tokens']:>8,} "
                f"{part['completion_tokens']:>10,} {_money(part['cost_usd'], part['cost_usd_known']):>12} "
                f"{mark:<2}{_short(text)}")

    for step in result["steps"]:
        mark = ("*" if step["over_target"] else "") + ("" if step["finished"] else "~")
        lines.append(row(step["label"], step["seconds"], step, mark, step["input"] or ""))
    lines.append(row("TOTAL", totals["seconds"], totals, "", ""))
    lines.append("")
    if turns["count"]:
        over = turns["over_target"]
        lines.append(
            f"Turns: {turns['count']} of {turns['expected']}, {turns['seconds_total']:.2f} s in all, "
            f"mean {turns['seconds_mean']:.2f} s, slowest turn {turns['slowest_turn']} ({turns['seconds_max']:.2f} s); "
            f"{len(over)} over the {turns['target_seconds']:g} s target"
            + (f" (turn {', '.join(str(n) for n in over)})" if over else "")
            + f"; turn cost {_money(turns['cost_usd'], turns['cost_usd_known'])} USD")
    else:
        lines.append("Turns: none were reached")
    if totals["unfinished_calls"]:
        lines.append(f"Calls still waiting for the model when the run stopped: {totals['unfinished_calls']} "
                     "(counted as sent, cost unknown)")
    if totals["not_sent"]:
        lines.append(f"Calls refused by the calling code before anything was sent: {totals['not_sent']} "
                     "(not in Calls; cost 0)")
    if totals["tool_seconds"]:
        lines.append(f"Time the measuring itself added around model calls: {totals['tool_seconds']:.2f} s")
    if result["slowest_calls"]:
        lines.append("Slowest calls:")
        for call in result["slowest_calls"]:
            state = "" if call["ok"] else ("  STILL WAITING" if call.get("in_flight") else "  FAILED")
            lines.append(f"  #{call['seq']:<4} {call['step']:<10} {call['seconds']:>7.2f} s  {call['caller']}{state}")
    lines.append("Marks: * over the target; ~ unfinished (the run stopped in this step); "
                 "+? some calls in the row have no known cost (the known part is shown)")
    return "\n".join(lines) + "\n"


def _masked(text: str, scanner) -> str:
    if scanner is not None and scanner.find(text):
        return scanner.mask(text)
    return text


def write_meta(detail: Path, meta: dict, scanner=None) -> None:
    (Path(detail) / META).write_text(_masked(dumps_pretty(meta), scanner), encoding="utf-8")


def write_result(run_dir: Path, result: dict, scanner=None) -> None:
    run_dir = Path(run_dir)
    (run_dir / RESULT).write_text(_masked(dumps_pretty(result), scanner), encoding="utf-8")
    (run_dir / SUMMARY).write_text(_masked(format_summary(result), scanner), encoding="utf-8")


def new_run_dir(base: Path, started: _dt.datetime, model: str) -> Path:
    """replay/timings/<UTC stamp>_<model>/, created here; an existing folder is never reused."""
    stamp = started.astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", model or "").strip("-.") or "model"
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    name, number = f"{stamp}_{slug}", 1
    while True:
        candidate = base / (name if number == 1 else f"{name}-{number}")
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            number += 1

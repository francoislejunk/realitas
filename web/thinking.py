"""Frank's private box: the AI calls of the current run, read from the private thinking log.

ai_thinking.py writes one entry per AI call to logs/ai_thinking/<YYYY-MM-DD>.jsonl.
An entry belongs to the current run when all of these hold:
- its pid is the pid of the run's simulation process (web/sim_child.py runs
  the simulation in that very process);
- its run_mode is "normal" (not a replay-tool run);
- its time lies between the run's start and end, with SLACK seconds either
  side, because the time is the provider's own stamp. This keeps out an older
  process that happened to have the same pid.

The log is read incrementally (RunLog): each poll reads only the lines
appended since the last one.

Cost is worked out like the live timing tool does (replay/live.py call_cost):
usage.cost from the provider, else replay/prices.json, else unknown.
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
from pathlib import Path
from typing import Iterable, List, Optional

from replay.live import PRICES_FILE, Pricing, call_cost, load_price_table

SLACK = 60.0
RUN_MODE = "normal"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_time(text) -> Optional[float]:
    try:
        moment = _dt.datetime.strptime(str(text), TIME_FORMAT).replace(tzinfo=_dt.timezone.utc)
    except (TypeError, ValueError):
        return None
    return moment.timestamp()


def days_between(start: float, end: float) -> List[str]:
    day = _dt.datetime.fromtimestamp(start, _dt.timezone.utc).date()
    last = _dt.datetime.fromtimestamp(end, _dt.timezone.utc).date()
    days = []
    while day <= last:
        days.append(day.isoformat())
        day += _dt.timedelta(days=1)
    return days


class RunLog:
    """The log entries of one run, read incrementally.

    For each day file it keeps the byte offset read so far and the file's
    identity (device and inode). A poll reads only the complete lines appended
    since the last one. A file that shrank or was replaced (rotated) is read
    again from the start; a new day's file is simply a new file. Lines are
    kept when pid and run_mode match; the time window is applied on every poll,
    because its end moves while the run goes on.
    """

    def __init__(self, log_dir: Path, *, pid: int, started_at: float):
        self.log_dir = Path(log_dir)
        self.pid = pid
        self.started_at = started_at
        self._files = {}           # day -> {"offset": int, "identity": (dev, ino)}
        self._entries = {}         # day -> [entry, ...] in file order
        self.lines_parsed = 0      # for the tests: how many log lines were read and parsed

    def entries(self, *, ended_at: Optional[float], now: float, slack: float = SLACK) -> List[dict]:
        low = self.started_at - slack
        high = (ended_at if ended_at is not None else now) + slack
        found = []
        for day in days_between(low, high):
            self._read_new(day)
            for entry in self._entries.get(day, ()):
                moment = parse_time(entry.get("time"))
                if moment is not None and low <= moment <= high:
                    found.append(entry)
        return found

    def _read_new(self, day: str) -> None:
        path = self.log_dir / f"{day}.jsonl"
        try:
            stat = path.stat()
        except OSError:
            self._files.pop(day, None)
            self._entries.pop(day, None)
            return
        identity = (stat.st_dev, stat.st_ino)
        known = self._files.get(day)
        if known is None or known["identity"] != identity or stat.st_size < known["offset"]:
            known = {"offset": 0, "identity": identity}
            self._files[day] = known
            self._entries[day] = []
        if stat.st_size == known["offset"]:
            return
        try:
            with open(path, "rb") as handle:
                handle.seek(known["offset"])
                data = handle.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1      # a line still being written waits for the next poll
        if end <= 0:
            return
        known["offset"] += end
        kept = self._entries[day]
        for raw in data[:end].split(b"\n"):
            if not raw.strip():
                continue
            self.lines_parsed += 1
            try:
                entry = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("pid") == self.pid and entry.get("run_mode") == RUN_MODE:
                kept.append(entry)


def run_entries(log_dir: Path, *, pid: int, started_at: float, ended_at: Optional[float],
                now: float, slack: float = SLACK) -> List[dict]:
    """The log entries of one run, in the order they were written (read in one go)."""
    return RunLog(log_dir, pid=pid, started_at=started_at).entries(ended_at=ended_at, now=now, slack=slack)


def _masked(value, scanner):
    if isinstance(value, str):
        return scanner.mask(value)
    if isinstance(value, dict):
        return {key: _masked(item, scanner) for key, item in value.items()}
    if isinstance(value, list):
        return [_masked(item, scanner) for item in value]
    return value


def turn_of(moment: Optional[float], inputs: Iterable[float]) -> int:
    """How many typed answers came before this call: 0 is the start-up before the first one.

    Approximate: the log's time is the provider's stamp, to the second."""
    if moment is None:
        return 0
    return sum(1 for given in inputs if given <= moment)


def present(entry: dict, number: int, *, pricing: Pricing, base_url: Optional[str], scanner,
            inputs: Iterable[float]) -> dict:
    usage = entry.get("usage") if isinstance(entry.get("usage"), dict) else None
    cost, source = call_cost({"usage": usage, "sent": True, "ok": not entry.get("error"),
                              "model": entry.get("model"), "base_url": base_url}, pricing)
    request = entry.get("request") if isinstance(entry.get("request"), dict) else {}
    shown = {
        "number": number,
        "time": entry.get("time"),
        "turn": turn_of(parse_time(entry.get("time")), inputs),
        "caller": entry.get("caller"),
        "model": entry.get("model"),
        "thinking_setting": entry.get("thinking_setting"),
        "answer_limit": entry.get("answer_limit"),
        "limit_sent": entry.get("limit_sent"),
        "messages": request.get("messages"),
        "thinking": entry.get("thinking"),
        "answer": entry.get("answer"),
        "finish_reason": entry.get("finish_reason"),
        "duration_s": entry.get("duration_s"),
        "usage": usage,
        "cost_usd": cost,
        "cost_source": source,
        "error": entry.get("error"),
    }
    return _masked(shown, scanner)


class ThinkingBox:
    """Reads the current run's AI calls for the page."""

    def __init__(self, log_dir: Path, *, scanner, base_url: Optional[str] = None,
                 prices_path: Path = PRICES_FILE):
        self.log_dir = Path(log_dir)
        self.scanner = scanner
        self._base_url = base_url
        self.prices_path = Path(prices_path)
        self._lock = threading.Lock()
        self._run_log: Optional[RunLog] = None   # the current run's log, kept between polls

    def run_log(self, pid: int, started_at: float) -> RunLog:
        """The incremental reader for this run; a new run starts a new one."""
        known = self._run_log
        if known is None or known.pid != pid or known.started_at != started_at or known.log_dir != self.log_dir:
            known = self._run_log = RunLog(self.log_dir, pid=pid, started_at=started_at)
        return known

    def base_url(self) -> Optional[str]:
        if self._base_url is None:
            try:
                from replay.cli import ai_settings
                self._base_url = ai_settings().get("base_url") or ""
            except Exception:
                self._base_url = ""
        return self._base_url or None

    def calls(self, *, pid: Optional[int], started_at: Optional[float], ended_at: Optional[float],
              now: float, inputs: Iterable[float], after: int = 0) -> dict:
        if pid is None or started_at is None:
            return {"calls": [], "count": 0}
        with self._lock:
            entries = self.run_log(pid, started_at).entries(ended_at=ended_at, now=now)
        pricing = Pricing(None, load_price_table(self.prices_path))
        inputs = list(inputs)
        base_url = self.base_url()
        shown = [present(entry, number, pricing=pricing, base_url=base_url, scanner=self.scanner, inputs=inputs)
                 for number, entry in enumerate(entries, start=1) if number > after]
        return {"calls": shown, "count": len(entries)}

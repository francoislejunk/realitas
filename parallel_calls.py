"""Independent start-up AI work at the same time (Realitas card #398, "Faster start").

Distortia's start used to make every AI call one after another. This module lets
the start run independent jobs together:

- run_together(jobs) runs each job (a function without arguments) in its own
  thread and returns the results in the order of ``jobs``, whatever order they
  finish in. Every job runs to its end; then the first error, in job order, is
  raised again.
- start_in_background(job) starts one job and returns at once; .wait() gives
  its result (or raises its error).
- slot() is held around an AI call made outside run_together while background
  work may be calling the AI too, so START_CONCURRENCY really is the most AI
  calls in flight at once.
- map_at_pick() says whether the map work starts in the background right after
  the Vessel pick (REALITAS_MAP_AT_PICK, on unless 0).

Everything runs one after another, in the order given, when:
- REALITAS_PARALLEL_START is 0 (the kill switch: the start runs as it did
  before card #398; the vessel options see each other as before, and the
  initial memories are one single answer whatever REALITAS_INITIAL_MEMORY_PIECES
  says);
- the replay tool runs the simulation (python3 -m replay record, replay or
  live): its recordings match model calls by their number, and its pinned clock
  and random numbers by the order they are read, so calls must come in one
  fixed order there.

Nothing here changes a request: model, provider, AI_THINKING, reasoning_effort
and the thinking room stay with openrouter_config.py and ai_thinking.py, and
each call still writes its own line to the private thinking log.
"""
from __future__ import annotations

import contextlib
import os
import threading
from typing import Any, Callable, List, Optional, Sequence

PARALLEL_ENV = "REALITAS_PARALLEL_START"
CONCURRENCY_ENV = "REALITAS_START_CONCURRENCY"
# Idea 2: the map work starts in the background right after the Vessel pick; 0 = the previous order.
MAP_AT_PICK_ENV = "REALITAS_MAP_AT_PICK"
# The most AI calls the start makes at the same time; lower it with REALITAS_START_CONCURRENCY.
START_CONCURRENCY = 5

_OFF_WORDS = ("0", "false", "no", "off")
_slots_lock = threading.Lock()
_slots: Optional[threading.BoundedSemaphore] = None
_slots_size: Optional[int] = None


def switch_on() -> bool:
    """False when REALITAS_PARALLEL_START turns the faster start off (0, false, no or off)."""
    value = str(os.environ.get(PARALLEL_ENV, "") or "").strip().lower()
    return value not in _OFF_WORDS


def replay_tool_running() -> bool:
    """True inside a run of the replay tool (record, replay or live)."""
    try:
        import ai_thinking
        return ai_thinking.run_mode() != "normal"
    except Exception:
        return False


def can_overlap() -> bool:
    """True when jobs may really run at the same time."""
    return switch_on() and not replay_tool_running()


def map_at_pick() -> bool:
    """True when the map work starts in the background right after the Vessel pick (card #398, idea 2).

    False with REALITAS_MAP_AT_PICK=0 (the previous order: the opening scene seed the map is
    drawn from is made after the start is set up), and whenever jobs may not overlap.
    """
    value = str(os.environ.get(MAP_AT_PICK_ENV, "") or "").strip().lower()
    return value not in _OFF_WORDS and can_overlap()


def start_concurrency() -> int:
    """START_CONCURRENCY, or REALITAS_START_CONCURRENCY when that is a whole number of 1 or more."""
    raw = str(os.environ.get(CONCURRENCY_ENV, "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return START_CONCURRENCY
    return value if value >= 1 else START_CONCURRENCY


def _semaphore() -> threading.BoundedSemaphore:
    global _slots, _slots_size
    size = start_concurrency()
    with _slots_lock:
        if _slots is None or _slots_size != size:
            _slots = threading.BoundedSemaphore(size)
            _slots_size = size
        return _slots


@contextlib.contextmanager
def slot():
    """Hold one of the START_CONCURRENCY places for AI calls (nothing to hold when nothing overlaps)."""
    if not can_overlap():
        yield
        return
    semaphore = _semaphore()
    semaphore.acquire()
    try:
        yield
    finally:
        semaphore.release()


def run_together(jobs: Sequence[Callable[[], Any]], *, name: str = "start") -> List[Any]:
    """Run the jobs, at the same time when allowed; return their results in job order.

    A job must not call run_together itself: it holds a place while it runs.
    """
    jobs = list(jobs)
    results: List[Any] = [None] * len(jobs)
    errors: List[Optional[BaseException]] = [None] * len(jobs)

    if len(jobs) <= 1 or not can_overlap():
        for index, job in enumerate(jobs):
            try:
                results[index] = job()
            except Exception as exc:  # Ctrl-C and exit still stop at once, as before
                errors[index] = exc
    else:
        def run(index: int, job: Callable[[], Any]) -> None:
            try:
                with slot():
                    results[index] = job()
            except BaseException as exc:
                errors[index] = exc

        threads = [threading.Thread(target=run, args=(index, job), name=f"{name}-{index + 1}", daemon=True)
                   for index, job in enumerate(jobs)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    for error in errors:
        if error is not None:
            raise error
    return results


class Background:
    """One job started by start_in_background()."""

    def __init__(self, job: Callable[[], Any], name: str):
        self._job = job
        self._done = threading.Event()
        self._result: Any = None
        self._error: Optional[BaseException] = None
        self._thread: Optional[threading.Thread] = None
        if can_overlap():
            # Not a daemon: work such as saving memories is finished even if the start stops early.
            self._thread = threading.Thread(target=self._run, name=name, daemon=False)
            self._thread.start()
        else:
            # In place, as before: an error (or Ctrl-C) comes out here, at the old moment.
            try:
                self._result = job()
            finally:
                self._done.set()

    def _run(self) -> None:
        try:
            self._result = self._job()
        except BaseException as exc:
            self._error = exc
        finally:
            self._done.set()

    @property
    def in_background(self) -> bool:
        """True when the job runs in its own thread (False: it already ran, in place)."""
        return self._thread is not None

    def done(self) -> bool:
        return self._done.is_set()

    def wait(self) -> Any:
        """Wait for the job; return its result or raise its error."""
        self._done.wait()
        if self._thread is not None:
            self._thread.join()
        if self._error is not None:
            raise self._error
        return self._result


def start_in_background(job: Callable[[], Any], *, name: str = "start-background") -> Background:
    """Start the job and return at once; when jobs may not overlap, it runs right here, as before."""
    return Background(job, name)

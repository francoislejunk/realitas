"""Starts and stops the one simulation the web page shows.

Money safety: a run costs AI calls from its first moment, so the runner never
starts on its own. start() is only called when Frank types ``start`` into the
typing box (web/app.py), and only one simulation may run at a time: a lock
inside this process and an fcntl lock file shared by every web server process.

The simulation runs in its own process (web/sim_child.py), headless like the
replay tool's runs, with its display client attached to the Bridge. What it
prints goes to a short tail that Frank's private box shows, masked and without
terminal colour codes.
"""
from __future__ import annotations

import collections
import datetime as _dt
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

try:
    import fcntl
except ImportError:  # not on Windows; the in-process lock still holds there
    fcntl = None

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENTRY = REPO_ROOT / "MAIN" / "redesigned_main.py"
DEFAULT_LOCK = REPO_ROOT / "web_data" / "simulation.lock"
TAIL_LINES = 400
STOP_GRACE = 5.0
MAX_TAIL_LINE = 4000

# Like replay/cli.py FIXED_CHILD_ENV: no window, and no image, video or viewer features
# (they call another paid service over the network and start servers).
CHILD_ENV = {
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "PYTHONUNBUFFERED": "1",
    "PYGAME_HIDE_SUPPORT_PROMPT": "1",
    "TERM": "dumb",
    "COLUMNS": "120",
    "SDL_VIDEODRIVER": "dummy",
    "SDL_AUDIODRIVER": "dummy",
    "VIS_IMAGE_ENABLED": "0",
    "VIS_VIDEO_ENABLED": "0",
    "VIS_VIEWER_ENABLED": "0",
    "VIS_VIEWER_OPEN_BROWSER": "0",
}

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text).replace("\r", "")


def utc_iso(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    return _dt.datetime.fromtimestamp(seconds, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunnerBusy(Exception):
    """A simulation is already running."""


class KeyMissing(Exception):
    """The AI key is not in the server's environment."""


def default_key_env_name() -> str:
    """The key's variable name from openrouter_config (via the replay tool, which keeps .env out)."""
    from replay.cli import key_env_name
    return key_env_name()


class Runner:
    def __init__(self, bridge, *, entry: Path = DEFAULT_ENTRY, repo_root: Path = REPO_ROOT,
                 python: str = sys.executable, lock_path: Optional[Path] = DEFAULT_LOCK,
                 map_strip: bool = True, key_env_name: Optional[str] = None,
                 environ: Optional[dict] = None, popen: Callable = subprocess.Popen,
                 scanner=None, clock: Callable[[], float] = time.time, tail_lines: int = TAIL_LINES):
        self.bridge = bridge
        self.entry = Path(entry)
        self.repo_root = Path(repo_root)
        self.python = python
        self.lock_path = Path(lock_path) if lock_path else None
        self.map_strip = map_strip
        self._key_env_name = key_env_name
        self.environ = os.environ if environ is None else environ
        self.popen = popen
        self.clock = clock
        if scanner is None:
            from replay.redact import SecretScanner
            scanner = SecretScanner.from_environ(self.environ)
        self.scanner = scanner
        self._lock = threading.Lock()
        self._proc = None
        self._reaped = False
        self._lock_file = None
        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.pid: Optional[int] = None
        self.inputs: List[float] = []          # when each typed answer was handed over
        self.starts = 0                        # how many runs this server started
        self._tail = collections.deque(maxlen=tail_lines)
        self._tail_seq = 0
        self._tail_lock = threading.Lock()

    # -- state ------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        with self._lock:
            return self._alive()

    def _alive(self) -> bool:
        # A run has ended only once _reap has recorded its exit code and end time and released
        # the lock file, not as soon as the process has exited: status(), start() and
        # run_window() then always agree.
        return self._proc is not None and not self._reaped

    def status(self) -> dict:
        with self._lock:
            alive = self._alive()
            state = "running" if alive else ("ended" if self._proc is not None else "idle")
            return {
                "state": state,
                "pid": self.pid,
                "started_at": utc_iso(self.started_at),
                "ended_at": utc_iso(self.ended_at),
                "exit_code": self.exit_code,
                "inputs": len(self.inputs),
            }

    def run_window(self) -> dict:
        """pid, start, end (epoch seconds) and typed-answer times of the current or last run."""
        with self._lock:
            return {"pid": self.pid, "started_at": self.started_at, "ended_at": self.ended_at,
                    "inputs": list(self.inputs)}

    def key_env_name(self) -> str:
        if self._key_env_name is None:
            self._key_env_name = default_key_env_name()
        return self._key_env_name

    # -- start and stop ------------------------------------------------------------------

    def start(self) -> dict:
        """Start one simulation. Raises RunnerBusy if one runs, KeyMissing without the AI key."""
        with self._lock:
            if self._alive():
                raise RunnerBusy("a simulation is already running")
            key_name = self.key_env_name()
            if not str(self.environ.get(key_name, "") or "").strip():
                raise KeyMissing(f"{key_name} is not set on the server")
            self._take_file_lock()
            env = dict(self.environ)
            env.update(CHILD_ENV)
            python_path = [str(self.repo_root)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
            env["PYTHONPATH"] = os.pathsep.join(python_path)
            command = [self.python, "-m", "web.sim_child", "--bridge-port", str(self.bridge.port),
                       "--entry", str(self.entry)]
            if not self.map_strip:
                command.append("--no-map")
            self.bridge.reset()
            with self._tail_lock:
                self._tail.clear()
            try:
                proc = self.popen(command, cwd=str(self.repo_root), env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            except Exception:
                self._release_file_lock()
                raise
            self._proc = proc
            self._reaped = False
            self.pid = proc.pid
            self.started_at = self.clock()
            self.ended_at = None
            self.exit_code = None
            self.inputs = []
            self.starts += 1
            threading.Thread(target=self._read_output, args=(proc,), name="web-story-output", daemon=True).start()
            threading.Thread(target=self._reap, args=(proc,), name="web-story-reaper", daemon=True).start()
        self.bridge.touch()
        return self.status()

    def stop(self) -> bool:
        """End the running simulation. False when none was running."""
        with self._lock:
            proc = self._proc if self._alive() else None
        if proc is None:
            return False
        proc.terminate()
        try:
            proc.wait(timeout=STOP_GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=STOP_GRACE)
            except subprocess.TimeoutExpired:
                pass  # killed; the reaper records the end when the process is finally gone
        return True

    def note_input(self) -> None:
        """A typed answer was handed to the simulation (for grouping the private box by turn)."""
        with self._lock:
            self.inputs.append(self.clock())

    def _reap(self, proc) -> None:
        code = proc.wait()
        with self._lock:
            if self._proc is proc:
                self.exit_code = code
                self.ended_at = self.clock()
                self._release_file_lock()
                self._reaped = True
        self.bridge.touch()

    # -- the one-at-a-time file lock -------------------------------------------------------

    def _take_file_lock(self) -> None:
        if self.lock_path is None or fcntl is None:
            return
        self.lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = open(self.lock_path, "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RunnerBusy("another web server is running a simulation")
        self._lock_file = handle

    def _release_file_lock(self) -> None:
        handle, self._lock_file = self._lock_file, None
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    # -- the terminal tail -----------------------------------------------------------------

    def _read_output(self, proc) -> None:
        stream = proc.stdout
        if stream is None:
            return
        for raw in iter(stream.readline, b""):
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            self.add_output(text)
        try:
            stream.close()
        except Exception:
            pass

    def add_output(self, text: str) -> None:
        # Mask first: a cut through the middle of a key would leave half of it unmasked.
        line = self.scanner.mask(strip_ansi(text.rstrip("\n")))
        if len(line) > MAX_TAIL_LINE:
            line = line[:MAX_TAIL_LINE] + " ..."
        with self._tail_lock:
            self._tail_seq += 1
            self._tail.append((self._tail_seq, line))

    def tail(self, after: int = 0) -> dict:
        with self._tail_lock:
            lines = [{"seq": seq, "text": text} for seq, text in self._tail if seq > after]
            return {"lines": lines, "last_seq": self._tail_seq}

"""Runs inside the child process started by ``python3 -m replay``.

Order matters: block the windowed display, neutralise .env loading, import the
HTTP stack, install the pins, capture output and input, open the model-call
door, then run the entry script with runpy. The parent (cli.py) has already
chosen the environment (PYTHONHASHSEED=0, TZ=UTC, feature flags) and an empty
sandbox working directory.
"""
from __future__ import annotations

import argparse
import builtins
import io
import os
import platform
import runpy
import sys
import time
import traceback
from pathlib import Path

from . import (EXIT_INPUTS, EXIT_OK, EXIT_OUTCOME, EXIT_REJECTED, EXIT_SECRET, EXIT_SETUP)
from . import store

OWN_DIR = os.path.dirname(os.path.abspath(__file__))


class Tee(io.TextIOBase):
    """Collects everything written to stdout/stderr; optionally echoes it to the terminal."""

    def __init__(self, real, chunks, echo: bool):
        super().__init__()
        self._real = real
        self._chunks = chunks
        self.echo = echo

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError(f"write() argument must be str, not {type(text).__name__}")
        self._chunks.append(text)
        if self.echo:
            try:
                self._real.write(text)
            except Exception:
                pass
        return len(text)

    def flush(self):
        if self.echo:
            try:
                self._real.flush()
            except Exception:
                pass

    def isatty(self):
        # Fixed answer: colour handling must not depend on how the run was started.
        return False

    def writable(self):
        return True

    @property
    def encoding(self):
        return "utf-8"

    @property
    def errors(self):
        return "strict"


class Run:
    """Output capture, safe file writing and the hard stop shared by all parts of the child."""

    def __init__(self, *, out: Path, normalizer, scanner, echo: bool):
        self.out = out
        self.normalizer = normalizer
        self.scanner = scanner
        self.real_stdout = sys.stdout
        self.real_stderr = sys.stderr
        self.chunks = []
        self.stdout = Tee(self.real_stdout, self.chunks, echo)
        self.stderr = Tee(self.real_stderr, self.chunks, echo)

    def transcript(self) -> str:
        return self.normalizer.text("".join(self.chunks))

    def say(self, message: str) -> None:
        self.real_stderr.write(message.rstrip("\n") + "\n")
        self.real_stderr.flush()

    def write_text(self, name: str, text: str, *, stopping: bool = False) -> bool:
        problem = self.scanner.find(text)
        if problem:
            if stopping:
                self.say(f"replay: not writing {name}: it contains {problem}")
                return False
            self.fatal(EXIT_SECRET, f"STOPPED: refusing to write {name}: it contains {problem}.")
        (self.out / name).write_text(text, encoding="utf-8")
        return True

    def fatal(self, code: int, message: str) -> None:
        """Report, save what we have, and end the process. Never returns."""
        try:
            self.stdout.echo = False
            self.stderr.echo = False
            message = self.scanner.mask(self.normalizer.text(message))
            self.say("\n" + message)
            self.write_text(store.TRANSCRIPT, self.transcript(), stopping=True)
            (self.out / store.ERROR_FILE).write_text(message + "\n", encoding="utf-8")
        finally:
            os._exit(code)


class ScriptedInput:
    """Replaces input(): answers prompts from the script, echoing like a terminal.

    In a live run each input() call is also a turn boundary in the live log: asking
    ends the current step, handing over the next line starts the next one."""

    def __init__(self, lines, run: Run, callers, live=None):
        self.lines = list(lines)
        self.used = 0
        self.run = run
        self.callers = callers
        self.live = live

    def __call__(self, prompt=""):
        if self.live is not None:
            self.live.ask(self.used + 1)
        out = sys.stdout
        if prompt:
            out.write(str(prompt))
        if self.used >= len(self.lines):
            from .calls import format_caller

            self.run.fatal(EXIT_INPUTS, "\n".join([
                f"STOPPED: the program asked for scripted input #{self.used + 1}, "
                f"but the script has only {len(self.lines)} lines.",
                f"  prompt: {str(prompt)!r}",
                f"  caller: {format_caller(self.callers.find())}",
            ]))
        line = self.lines[self.used]
        self.used += 1
        out.write(line + "\n")
        try:
            out.flush()
        except Exception:
            pass
        if self.live is not None:
            self.live.give(self.used, line)
        return line


def _neutralise_dotenv() -> None:
    """The simulation calls load_dotenv(override=True); in a pinned run the parent sets the env."""
    try:
        import dotenv
        import dotenv.main
    except ImportError:
        return

    def load_dotenv(*args, **kwargs):
        return False

    dotenv.load_dotenv = load_dotenv
    dotenv.main.load_dotenv = load_dotenv


def _parse(argv):
    parser = argparse.ArgumentParser(prog="python3 -m replay._child")
    parser.add_argument("--mode", choices=("record", "replay", "live"), required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sandbox", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--inputs", required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--recording")
    parser.add_argument("--realitas-paths", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _parse(argv)
    repo = Path(args.repo).resolve()
    sandbox = Path(args.sandbox).resolve()
    out = Path(args.out).resolve()
    entry = Path(args.entry).resolve()

    if os.environ.get("PYTHONHASHSEED") != "0":
        sys.stderr.write("replay: the child must run with PYTHONHASHSEED=0; start it with `python3 -m replay`\n")
        os._exit(EXIT_SETUP)
    os.chdir(str(sandbox))
    if hasattr(time, "tzset"):
        time.tzset()

    # Headless: no pygame map or narrative window, and none of their threads or sockets.
    sys.modules["pygame"] = None
    sys.modules["pygame.gfxdraw"] = None
    _neutralise_dotenv()

    # Load the HTTP stack before pinning so it keeps real clocks and ids.
    import openai
    import openai.types.chat  # noqa: F401
    from .calls import CallerFinder, Door, door_class

    door_class()
    try:
        import numpy  # noqa: F401
    except ImportError:
        pass

    from . import netguard, pins as pinmod
    from .redact import SecretScanner

    normalizer = store.Normalizer.for_run(sandbox=sandbox, repo=repo, out=out)
    scanner = SecretScanner.from_environ(os.environ)
    run = Run(out=out, normalizer=normalizer, scanner=scanner, echo=not args.quiet)

    recording = None
    if args.mode == "replay":
        try:
            recording = store.load_recording(Path(args.recording))
        except store.RecordingRejected as exc:
            run.fatal(EXIT_REJECTED, f"REPLAY REFUSED: {exc}")

    pins = pinmod.install_all(seed=args.seed, repo_root=repo, own_dir=OWN_DIR,
                              really_sleep=args.mode != "replay")
    live_log = None
    if args.mode == "live":
        from .live import EVENTS, LiveLog

        live_log = LiveLog(out / EVENTS, clock=pinmod.real_perf_counter, scanner=scanner)
    callers = CallerFinder(repo, OWN_DIR)
    feeder = ScriptedInput(store.read_inputs(Path(args.inputs)), run, callers, live=live_log)
    door = Door(mode=args.mode, callers=callers, normalizer=normalizer, scanner=scanner, pins=pins,
                fatal=run.fatal, calls_path=out / store.CALLS_FILE if args.mode != "replay" else None,
                recorded=recording.calls if recording else None, live=live_log)
    try:
        door.install()
    except ImportError as exc:
        run.fatal(EXIT_SETUP, f"STOPPED: {exc}")
    # Replay: no network at all. Record and live: only inside the real API call.
    netguard.install(run.fatal, callers, mode=args.mode,
                     allowed=pinmod.in_transport if args.mode != "replay" else None)
    if args.realitas_paths:
        pinmod.pin_realitas_paths(sandbox)

    sys.stdout, sys.stderr = run.stdout, run.stderr
    sys.stdin = io.StringIO("")
    builtins.input = feeder
    sys.argv = [str(entry)]

    outcome = "returned"
    if live_log is not None:
        live_log.start()
    try:
        runpy.run_path(str(entry), run_name="__main__")
    except SystemExit as exc:
        outcome = f"SystemExit({exc.code!r})"
    except BaseException as exc:  # the run's own crash is part of what was recorded
        outcome = f"{type(exc).__name__}: {exc}"
        traceback.print_exc(file=run.stderr)
    outcome = normalizer.text(outcome)
    if live_log is not None:
        live_log.end(outcome=outcome, inputs_consumed=feeder.used, inputs_total=len(feeder.lines))
    sys.stdout, sys.stderr = run.real_stdout, run.real_stderr
    run.stdout.echo = run.stderr.echo = False

    if args.mode == "live":
        # No final-state snapshot and no rejection: a live run is measured, not recorded.
        run.write_text(store.TRANSCRIPT, run.transcript())
        run.say(f"replay: live run made {door.count} model calls ({len(door.failed)} failed); "
                f"it used {feeder.used} of {len(feeder.lines)} scripted inputs and ended with: {outcome}")
        _finish(EXIT_OK)

    transcript = run.transcript()
    final_state = store.dumps_pretty(store.snapshot_tree(sandbox, normalizer, pinmod.real_sqlite_connect))
    run.write_text(store.TRANSCRIPT, transcript)
    run.write_text(store.FINAL_STATE, final_state)
    transcript_sha = store.sha256_bytes(transcript.encode("utf-8"))
    final_state_sha = store.sha256_bytes(final_state.encode("utf-8"))

    if args.mode == "record":
        info = {
            "mode": "record",
            "outcome": outcome,
            "calls": door.count,
            "failed_calls": door.failed,
            "inputs_total": len(feeder.lines),
            "inputs_consumed": feeder.used,
            "pins": pins.describe(),
            "pins_at_end": pins.counters(),
            "transcript_sha256": transcript_sha,
            "final_state_sha256": final_state_sha,
            "versions": {"python": platform.python_version(), "openai": getattr(openai, "__version__", "?")},
        }
        run.write_text(store.RUN_INFO, store.dumps_pretty(info))
        if door.failed:
            run.fatal(EXIT_REJECTED, (
                "RECORD REJECTED: model call(s) #" + ", #".join(str(n) for n in door.failed)
                + " failed. A recording may only contain successful calls; record again."
            ))
        if feeder.used < len(feeder.lines):
            run.say(f"replay: warning: the run used {feeder.used} of {len(feeder.lines)} scripted inputs "
                    f"(it ended with: {outcome})")
        run.say(f"replay: recorded {door.count} model calls; the run ended with: {outcome}")
        _finish(EXIT_OK)

    manifest = recording.manifest
    door.check_all_used()
    if feeder.used != manifest.get("inputs_consumed"):
        run.fatal(EXIT_INPUTS, (
            f"REPLAY FAILED: the recorded run used {manifest.get('inputs_consumed')} scripted inputs, "
            f"this run used {feeder.used}."
        ))
    if outcome != manifest.get("outcome"):
        run.fatal(EXIT_OUTCOME, (
            "REPLAY FAILED: the run ended differently from the recorded run.\n"
            f"  recorded: {manifest.get('outcome')}\n  live:     {outcome}"
        ))
    report = {
        "status": "ok",
        "calls_served": door.count,
        "inputs_consumed": feeder.used,
        "outcome": outcome,
        "transcript_sha256": transcript_sha,
        "final_state_sha256": final_state_sha,
        "transcript_matches_recording": transcript_sha == manifest.get("transcript_sha256"),
        "final_state_matches_recording": final_state_sha == manifest.get("final_state_sha256"),
        "first_pin_drift": door.pin_drift,
    }
    run.write_text(store.REPORT, store.dumps_pretty(report))
    if door.pin_drift is not None:
        drift = door.pin_drift
        changed = sorted(key for key in set(drift["recorded"] or {}) | set(drift["live"])
                         if (drift["recorded"] or {}).get(key) != drift["live"].get(key))
        run.say(f"replay: warning: pinned values drifted from the recording before call #{drift['call']} "
                f"({', '.join(changed)}). The requests still matched, but something read chance a "
                "different number of times; see first_pin_drift in report.json.")
    run.say(f"replay: OK, {door.count} model calls served from the recording, no network used")
    _finish(EXIT_OK)


def _finish(code: int) -> None:
    # Skip atexit hooks of the simulation: nothing may run after the snapshot was taken.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    main()

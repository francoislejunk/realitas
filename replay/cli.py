"""Command line: record a run, replay it offline, compare two replays, time a live run.

    python3 -m replay record <name>            # real model calls; needs REALITAS_AI_API_KEY
    python3 -m replay replay <name>            # no network; answers come from the recording
    python3 -m replay compare <run-a> <run-b>  # byte-compare transcripts and final states
    python3 -m replay live                     # real model calls; time and cost of every turn
    python3 -m replay timings <run-folder>     # offline: rebuild a live run's summary

The parent prepares an empty sandbox and a fixed environment, then runs
``python -m replay._child`` there. See docs/replay.md and docs/live-timing.md.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import (EXIT_INPUTS, EXIT_INTERRUPTED, EXIT_MEANING, EXIT_OK, EXIT_REJECTED, EXIT_SECRET, EXIT_SETUP,
               EXIT_TIMEOUT)
from . import live, store
from .redact import SecretScanner

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENTRY = "MAIN/redesigned_main.py"
DEFAULT_INPUTS = REPO_ROOT / "replay" / "walks" / "market_walk.txt"
DEFAULT_RECORDINGS = REPO_ROOT / "replay" / "recordings"
DEFAULT_RUNS = REPO_ROOT / "replay" / "runs"
DEFAULT_SEED = 1234
REPLAY_PLACEHOLDER_KEY = "replay-offline-placeholder"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Fixed settings for every child run. Image/video/viewer features are switched off
# (they call FAL over the network and start servers); pygame is blocked in the child.
FIXED_CHILD_ENV = {
    "PYTHONHASHSEED": "0",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "TZ": "UTC",
    # Terminal size and type: otherwise line wrapping follows whoever runs the tool.
    "COLUMNS": "120",
    "LINES": "40",
    "TERM": "dumb",
    "SDL_VIDEODRIVER": "dummy",
    "SDL_AUDIODRIVER": "dummy",
    "VIS_IMAGE_ENABLED": "0",
    "VIS_VIDEO_ENABLED": "0",
    "VIS_VIEWER_ENABLED": "0",
    "VIS_VIEWER_OPEN_BROWSER": "0",
}


class SetupError(Exception):
    pass


def child_env(sandbox: Path, api_key: str) -> dict:
    """The whole environment of the child: nothing else leaks in from the caller's shell."""
    python_path = [str(REPO_ROOT)]
    extra = os.environ.get("REPLAY_CHILD_PYTHONPATH", "").strip()
    if extra:
        python_path.extend(p for p in extra.split(os.pathsep) if p)
    env = dict(FIXED_CHILD_ENV)
    temp = sandbox / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env.update({
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(sandbox),
        "TMPDIR": str(temp),
        "PYTHONPATH": os.pathsep.join(python_path),
        key_env_name(): api_key,
    })
    return env


def key_env_name() -> str:
    """Name of the API key variable, from openrouter_config.AI_API_KEY_ENV (the one settings spot).

    Importing openrouter_config runs load_dotenv(override=True); the environment is put back
    exactly as it was, so .env never overrides what the caller exported.
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    saved = dict(os.environ)
    try:
        from openrouter_config import AI_API_KEY_ENV
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return AI_API_KEY_ENV


def ai_settings() -> dict:
    """Provider address and model from openrouter_config, with the same care for .env as key_env_name."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    saved = dict(os.environ)
    try:
        from openrouter_config import AI_BASE_URL, AI_MODEL
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return {"base_url": AI_BASE_URL, "model": AI_MODEL}


def _fresh_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def _replace_dir(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    source.rename(target)


def _resolve_entry(text: str) -> Path:
    path = Path(text)
    if not path.is_absolute():
        path = REPO_ROOT / path
    path = path.resolve()
    if not path.is_file():
        raise SetupError(f"entry script not found: {path}")
    return path


def _entry_label(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def _lore_source(choice: str, entry: Path) -> Optional[Path]:
    if choice == "none":
        return None
    if choice == "auto":
        configured = os.environ.get("REALITAS_RAG_STORAGE_DIR", "").strip()
        base = Path(configured) if configured else REPO_ROOT / "simulation_data" / "worldbuilding_rag"
        database = base / "worldbuilding" / "worldbuilding_database.json"
        if database.is_file():
            return database.resolve()
        if entry.name == "redesigned_main.py":
            raise SetupError(
                f"no lore database at {database}. Build it first with "
                "`python3 WORLD_BUILDER/realitas_lore.py`, or pass --lore DIR."
            )
        return None
    path = Path(choice)
    database = path / "worldbuilding" / "worldbuilding_database.json" if path.is_dir() else path
    if not database.is_file():
        raise SetupError(f"no lore database at {database}")
    return database.resolve()


def _api_key() -> str:
    name = key_env_name()
    key = os.environ.get(name, "").strip()
    env_file = REPO_ROOT / ".env"
    if not key and env_file.is_file():
        try:
            from dotenv import dotenv_values
        except ImportError:
            dotenv_values = None
        if dotenv_values is not None:
            key = (dotenv_values(env_file).get(name) or "").strip()
    if not key:
        raise SetupError(f"{name} is not set; export it (or put it in .env) before recording")
    return key


def _copy_checked(source: Path, target: Path, scanner: SecretScanner) -> None:
    data = source.read_bytes()
    problem = scanner.find(data.decode("utf-8", "replace"))
    if problem:
        raise SetupError(f"refusing to copy {source.name} into the recording: it contains {problem}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _spawn(*, mode: str, entry: Path, sandbox: Path, out: Path, inputs: Path, seed: int,
           api_key: str, recording: Optional[Path], realitas_paths: bool, quiet: bool,
           timeout: Optional[float] = None) -> int:
    command = [
        sys.executable, "-m", "replay._child",
        "--mode", mode, "--repo", str(REPO_ROOT), "--sandbox", str(sandbox), "--out", str(out),
        "--entry", str(entry), "--inputs", str(inputs), "--seed", str(seed),
    ]
    if recording is not None:
        command += ["--recording", str(recording)]
    if realitas_paths:
        command.append("--realitas-paths")
    if quiet:
        command.append("--quiet")
    try:
        return subprocess.run(command, cwd=str(sandbox), env=child_env(sandbox, api_key), timeout=timeout).returncode
    except subprocess.TimeoutExpired:  # subprocess.run has already killed the child
        return EXIT_TIMEOUT


def cmd_record(args) -> int:
    name = args.name
    if not _NAME.match(name):
        raise SetupError(f"recording name {name!r} may only use letters, digits, '.', '_' and '-'")
    recordings = Path(args.recordings_dir).resolve()
    runs = Path(args.runs_dir).resolve()
    final = recordings / name
    staging = recordings / f"{name}.partial"
    rejected = recordings / f"{name}.rejected"
    if final.exists() and not args.force:
        raise SetupError(f"recording {final} already exists; pass --force to replace it")

    entry = _resolve_entry(args.entry)
    inputs = Path(args.inputs).resolve()
    if not inputs.is_file():
        raise SetupError(f"scripted inputs not found: {inputs}")
    lore = _lore_source(args.lore, entry)
    api_key = _api_key()
    scanner = SecretScanner.from_environ(os.environ, extra=[api_key])

    _fresh_dir(staging)
    _copy_checked(inputs, staging / store.INPUTS, scanner)
    sandbox = runs / f"{name}-record" / "sandbox"
    _fresh_dir(sandbox)
    lore_info = None
    if lore is not None:
        _copy_checked(lore, staging / store.LORE_SNAPSHOT, scanner)
        _copy_checked(lore, sandbox / store.LORE_RELPATH, scanner)
        lore_info = {"file": store.LORE_SNAPSHOT, "sha256": store.sha256_file(lore)}

    realitas_paths = entry.name == "redesigned_main.py"
    code = _spawn(mode="record", entry=entry, sandbox=sandbox, out=staging, inputs=staging / store.INPUTS,
                  seed=args.seed, api_key=api_key, recording=None, realitas_paths=realitas_paths,
                  quiet=args.quiet)
    if code != EXIT_OK:
        _replace_dir(staging, rejected)
        reason = EXIT_MEANING.get(code, f"child exited with code {code}")
        (rejected / "REJECTED.txt").write_text(f"exit code {code}: {reason}\n", encoding="utf-8")
        print(f"replay: recording '{name}' was rejected ({reason}); partial files are in {rejected}",
              file=sys.stderr)
        return code

    info = json.loads((staging / store.RUN_INFO).read_text(encoding="utf-8"))
    (staging / store.RUN_INFO).unlink()
    calls_file = store.finalize_calls_file(staging)
    manifest = {
        "format": store.FORMAT,
        "name": name,
        "status": "ok",
        "entry": _entry_label(entry),
        "realitas_paths": realitas_paths,
        "calls": info["calls"],
        "calls_file": calls_file,
        "calls_sha256": store.sha256_file(staging / calls_file),
        "inputs_file": store.INPUTS,
        "inputs_total": info["inputs_total"],
        "inputs_consumed": info["inputs_consumed"],
        "outcome": info["outcome"],
        "pins": info["pins"],
        "pins_at_end": info["pins_at_end"],
        "lore": lore_info,
        "transcript_sha256": info["transcript_sha256"],
        "final_state_sha256": info["final_state_sha256"],
        "child_env": dict(FIXED_CHILD_ENV),
        "versions": info["versions"],
    }
    text = store.dumps_pretty(manifest)
    problem = scanner.find(text)
    if problem:
        _replace_dir(staging, rejected)
        print(f"replay: refusing to write {store.MANIFEST}: it contains {problem}", file=sys.stderr)
        return EXIT_SECRET
    (staging / store.MANIFEST).write_text(text, encoding="utf-8")
    _replace_dir(staging, final)
    if rejected.exists():
        shutil.rmtree(rejected)
    print(f"replay: recording saved to {final} ({info['calls']} model calls)", file=sys.stderr)
    return EXIT_OK


def _recording_dir(name: str, recordings: Path) -> Path:
    candidate = Path(name)
    if candidate.is_dir() and (candidate / store.MANIFEST).exists():
        return candidate.resolve()
    return recordings / name


def _next_run_dir(base: Path) -> Path:
    number = 1
    while (base / f"run-{number}").exists():
        number += 1
    return base / f"run-{number}"


def cmd_replay(args) -> int:
    recordings = Path(args.recordings_dir).resolve()
    runs = Path(args.runs_dir).resolve()
    directory = _recording_dir(args.name, recordings)
    try:
        recording = store.load_recording(directory)
    except store.RecordingRejected as exc:
        print(f"replay: {directory} cannot be replayed: {exc}", file=sys.stderr)
        return EXIT_REJECTED
    manifest = recording.manifest

    entry = _resolve_entry(args.entry or manifest["entry"])
    out = Path(args.out).resolve() if args.out else _next_run_dir(runs / directory.name)
    if out.exists() and any(out.iterdir()):
        raise SetupError(f"output folder {out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    sandbox = out / "sandbox"
    sandbox.mkdir()
    lore = manifest.get("lore")
    if lore:
        source = directory / lore["file"]
        if not source.is_file() or store.sha256_file(source) != lore["sha256"]:
            print(f"replay: the lore snapshot {source} is missing or damaged", file=sys.stderr)
            return EXIT_REJECTED
        target = sandbox / store.LORE_RELPATH
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    code = _spawn(mode="replay", entry=entry, sandbox=sandbox, out=out, inputs=directory / store.INPUTS,
                  seed=manifest["pins"]["seed"], api_key=REPLAY_PLACEHOLDER_KEY, recording=directory,
                  realitas_paths=bool(manifest.get("realitas_paths")), quiet=args.quiet)
    print(f"replay: {EXIT_MEANING.get(code, f'exit code {code}')}; outputs in {out}", file=sys.stderr)
    return code


def cmd_compare(args) -> int:
    same = True
    for name in (store.TRANSCRIPT, store.FINAL_STATE):
        left, right = Path(args.run_a) / name, Path(args.run_b) / name
        if not left.is_file() or not right.is_file():
            print(f"{name}: missing in one of the runs")
            same = False
        elif left.read_bytes() == right.read_bytes():
            print(f"{name}: identical")
        else:
            print(f"{name}: DIFFERENT")
            same = False
    return EXIT_OK if same else 1


def cmd_live(args) -> int:
    timings = Path(args.timings_dir).resolve()
    recordings = DEFAULT_RECORDINGS.resolve()
    if timings == recordings or recordings in timings.parents:
        raise SetupError(f"--timings-dir {timings} is inside {recordings}; a live run never writes recordings")
    if args.setup_inputs < 0:
        raise SetupError("--setup-inputs cannot be negative")
    if args.max_seconds <= 0 or args.target_seconds <= 0:
        raise SetupError("--max-seconds and --target-seconds must be greater than 0")
    entry = _resolve_entry(args.entry)
    inputs = Path(args.inputs).resolve()
    if not inputs.is_file():
        raise SetupError(f"scripted inputs not found: {inputs}")
    lore = _lore_source(args.lore, entry)
    api_key = _api_key()
    scanner = SecretScanner.from_environ(os.environ, extra=[api_key])
    settings = ai_settings()

    started = _dt.datetime.now(_dt.timezone.utc)
    run_dir = live.new_run_dir(timings, started, settings["model"])
    detail = run_dir / live.DETAIL
    sandbox = detail / "sandbox"
    sandbox.mkdir(parents=True)
    _copy_checked(inputs, detail / store.INPUTS, scanner)
    if lore is not None:
        _copy_checked(lore, sandbox / store.LORE_RELPATH, scanner)

    price_list = {"status": "skipped" if args.price_list == "skip" else "not read",
                  "base_url": settings["base_url"].rstrip("/"), "model": settings["model"],
                  "url": None, "fetched_at": None, "pricing": None, "rates": None, "error": None}
    meta = {
        "format": live.FORMAT,
        "started_at": started.replace(microsecond=0).isoformat(),
        "walk": inputs.name,
        "entry": _entry_label(entry),
        "inputs": store.read_inputs(detail / store.INPUTS),
        "setup_inputs": args.setup_inputs,
        "seed": args.seed,
        "target_seconds": args.target_seconds,
        "max_seconds": args.max_seconds,
        "ai": dict(settings, key_env=key_env_name()),
        "price_list": price_list,
        "child_env": dict(FIXED_CHILD_ENV),
    }
    live.write_meta(detail, meta, scanner)
    interrupted = False
    try:
        # Outside the child, so the network guard is not involved; a failed read only means
        # the next price source is used.
        if args.price_list == "fetch":
            print(f"replay: reading the price list at {settings['base_url'].rstrip('/')}/models", file=sys.stderr)
            meta["price_list"] = live.fetch_price_list(settings["base_url"], api_key, settings["model"],
                                                       transport=live.PRICE_LIST_TRANSPORT, mask=scanner.mask)
            print(f"replay: price list: {meta['price_list']['status']}"
                  + (f" ({meta['price_list']['error']})" if meta["price_list"].get("error") else ""), file=sys.stderr)
            live.write_meta(detail, meta, scanner)
        print(f"replay: live run of {inputs.name} against {settings['model']} at {settings['base_url']} "
              f"(paid model calls); results go to {run_dir}", file=sys.stderr)
        code = _spawn(mode="live", entry=entry, sandbox=sandbox, out=detail, inputs=detail / store.INPUTS,
                      seed=args.seed, api_key=api_key, recording=None,
                      realitas_paths=entry.name == "redesigned_main.py", quiet=args.quiet, timeout=args.max_seconds)
    except KeyboardInterrupt:  # Ctrl-C: subprocess.run has stopped the child; keep what was measured
        interrupted, code = True, EXIT_INTERRUPTED
        print("\nreplay: interrupted; saving what was measured so far", file=sys.stderr)
    meta["exit"] = {"code": code, "timed_out": code == EXIT_TIMEOUT, "interrupted": interrupted,
                    "finished_at": live.utc_now()}
    live.write_meta(detail, meta, scanner)

    result = live.build_result(run_dir, prices_path=Path(args.prices))
    live.write_result(run_dir, result, scanner)
    print(scanner.mask(live.format_summary(result)), end="")
    print(f"replay: saved {run_dir / live.RESULT} and {run_dir / live.SUMMARY}; to rebuild them later: "
          f"python3 -m replay timings {run_dir}", file=sys.stderr)
    if code != EXIT_OK:
        return code
    return EXIT_OK if result["status"] == "complete" else EXIT_INPUTS


def cmd_timings(args) -> int:
    run_dir = Path(args.run_dir).resolve()
    if not (run_dir / live.DETAIL / live.META).is_file():
        raise SetupError(f"{run_dir} is not a live timing folder (it has no {live.DETAIL}/{live.META})")
    result = live.build_result(run_dir, prices_path=Path(args.prices))
    scanner = SecretScanner.from_environ(os.environ)
    live.write_result(run_dir, result, scanner)
    print(scanner.mask(live.format_summary(result)), end="")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m replay", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="run for real and save every model call")
    record.add_argument("name", help="recording name; saved to replay/recordings/<name>/")
    record.add_argument("--entry", default=DEFAULT_ENTRY, help=f"script to run (default {DEFAULT_ENTRY})")
    record.add_argument("--inputs", default=str(DEFAULT_INPUTS), help="scripted inputs, one per line")
    record.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"random seed (default {DEFAULT_SEED})")
    record.add_argument("--lore", default="auto", help="lore database folder, 'auto' or 'none'")
    record.add_argument("--recordings-dir", default=str(DEFAULT_RECORDINGS))
    record.add_argument("--runs-dir", default=str(DEFAULT_RUNS), help="where the scratch sandbox goes")
    record.add_argument("--force", action="store_true", help="replace an existing recording")
    record.add_argument("--quiet", action="store_true", help="do not echo the run to the terminal")
    record.set_defaults(handler=cmd_record)

    play = commands.add_parser("replay", help="replay a recording offline")
    play.add_argument("name", help="recording name, or a path to a recording folder")
    play.add_argument("--entry", help="script to run instead of the recorded one (e.g. after a code change)")
    play.add_argument("--recordings-dir", default=str(DEFAULT_RECORDINGS))
    play.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    play.add_argument("--out", help="output folder (default replay/runs/<name>/run-N)")
    play.add_argument("--quiet", action="store_true", help="do not echo the run to the terminal")
    play.set_defaults(handler=cmd_replay)

    compare = commands.add_parser("compare", help="byte-compare two replay output folders")
    compare.add_argument("run_a")
    compare.add_argument("run_b")
    compare.set_defaults(handler=cmd_compare)

    timed = commands.add_parser("live", help="play a walk against the real model and time every turn (paid calls)")
    timed.add_argument("--entry", default=DEFAULT_ENTRY, help=f"script to run (default {DEFAULT_ENTRY})")
    timed.add_argument("--inputs", default=str(DEFAULT_INPUTS), help="scripted inputs, one per line "
                       "(default: the market walk); the last line ends the run")
    timed.add_argument("--setup-inputs", type=int, default=1,
                       help="scripted inputs before the first turn (default 1: the vessel choice)")
    timed.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"random seed (default {DEFAULT_SEED})")
    timed.add_argument("--lore", default="auto", help="lore database folder, 'auto' or 'none'")
    timed.add_argument("--timings-dir", default=str(live.DEFAULT_TIMINGS),
                       help="where the run folder goes (default replay/timings)")
    timed.add_argument("--prices", default=str(live.PRICES_FILE), help="price table (default replay/prices.json)")
    timed.add_argument("--price-list", choices=("fetch", "skip"), default="fetch",
                       help="read the provider's price list before the run (default fetch)")
    timed.add_argument("--target-seconds", type=float, default=live.TARGET_SECONDS,
                       help=f"turns slower than this are marked (default {live.TARGET_SECONDS:g})")
    timed.add_argument("--max-seconds", type=float, default=live.MAX_SECONDS,
                       help=f"stop the whole run after this long; results so far are kept (default {live.MAX_SECONDS:g})")
    timed.add_argument("--quiet", action="store_true", help="do not echo the run to the terminal")
    timed.set_defaults(handler=cmd_live)

    rebuild = commands.add_parser("timings", help="rebuild timings.json and summary.txt of a live run (offline)")
    rebuild.add_argument("run_dir", help="the live run folder, e.g. replay/timings/<stamp>_<model>")
    rebuild.add_argument("--prices", default=str(live.PRICES_FILE), help="price table (default replay/prices.json)")
    rebuild.set_defaults(handler=cmd_timings)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except SetupError as exc:
        print(f"replay: {exc}", file=sys.stderr)
        return EXIT_SETUP

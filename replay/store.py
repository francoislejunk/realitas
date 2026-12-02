"""Recording folder layout, loading and validation, and the final-state snapshot.

A recording is one folder:

    manifest.json        what was recorded and how chance was pinned
    calls.jsonl          one line per model call, in order (calls.jsonl.gz if over 10 MB)
    inputs.txt           the scripted inputs, one per line
    transcript.txt       everything the run printed (paths and addresses normalised)
    final_state.json     a digest of every file the run left in its sandbox
    seed/lore/...        lore database the run started from (Realitas only)
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple
from urllib.parse import quote

FORMAT = "realitas-replay/1"
GZIP_THRESHOLD_BYTES = 10 * 1024 * 1024

MANIFEST = "manifest.json"
CALLS_FILE = "calls.jsonl"
CALLS_GZ = "calls.jsonl.gz"
INPUTS = "inputs.txt"
TRANSCRIPT = "transcript.txt"
FINAL_STATE = "final_state.json"
RUN_INFO = "run.json"
ERROR_FILE = "error.txt"
REPORT = "report.json"
# Where the simulation reads its lore inside the sandbox ...
LORE_RELPATH = "simulation_data/worldbuilding_rag/worldbuilding/worldbuilding_database.json"
# ... and where the recording keeps its copy (not under a folder named
# simulation_data, which the repository's .gitignore excludes everywhere).
LORE_SNAPSHOT = "seed/lore/worldbuilding_database.json"

_SKIP_STATE_SUFFIXES = ("-journal", "-wal", "-shm")


class RecordingRejected(Exception):
    """The folder is not a recording that may be replayed."""


@dataclass
class Recording:
    directory: Path
    manifest: dict
    calls: List[dict]
    inputs: List[str]


def dumps_line(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def dumps_pretty(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_inputs(path: Path) -> List[str]:
    """One scripted input per line; the final newline does not add an empty input."""
    lines = Path(path).read_text(encoding="utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def finalize_calls_file(directory: Path, threshold: int = GZIP_THRESHOLD_BYTES) -> str:
    """Gzip calls.jsonl when it is larger than ``threshold``; return the file name kept."""
    directory = Path(directory)
    plain = directory / CALLS_FILE
    if not plain.exists():
        plain.write_text("", encoding="utf-8")
    if plain.stat().st_size <= threshold:
        return CALLS_FILE
    packed = directory / CALLS_GZ
    with open(plain, "rb") as src, open(packed, "wb") as raw:
        # mtime=0 and no file name keep the archive bytes reproducible.
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as dst:
            shutil.copyfileobj(src, dst)
    plain.unlink()
    return CALLS_GZ


def read_calls(directory: Path, name: str) -> List[dict]:
    path = Path(directory) / name
    if name.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]
    with open(path, "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def load_recording(directory: Path) -> Recording:
    """Load and validate a recording; raise RecordingRejected if it may not be replayed."""
    directory = Path(directory)
    manifest_path = directory / MANIFEST
    if not manifest_path.is_file():
        raise RecordingRejected(f"{directory} has no {MANIFEST}; it is not a finished recording")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise RecordingRejected(f"{MANIFEST} is not valid JSON: {exc}") from None
    if manifest.get("format") != FORMAT:
        raise RecordingRejected(f"unknown recording format {manifest.get('format')!r} (expected {FORMAT!r})")
    if manifest.get("status") != "ok":
        raise RecordingRejected(
            f"recording status is {manifest.get('status')!r}: {manifest.get('reject_reason') or 'no reason given'}"
        )

    calls_name = manifest.get("calls_file")
    if calls_name not in (CALLS_FILE, CALLS_GZ) or not (directory / calls_name).is_file():
        raise RecordingRejected(f"the calls file {calls_name!r} named in {MANIFEST} is missing")
    if sha256_file(directory / calls_name) != manifest.get("calls_sha256"):
        raise RecordingRejected(f"{calls_name} does not match the checksum in {MANIFEST}; the recording was edited or damaged")
    try:
        calls = read_calls(directory, calls_name)
    except ValueError as exc:
        raise RecordingRejected(f"{calls_name} is not valid JSON lines: {exc}") from None

    failed = [str(call.get("seq")) for call in calls if not call.get("ok")]
    if failed:
        raise RecordingRejected(
            "the recording contains failed model calls (#" + ", #".join(failed) + "); "
            "a recording must contain only successful calls, so record it again"
        )
    for number, call in enumerate(calls, 1):
        if call.get("seq") != number:
            raise RecordingRejected(f"call numbering is broken at line {number} of {calls_name}")
        if ("response" in call) == ("raised" in call):
            raise RecordingRejected(
                f"call #{number} must hold exactly one of 'response' or 'raised'; the recording is damaged"
            )
    if len(calls) != manifest.get("calls"):
        raise RecordingRejected(f"{MANIFEST} says {manifest.get('calls')} calls but {calls_name} holds {len(calls)}")

    inputs_path = directory / manifest.get("inputs_file", INPUTS)
    if not inputs_path.is_file():
        raise RecordingRejected(f"the scripted inputs file {inputs_path.name} is missing")
    return Recording(directory, manifest, calls, read_inputs(inputs_path))


class Normalizer:
    """Removes machine-specific text: sandbox/repo paths, object addresses and
    10+ digit integers (id() values are 10 digits on macOS, 14-15 on Linux)."""

    ADDRESS = re.compile(r"0x[0-9a-fA-F]{6,}")
    ADDRESS_PLACEHOLDER = "0x?"
    BIG_INTEGER = re.compile(r"(?<![0-9])[0-9]{10,}(?![0-9])")
    BIG_INTEGER_PLACEHOLDER = "<BIGINT>"

    def __init__(self, replacements: Iterable[Tuple[str, str]]):
        pairs = {}
        for literal, placeholder in replacements:
            if literal and literal not in pairs:
                pairs[literal] = placeholder
        self._pairs = sorted(pairs.items(), key=lambda item: len(item[0]), reverse=True)

    @classmethod
    def for_run(cls, *, sandbox: Path, repo: Path, out: Optional[Path] = None) -> "Normalizer":
        pairs = []
        for path, label in ((sandbox, "<SANDBOX>"), (out, "<OUT>"), (repo, "<REPO>")):
            if path is None:
                continue
            pairs.append((str(path), label))
            pairs.append((os.path.realpath(str(path)), label))
        for prefix, label in ((sys.prefix, "<PYTHON>"), (sys.base_prefix, "<PYTHON-BASE>")):
            pairs.append((prefix, label))
        return cls(pairs)

    def text(self, value: str) -> str:
        for literal, placeholder in self._pairs:
            value = value.replace(literal, placeholder)
        value = self.ADDRESS.sub(self.ADDRESS_PLACEHOLDER, value)
        return self.BIG_INTEGER.sub(self.BIG_INTEGER_PLACEHOLDER, value)

    def value(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {key: self.value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.value(item) for item in value]
        return value


def snapshot_tree(root: Path, normalizer: Normalizer, sqlite_connect: Callable) -> dict:
    """Digest every file under ``root``: SQLite files by their SQL dump, text files after
    normalisation, everything else by raw bytes. Sorted, so the result is stable."""
    root = Path(root)
    files = {}
    for current, dirs, names in os.walk(str(root)):
        dirs.sort()
        for name in sorted(names):
            if name.endswith(_SKIP_STATE_SUFFIXES):
                continue
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            data = path.read_bytes()
            kind, digest = "binary", sha256_bytes(data)
            if data.startswith(b"SQLite format 3\x00"):
                dumped = _sqlite_dump(path, sqlite_connect)
                if dumped is not None:
                    kind, digest = "sqlite", sha256_bytes(normalizer.text(dumped).encode("utf-8"))
            else:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
                if text is not None:
                    kind, digest = "text", sha256_bytes(normalizer.text(text).encode("utf-8"))
            files[relative] = {"kind": kind, "sha256": digest}
    return {"files": files}


def _sqlite_dump(path: Path, sqlite_connect: Callable) -> Optional[str]:
    try:
        connection = sqlite_connect("file:" + quote(str(path)) + "?mode=ro", uri=True)
    except Exception:
        return None
    try:
        return "\n".join(connection.iterdump())
    except Exception:
        return None
    finally:
        connection.close()

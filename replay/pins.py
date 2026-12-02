"""Pin every source of chance the simulation reads, so a run can be repeated exactly.

The child process installs these pins before the simulation is imported, in
both RECORD and REPLAY, so the simulation sees the same random numbers, clock
readings, ids and file orders in both modes.

Reads made on behalf of the HTTP stack (openai, httpx2 and friends) keep the
real clock, real ids and a private random generator. Those reads only happen
while recording; if they consumed pinned values, every value the simulation
sees afterwards would shift between RECORD and REPLAY. "On behalf of the HTTP
stack" means: inside the model-call door's real API call (see
``transport_window``), or with a transport package as the nearest caller.

Sources pinned here (the others live in _child.py and cli.py):
- global ``random`` (seeded), ``random.Random()`` without a seed, ``random.SystemRandom``
- numpy's global generator, ``default_rng()`` and ``RandomState()`` without a seed
- ``os.urandom``, the ``secrets`` module and ``tempfile`` names (seeded bytes)
- ``uuid.uuid4`` / ``uuid.uuid1``
- ``time.time``/``monotonic``/``perf_counter``/... and ``localtime``/``strftime`` without arguments
- ``time.sleep`` (advances the pinned clock; really sleeps only while recording)
- ``datetime.datetime.now``/``utcnow``/``today`` and ``datetime.date.today``
- SQLite's own clock: ``datetime/date/time/julianday/unixepoch('now')``,
  ``strftime(..., 'now')`` and ``CURRENT_TIMESTAMP/DATE/TIME``
- directory listing order (``os.listdir``/``os.scandir``, and so glob and pathlib)
- Realitas files kept next to the repo via ``__file__`` (worldbuilding_helpers.py)
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import os
import random
import sqlite3
import sys
import threading
import time
import types
import uuid
from pathlib import Path
from typing import Optional

_RealRandom = random.Random
_real_datetime = _dt.datetime
_real_date = _dt.date
_REAL_TIME = {
    name: getattr(time, name)
    for name in (
        "time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns",
        "process_time", "process_time_ns", "thread_time", "thread_time_ns",
        "localtime", "gmtime", "ctime", "asctime", "strftime", "sleep",
    )
    if hasattr(time, name)
}
_real_uuid4 = uuid.uuid4
_real_uuid1 = uuid.uuid1
_real_listdir = os.listdir
_real_scandir = os.scandir
_real_urandom = os.urandom
real_sqlite_connect = sqlite3.connect
# The real clock, for the live timing (replay/live.py); the simulation keeps the pinned one.
real_perf_counter = time.perf_counter

CLOCK_START = "2026-01-01T09:00:00+00:00"
CLOCK_STEP_NS = 1_000_000
MONOTONIC_BASE_NS = 1_000 * 10**9

# SQLite date functions and the argument position that may say 'now'.
SQLITE_NOW_FUNCTIONS = {"datetime": 0, "date": 0, "time": 0, "julianday": 0, "unixepoch": 0, "strftime": 1}
# CURRENT_TIMESTAMP and friends are zero-argument built-in functions in SQLite.
SQLITE_CURRENT_FUNCTIONS = {"current_timestamp": "datetime", "current_date": "date", "current_time": "time"}

_transport = threading.local()


def in_transport() -> bool:
    """True while this thread is inside the door's real API call (recording only)."""
    return getattr(_transport, "depth", 0) > 0


@contextlib.contextmanager
def transport_window():
    """Mark the real API call: reads made in here keep real values and sockets are allowed."""
    _transport.depth = getattr(_transport, "depth", 0) + 1
    try:
        yield
    finally:
        _transport.depth -= 1

# Packages whose own clock/id/random reads stay real (they only run while recording).
TRANSPORT_PACKAGES = (
    "openai", "httpx2", "httpcore2", "httpx", "httpcore", "anyio", "h11", "h2",
    "sniffio", "truststore", "certifi", "idna", "jiter", "distro",
)
_SITE_MARKERS = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)

_active: Optional["Pins"] = None


class StackClassifier:
    """Tells whether a read comes from the simulation (pinned) or the HTTP stack (real).

    Walks outwards from the caller: the first frame that belongs to a transport
    package or to this replay package means "real"; the first frame in the
    repository means "pinned". Standard-library and other third-party frames
    are skipped, so e.g. logging timestamps follow whoever logged.
    """

    def __init__(self, repo_root, own_dir):
        repo = os.path.join(str(repo_root), "")
        repo_real = os.path.join(os.path.realpath(str(repo_root)), "")
        self._repo = tuple({repo, repo_real})
        self._own_dirs = {str(own_dir), os.path.realpath(str(own_dir))}
        prefixes = []
        for name in TRANSPORT_PACKAGES:
            module = sys.modules.get(name)
            path = getattr(module, "__file__", None)
            if path:
                prefixes.append(os.path.join(os.path.dirname(path), ""))
                prefixes.append(os.path.join(os.path.dirname(os.path.realpath(path)), ""))
        self._transport = tuple(prefixes)

    def wants_real(self, depth: int = 2) -> bool:
        if in_transport():
            return True
        try:
            frame = sys._getframe(depth)
        except ValueError:
            return False
        while frame is not None:
            filename = frame.f_code.co_filename
            if self._transport and filename.startswith(self._transport):
                return True
            if not any(marker in filename for marker in _SITE_MARKERS) and filename.startswith(self._repo):
                return os.path.dirname(filename) in self._own_dirs
            frame = frame.f_back
        return False


class PinnedClock:
    """A clock that starts at CLOCK_START and moves CLOCK_STEP_NS per reading plus slept time."""

    def __init__(self, really_sleep: bool, start: str = CLOCK_START, step_ns: int = CLOCK_STEP_NS):
        self.start = start
        self.start_ns = int(_real_datetime.fromisoformat(start).timestamp()) * 10**9
        self.step_ns = step_ns
        self.really_sleep = really_sleep
        self.reads = 0
        self.slept_ns = 0
        self._lock = threading.Lock()

    def _advance(self) -> int:
        with self._lock:
            self.reads += 1
            return self.reads * self.step_ns + self.slept_ns

    def epoch_ns(self) -> int:
        return self.start_ns + self._advance()

    def epoch(self) -> float:
        return self.epoch_ns() / 1e9

    def monotonic_ns(self) -> int:
        return MONOTONIC_BASE_NS + self._advance()

    def monotonic(self) -> float:
        return self.monotonic_ns() / 1e9

    def sleep(self, seconds) -> None:
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        with self._lock:
            self.slept_ns += int(round(seconds * 1e9))
        if self.really_sleep:
            _REAL_TIME["sleep"](seconds)


def _datetime_from_ns(cls, epoch_ns: int, tz):
    seconds, rest = divmod(epoch_ns, 10**9)
    base = _real_datetime.fromtimestamp(seconds, tz)
    return cls(base.year, base.month, base.day, base.hour, base.minute, base.second,
               rest // 1000, base.tzinfo, fold=base.fold)


class _FakeDatetimeMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _real_datetime)

    def __subclasscheck__(cls, subclass):
        return issubclass(subclass, _real_datetime)


class _FakeDateMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _real_date)

    def __subclasscheck__(cls, subclass):
        return issubclass(subclass, _real_date)


class FakeDatetime(_real_datetime, metaclass=_FakeDatetimeMeta):
    """datetime.datetime whose now()/utcnow()/today() read the pinned clock."""

    @classmethod
    def now(cls, tz=None):
        pins = _active
        if pins is None or pins.classifier.wants_real():
            return _real_datetime.now(tz)
        return _datetime_from_ns(cls, pins.clock.epoch_ns(), tz)

    @classmethod
    def utcnow(cls):
        pins = _active
        if pins is None or pins.classifier.wants_real():
            return _real_datetime.now(_dt.timezone.utc).replace(tzinfo=None)
        return _datetime_from_ns(cls, pins.clock.epoch_ns(), _dt.timezone.utc).replace(tzinfo=None)

    @classmethod
    def today(cls):
        pins = _active
        if pins is None or pins.classifier.wants_real():
            return _real_datetime.today()
        return _datetime_from_ns(cls, pins.clock.epoch_ns(), None)


class FakeDate(_real_date, metaclass=_FakeDateMeta):
    """datetime.date whose today() reads the pinned clock."""

    @classmethod
    def today(cls):
        pins = _active
        if pins is None or pins.classifier.wants_real():
            return _real_date.today()
        moment = _datetime_from_ns(_real_datetime, pins.clock.epoch_ns(), None)
        return cls(moment.year, moment.month, moment.day)


class PinnedRandom(_RealRandom):
    """random.Random whose unseeded instances get a seed derived from the run seed."""

    def seed(self, a=None, version=2):
        # Generators made by the HTTP stack (recording only) stay unseeded so they
        # do not consume a derived seed the simulation would otherwise get.
        if a is None and _active is not None and not _active.classifier.wants_real():
            a = _active.derive_seed("random.Random")
        super().seed(a, version)


class PinnedSystemRandom(PinnedRandom):
    """Seeded stand-in for random.SystemRandom, which cannot be seeded at all."""


class _SortedScandir:
    """os.scandir() result with entries sorted by name; usable as iterator and context manager."""

    def __init__(self, iterator):
        with iterator:
            self._entries = sorted(iterator, key=lambda entry: entry.name)
        self._iter = iter(self._entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iter)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        self._iter = iter(())


class Pins:
    def __init__(self, *, seed: int, repo_root, own_dir, really_sleep: bool):
        self.seed = int(seed)
        self.classifier = StackClassifier(repo_root, own_dir)
        self.clock = PinnedClock(really_sleep=really_sleep)
        self.uuids = 0
        self.derived_seeds = 0
        self.urandom_bytes = 0
        self.numpy = False
        self._lock = threading.Lock()
        self._urandom_rng = _RealRandom(self._mix("urandom"))
        self._uuid_rng = _RealRandom(self._mix("uuid"))
        self.private_rng = _RealRandom(self._mix("transport"))

    def _mix(self, label: str, number: int = 0) -> int:
        digest = hashlib.sha256(f"{self.seed}:{label}:{number}".encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big")

    def derive_seed(self, label: str) -> int:
        """A fresh, deterministic seed for a generator the code created without one."""
        with self._lock:
            self.derived_seeds += 1
            number = self.derived_seeds
        return self._mix(label, number)

    def _next_uuid_int(self) -> int:
        with self._lock:
            self.uuids += 1
            return self._uuid_rng.getrandbits(128)

    # -- installers -------------------------------------------------------------------

    def install_random(self) -> None:
        random.seed(self.seed)
        seed_global = random._inst.seed

        def seed(a=None, version=2):
            if a is None:
                a = self.derive_seed("random.seed")
            seed_global(a, version)

        random.seed = seed
        random.Random = PinnedRandom
        random.SystemRandom = PinnedSystemRandom

    def isolate_transport_random(self) -> None:
        """Give the HTTP stack its own generator (openai draws retry jitter from it)."""
        shared = random._inst
        method_types = (types.MethodType, types.BuiltinMethodType)
        for name, module in list(sys.modules.items()):
            if module is None or name.split(".")[0] not in TRANSPORT_PACKAGES:
                continue
            for attr, value in list(vars(module).items()):
                # type() only: openai keeps lazy-import proxies that load on any attribute access.
                if type(value) not in method_types or value.__self__ is not shared:
                    continue
                if hasattr(self.private_rng, value.__name__):
                    setattr(module, attr, getattr(self.private_rng, value.__name__))

    def install_numpy(self) -> None:
        np = sys.modules.get("numpy")
        if np is None:
            return
        nprandom = np.random
        real_default_rng = nprandom.default_rng
        real_seed = nprandom.seed
        real_seed(self._mix("numpy") % 2**32)

        def default_rng(seed=None):
            if seed is None:
                seed = self.derive_seed("numpy.default_rng")
            return real_default_rng(seed)

        def seed(seed=None):
            if seed is None:
                seed = self.derive_seed("numpy.seed") % 2**32
            return real_seed(seed)

        nprandom.default_rng = default_rng
        nprandom.seed = seed
        try:
            pins = self

            class PinnedRandomState(nprandom.RandomState):
                def __init__(self, seed=None):
                    if seed is None:
                        seed = pins.derive_seed("numpy.RandomState") % 2**32
                    super().__init__(seed)

            nprandom.RandomState = PinnedRandomState
        except Exception:  # a numpy build that forbids subclassing keeps its own RandomState
            pass
        self.numpy = True

    def install_uuid(self) -> None:
        classifier = self.classifier

        def uuid4():
            if classifier.wants_real():
                return _real_uuid4()
            return uuid.UUID(int=self._next_uuid_int(), version=4)

        def uuid1(node=None, clock_seq=None):
            if classifier.wants_real():
                return _real_uuid1(node, clock_seq)
            return uuid.UUID(int=self._next_uuid_int(), version=1)

        uuid.uuid4 = uuid4
        uuid.uuid1 = uuid1

    def install_time(self) -> None:
        clock, classifier, real = self.clock, self.classifier, _REAL_TIME

        def local(seconds=None):
            return real["localtime"](clock.epoch() if seconds is None else seconds)

        fakes = {
            "time": clock.epoch,
            "time_ns": clock.epoch_ns,
            "monotonic": clock.monotonic,
            "monotonic_ns": clock.monotonic_ns,
            "perf_counter": clock.monotonic,
            "perf_counter_ns": clock.monotonic_ns,
            "process_time": clock.monotonic,
            "process_time_ns": clock.monotonic_ns,
            "thread_time": clock.monotonic,
            "thread_time_ns": clock.monotonic_ns,
            "localtime": local,
            "gmtime": lambda seconds=None: real["gmtime"](clock.epoch() if seconds is None else seconds),
            "ctime": lambda seconds=None: real["ctime"](clock.epoch() if seconds is None else seconds),
            "asctime": lambda t=None: real["asctime"](local() if t is None else t),
            "strftime": lambda fmt, t=None: real["strftime"](fmt, local() if t is None else t),
            "sleep": clock.sleep,
        }

        def pinned(name, fake):
            real_fn = real[name]

            def wrapper(*args, **kwargs):
                if classifier.wants_real():
                    return real_fn(*args, **kwargs)
                return fake(*args, **kwargs)

            wrapper.__name__ = name
            wrapper.__qualname__ = name
            return wrapper

        for name, fake in fakes.items():
            if name in real:
                setattr(time, name, pinned(name, fake))

    def install_datetime(self) -> None:
        _dt.datetime = FakeDatetime
        _dt.date = FakeDate
        sqlite3.register_adapter(FakeDatetime, lambda value: value.isoformat(" "))
        sqlite3.register_adapter(FakeDate, lambda value: value.isoformat())

    def _pinned_bytes(self, count: int) -> bytes:
        with self._lock:
            self.urandom_bytes += count
            return self._urandom_rng.randbytes(count)

    def install_entropy(self) -> None:
        """os.urandom, secrets and tempfile names draw from seeded generators."""
        classifier = self.classifier

        def urandom(count):
            if classifier.wants_real():
                return _real_urandom(count)
            return self._pinned_bytes(count)

        os.urandom = urandom

        import secrets
        import tempfile

        def token_bytes(nbytes=None):
            count = secrets.DEFAULT_ENTROPY if nbytes is None else nbytes
            if classifier.wants_real():
                return _real_urandom(count)
            return self._pinned_bytes(count)

        generator = PinnedSystemRandom(self._mix("secrets"))
        secrets._sysrand = generator
        secrets.randbits = generator.getrandbits
        secrets.choice = generator.choice
        secrets.token_bytes = token_bytes
        # tempfile builds its name generator lazily from tempfile._Random.
        tempfile._Random = PinnedRandom
        tempfile._name_sequence = None
        tempfile.tempdir = None

    def install_sqlite(self) -> None:
        """Answer every form of SQLite's 'now' from the pinned clock on every new connection."""
        clock = self.clock
        helper = real_sqlite_connect(":memory:", check_same_thread=False)
        helper_lock = threading.Lock()

        def pinned_now() -> str:
            moment = _datetime_from_ns(_real_datetime, clock.epoch_ns(), _dt.timezone.utc)
            return moment.strftime("%Y-%m-%d %H:%M:%S.") + f"{moment.microsecond // 1000:03d}"

        def ask_helper(function: str, values):
            query = f"SELECT {function}(" + ", ".join(["?"] * len(values)) + ")"
            with helper_lock:
                return helper.execute(query, values).fetchone()[0]

        def now_function(function: str, position: int):
            def call(*args):
                values = list(args)
                if len(values) == position:  # e.g. date() or strftime('%Y'): 'now' is implied
                    values.append("now")
                if len(values) > position and isinstance(values[position], str) \
                        and values[position].strip().lower() == "now":
                    values[position] = pinned_now()
                return ask_helper(function, values)

            return call

        def current_function(function: str):
            return lambda: ask_helper(function, [pinned_now()])

        def connect(*args, **kwargs):
            connection = real_sqlite_connect(*args, **kwargs)
            try:
                # Lets the overrides run inside column DEFAULT expressions.
                connection.execute("PRAGMA trusted_schema = ON")
            except sqlite3.Error:
                pass
            for function, position in SQLITE_NOW_FUNCTIONS.items():
                connection.create_function(function, -1, now_function(function, position))
            for keyword, function in SQLITE_CURRENT_FUNCTIONS.items():
                connection.create_function(keyword, 0, current_function(function))
            return connection

        sqlite3.connect = connect
        if hasattr(sqlite3, "dbapi2"):
            sqlite3.dbapi2.connect = connect

    def install_listing(self) -> None:
        def listdir(*args):
            return sorted(_real_listdir(*args))

        def scandir(*args):
            return _SortedScandir(_real_scandir(*args))

        os.listdir = listdir
        os.scandir = scandir

    # -- reporting --------------------------------------------------------------------

    def describe(self) -> dict:
        return {
            "seed": self.seed,
            "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
            "clock": {"start": self.clock.start, "step_ns": self.clock.step_ns, "tz": "UTC"},
            "uuid": "uuid4/uuid1 drawn from a generator seeded with sha256(seed:'uuid')",
            "urandom": "os.urandom/secrets drawn from generators seeded with sha256(seed:'urandom'/'secrets')",
            "numpy": self.numpy,
        }

    def counters(self) -> dict:
        state = repr(random._inst.getstate()).encode("utf-8")
        return {
            "clock_reads": self.clock.reads,
            "slept_ns": self.clock.slept_ns,
            "uuids": self.uuids,
            "derived_seeds": self.derived_seeds,
            "urandom_bytes": self.urandom_bytes,
            "random_state": hashlib.sha256(state).hexdigest()[:16],
        }


def install_all(*, seed: int, repo_root, own_dir, really_sleep: bool) -> Pins:
    """Install every pin. Import the HTTP stack (and numpy) before calling this."""
    global _active
    pins = Pins(seed=seed, repo_root=repo_root, own_dir=own_dir, really_sleep=really_sleep)
    _active = pins
    pins.install_random()
    pins.isolate_transport_random()
    pins.install_numpy()
    pins.install_entropy()
    pins.install_uuid()
    pins.install_time()
    pins.install_datetime()
    pins.install_sqlite()
    pins.install_listing()
    return pins


def pin_realitas_paths(sandbox) -> None:
    """worldbuilding_helpers keeps two registries next to the repo (via __file__);
    point them into the sandbox so earlier runs on the machine cannot leak in."""
    import worldbuilding_helpers as helpers

    base = Path(sandbox) / "simulation_data"
    helpers._generated_cities_registry_path = lambda: base / "generated_cities.json"
    helpers._common_place_types_registry_path = lambda: base / "common_place_types.json"

"""Shared set-up for the safety-net tests (Realitas card #20).

Every safety-net test runs fully offline:

- No real model client: OpenRouterConfig.create_client is replaced by a
  function that refuses, and the AI key variables are removed. Model answers
  come from FakeClient, either typed in the test or taken from the recorded
  market walk (replay/recordings/market-walk), which is only read, or from
  answers frozen from the pre-#369 walk (frozen_walk_answers.json). Every
  refusal (a client requested, or more FakeClient calls than scripted) is
  recorded in REFUSALS, and the test fails in its cleanup if any happened,
  even when the simulation's own "except Exception" swallowed the error. A
  test that expects refusals says so with expect_refusals(n).
- No network: socket connect/send and name lookups raise OSError.
- No chance: random is seeded (and its state restored afterwards), and dice
  are patched where a test needs them.
- No litter: each test runs in its own temporary working directory, because
  several modules write to simulation_data/ relative to the working directory.

If a third-party package the simulation imports is not installed (for example
openai on a bare python3), a small stand-in is used so the simulation's own
logic can still be tested. The stand-in openai client refuses to be built.
STAND_INS lists what was stood in for, and a warning names it; with
requirements.txt installed it is empty and the real packages are used.
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import random
import re
import shutil
import socket
import sys
import tempfile
import time
import traceback
import types
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

LIVE_MAIN = REPO / "MAIN" / "redesigned_main.py"
MARKET_WALK = REPO / "replay" / "recordings" / "market-walk"
FROZEN_WALK = Path(__file__).resolve().parent / "frozen_walk_answers.json"
KEY_VARIABLES = ("REALITAS_AI_API_KEY", "OPENROUTER_API_KEY")
SEED = 20261202
STAND_INS: List[str] = []
REFUSALS: List[str] = []


class NoRealModel(AssertionError):
    """Something tried to build a real model client."""


def _record_refusal(what: str) -> None:
    """Remember a refused model call, with the first caller outside this helper and mock."""
    here = os.path.abspath(__file__)
    mock_file = os.path.join("unittest", "mock.py")
    frames = [frame for frame in traceback.extract_stack()[:-1]
              if os.path.abspath(frame.filename) != here and mock_file not in frame.filename]
    where = f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "an unknown caller"
    REFUSALS.append(f"{what} (called from {where})")


def refuse_client(*args, **kwargs):
    _record_refusal("a real model client was requested")
    raise NoRealModel("safety net: a real model client was requested")


def _install_stand_ins() -> None:
    try:
        import openai  # noqa: F401
    except ImportError:
        module = types.ModuleType("openai")

        class OpenAI:
            def __init__(self, *args, **kwargs):
                refuse_client()

        class AuthenticationError(Exception):
            pass

        class RateLimitError(Exception):
            pass

        module.OpenAI = OpenAI
        module.AuthenticationError = AuthenticationError
        module.RateLimitError = RateLimitError
        sys.modules["openai"] = module
        STAND_INS.append("openai")
    try:
        import dotenv  # noqa: F401
    except ImportError:
        module = types.ModuleType("dotenv")
        module.load_dotenv = lambda *args, **kwargs: False
        module.dotenv_values = lambda *args, **kwargs: {}
        sys.modules["dotenv"] = module
        STAND_INS.append("python-dotenv")


def _load_openrouter_config():
    """openrouter_config runs load_dotenv(override=True); keep any local .env out."""
    saved = dict(os.environ)
    try:
        import openrouter_config
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return openrouter_config


_install_stand_ins()
if STAND_INS:
    warnings.warn(
        f"safety net: stand-ins used for missing packages: {', '.join(STAND_INS)} "
        "(install requirements.txt to test against the real ones)",
        RuntimeWarning,
    )
oc = _load_openrouter_config()


def _blocked(what: str):
    def refuse(*args, **kwargs):
        raise OSError(f"safety net: network use blocked ({what})")
    return refuse


class SafetyNetCase(unittest.TestCase):
    """Base class: offline, seeded, in a scratch working directory."""

    def setUp(self):
        # Registered first, so it runs last, after everything else is undone.
        self._refusals_seen = len(REFUSALS)
        self._refusals_expected = 0
        self.addCleanup(self._check_refusals)

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.dict(os.environ))
        for name in KEY_VARIABLES:
            os.environ.pop(name, None)
        stack.enter_context(mock.patch.object(oc.OpenRouterConfig, "create_client", side_effect=refuse_client))
        for name in ("connect", "connect_ex", "sendto", "sendmsg"):
            if hasattr(socket.socket, name):
                stack.enter_context(mock.patch.object(socket.socket, name, _blocked(f"socket.{name}")))
        for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
            stack.enter_context(mock.patch.object(socket, name, _blocked(f"socket.{name}")))
        stack.enter_context(mock.patch.object(time, "sleep", lambda *args, **kwargs: None))
        self.addCleanup(random.setstate, random.getstate())
        random.seed(SEED)

        self.scratch = Path(tempfile.mkdtemp(prefix="safety-net-"))
        old_cwd = os.getcwd()
        os.chdir(self.scratch)
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.addCleanup(os.chdir, old_cwd)

        from actor_sheet import ActorSheet
        ActorSheet.clear_registry()
        self.addCleanup(ActorSheet.clear_registry)

    def expect_refusals(self, count: int) -> None:
        """This test expects exactly `count` refused model calls."""
        self._refusals_expected = count

    def _check_refusals(self):
        refused = REFUSALS[self._refusals_seen:]
        if len(refused) != self._refusals_expected:
            self.fail(f"safety net: expected {self._refusals_expected} refused model call(s), "
                      f"got {len(refused)}:\n" + "\n".join(refused))

    def model_client(self, client):
        """Let code that calls OpenRouterConfig.create_client() get this fake instead."""
        patch = mock.patch.object(oc.OpenRouterConfig, "create_client", return_value=client)
        patch.start()
        self.addCleanup(patch.stop)
        return client


class FakeClient:
    """Duck-typed client.chat.completions.create that answers from a script.

    Each answer is a string (the content), a dict with content and
    reasoning_content, or an exception to raise.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: List[Dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        if not self.answers:
            _record_refusal("FakeClient: the code made more model calls than the test scripted")
            raise AssertionError("FakeClient: the code made more model calls than the test scripted")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, str):
            answer = {"content": answer}
        message = SimpleNamespace(content=answer.get("content"), reasoning_content=answer.get("reasoning_content"))
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    def prompt(self, index: int = -1) -> str:
        return "\n".join(m.get("content") or "" for m in self.requests[index]["messages"])


_recording = None


def market_walk():
    """The recorded market walk, loaded and checksum-checked by the replay tool."""
    global _recording
    if _recording is None:
        from replay.store import load_recording
        _recording = load_recording(MARKET_WALK)
    return _recording


def recorded_answer(caller_file: str, caller_function: str, *prompt_contains: str) -> Dict[str, Any]:
    """The model's recorded answer to the one call from this file/function whose prompt holds all the texts."""
    return _answer_from(market_walk().calls, "recorded", "was the market walk re-recorded?",
                        caller_file, caller_function, *prompt_contains)


def frozen_answer(caller_file: str, caller_function: str, *prompt_contains: str) -> Dict[str, Any]:
    """Like recorded_answer, from the answers frozen from the pre-#369 walk (commit 2673674).

    The current recording no longer reaches these steps; see "about" in FROZEN_WALK.
    """
    calls = json.loads(FROZEN_WALK.read_text(encoding="utf-8"))["calls"]
    return _answer_from(calls, "frozen", f"see {FROZEN_WALK.name}",
                        caller_file, caller_function, *prompt_contains)


def _answer_from(calls, kind: str, hint: str, caller_file: str, caller_function: str,
                 *prompt_contains: str) -> Dict[str, Any]:
    matches = []
    for call in calls:
        caller = call.get("caller") or {}
        if caller.get("file") != caller_file or caller.get("function") != caller_function:
            continue
        prompt = "\n".join(m.get("content") or "" for m in call["request"]["messages"])
        if all(text in prompt for text in prompt_contains):
            matches.append(call)
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one {kind} call from {caller_file}:{caller_function} with {prompt_contains!r}, "
            f"found {len(matches)}; {hint}"
        )
    message = matches[0]["response"]["choices"][0]["message"]
    return {
        "seq": matches[0]["seq"],
        "content": message.get("content"),
        "reasoning_content": message.get("reasoning_content"),
    }


def make_actor(name: str, *, user: bool = False, swiftness: int = 3, sociability: int = 3, sturdiness: int = 3,
               smarts: int = 3, shadow: int = 3, skills: Optional[Dict[str, int]] = None,
               endowments: Optional[Dict[str, int]] = None, goals: Optional[List[str]] = None,
               money: int = 5000, personality: Optional[Dict[str, str]] = None):
    from actor_sheet import ActorSheet, SFactors
    from actors import NonUserActor, UserActor
    sheet = ActorSheet(
        name=name,
        s_factors=SFactors(swiftness, sociability, sturdiness, smarts, shadow),
        personality_traits=dict(personality or {}),
        goals=list(goals or []),
        skills=dict(skills or {}),
        endowments=dict(endowments or {}),
        initial_money=money,
        is_user_actor=user,
    )
    return UserActor(sheet) if user else NonUserActor(sheet)


def live_source() -> str:
    return LIVE_MAIN.read_text(encoding="utf-8")


def live_definitions(*names: str, **inject):
    """Load top-level functions/classes from the live entry, MAIN/redesigned_main.py.

    Importing the whole 22k-line script would import most of the simulation, so
    only the named definitions are compiled (with their real line numbers) into
    a namespace holding the globals they use. Returns (definitions, namespace);
    the functions look their globals up in that namespace, so tests may patch it.
    """
    tree = ast.parse(live_source(), filename=str(LIVE_MAIN))
    found = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names:
            found[node.name] = node  # a later definition wins, as at run time
    missing = [name for name in names if name not in found]
    if missing:
        raise AssertionError(f"not defined at top level of MAIN/redesigned_main.py any more: {missing}")
    from color_utils import Color
    from location_distance_tracker import get_location_tracker
    namespace = {
        "__name__": "_safety_net_live_main",
        "Color": Color,
        "get_location_tracker": get_location_tracker,
        "SUPPRESS_DEBUG": True,
        "Optional": Optional, "List": List, "Dict": Dict, "Any": Any, "Tuple": Tuple,
        "os": os, "re": re, "json": json, "time": time, "random": random,
    }
    namespace.update(inject)
    module = ast.Module(body=[found[name] for name in names], type_ignores=[])
    exec(compile(module, str(LIVE_MAIN), "exec"), namespace)
    return SimpleNamespace(**{name: namespace[name] for name in names}), namespace


@contextlib.contextmanager
def quiet():
    """Swallow the simulation's console output; yields the captured text buffer."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        yield buffer

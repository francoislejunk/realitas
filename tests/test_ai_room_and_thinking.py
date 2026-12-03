"""Tests for the thinking room and the private thinking log (cards #389, #390, #392).

Every model call here goes through the real openai client, built by
openrouter_config.create_client(), over a fake HTTP transport: no network, no
real key and no real model are involved. The log goes to a scratch folder.

    python3 -m pytest -p no:cacheprovider -q tests/test_ai_room_and_thinking.py
"""
import contextlib
import datetime
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

FAKE_KEY = "rfl-" + "f4k3" * 12
# Like tests/test_replay.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
CREATED = 1796256000  # the provider's time stamp in every fake answer
THINKING = "We need to write a 2-3 sentence scene description. Need to keep it grounded."
THIS_FILE = "tests/test_ai_room_and_thinking.py"


def _import_without_dotenv(load):
    """openrouter_config runs load_dotenv(override=True); keep a local .env out of the tests."""
    saved = dict(os.environ)
    try:
        return load()
    finally:
        os.environ.clear()
        os.environ.update(saved)


try:
    import openai
    try:
        import httpx2
    except ImportError:  # plain openai releases use httpx
        import httpx as httpx2
    oc = _import_without_dotenv(lambda: importlib.import_module("openrouter_config"))
    import ai_thinking
    from replay.calls import CallerFinder, Door, door_class
    DEFAULT_LOG_DIR = ai_thinking.LOG_DIR
    MISSING = None
except ImportError as exc:
    MISSING = exc


def setUpModule():
    if MISSING is None:
        return
    if ALLOW_SKIP:
        raise unittest.SkipTest(f"{MISSING} and REPLAY_ALLOW_SKIP=1")
    raise AssertionError(f"{MISSING} in {sys.executable}: run the tests with the project virtualenv, "
                         "or set REPLAY_ALLOW_SKIP=1 to skip them")


class FakeProvider:
    """The HTTP side of the AI: records every request body and answers from a script.

    Each answer is a dict with content, reasoning_content, reasoning and
    finish_reason, or an int HTTP status for an error. The last answer repeats.
    """

    def __init__(self, *answers):
        self.answers = list(answers) or [{"content": "Fine."}]
        self.bodies = []

    def serve(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, int):
            return httpx2.Response(answer, json={"error": {"message": "fake provider error"}})
        message = {"role": "assistant", "content": answer.get("content", "")}
        for field in ("reasoning_content", "reasoning"):
            if field in answer:
                message[field] = answer[field]
        return httpx2.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": CREATED, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": answer.get("finish_reason", "stop"), "message": message}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        })


class RoomCase(unittest.TestCase):
    """A scratch log folder, a fake key, no real sleeping, and clients over a fake transport."""

    setting = None

    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="t-ai-room-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.log_dir = self.scratch / "logs" / "ai_thinking"
        patches = [
            mock.patch.object(ai_thinking, "LOG_DIR", self.log_dir),
            mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY}),
            mock.patch.object(oc.time, "sleep", lambda *args, **kwargs: None),
            mock.patch.object(oc, "AI_THINKING", self.setting),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def client(self, *answers):
        """A client from openrouter_config.create_client() whose HTTP layer is a FakeProvider."""
        provider = FakeProvider(*answers)

        def build(**kwargs):
            return openai.OpenAI(max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(provider.serve)),
                                 **kwargs)

        with mock.patch.object(oc, "OpenAI", build):
            client = oc.create_openrouter_client()
        return client, provider

    def ask(self, client, **kwargs):
        return client.chat.completions.create(model=oc.AI_MODEL, messages=[{"role": "user", "content": "Hi"}],
                                              **kwargs)

    def entries(self):
        files = sorted(self.log_dir.glob("*.jsonl")) if self.log_dir.exists() else []
        return [json.loads(line) for path in files for line in path.read_text(encoding="utf-8").splitlines()]


class SettingTests(RoomCase):
    def test_setting_sits_under_ai_model_and_is_unset(self):
        lines = (REPO / "openrouter_config.py").read_text(encoding="utf-8").splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith("AI_MODEL = "))
        self.assertEqual(lines[index + 1], "AI_THINKING = None")
        self.assertIsNone(importlib.import_module("openrouter_config").AI_THINKING)

    def test_levels_and_room(self):
        self.assertEqual(ai_thinking.THINKING_LEVELS, (None, "off", "low", "high", "max"))
        self.assertEqual(ai_thinking.THINKING_ROOM, {None: 4000, "low": 4000, "high": 8000, "max": 16000, "off": 0})

    def test_unknown_setting_is_refused_when_the_client_is_built(self):
        with mock.patch.object(oc, "AI_THINKING", "medium"), self.assertRaises(ValueError) as caught:
            self.client()
        self.assertIn("AI_THINKING", str(caught.exception))


class RoomTests(RoomCase):
    def test_direct_call_gets_room_and_no_effort_when_unset(self):
        client, provider = self.client()
        self.assertEqual(self.ask(client, max_tokens=150).choices[0].message.content, "Fine.")
        self.assertEqual(provider.bodies[0]["max_tokens"], 150 + 4000)
        self.assertNotIn("reasoning_effort", provider.bodies[0])

    def test_robust_call_gets_room(self):
        client, provider = self.client()
        answer = oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=500)
        self.assertEqual(answer, "Fine.")
        self.assertEqual(provider.bodies[0]["max_tokens"], 500 + 4000)
        self.assertNotIn("reasoning_effort", provider.bodies[0])

    def test_every_level_sends_its_effort_and_room(self):
        for level, room in (("off", 0), ("low", 4000), ("high", 8000), ("max", 16000)):
            with self.subTest(level=level), mock.patch.object(oc, "AI_THINKING", level):
                client, provider = self.client()
                self.ask(client, max_tokens=200)
                oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=300)
                self.assertEqual([body["max_tokens"] for body in provider.bodies], [200 + room, 300 + room])
                self.assertEqual([body["reasoning_effort"] for body in provider.bodies], [level, level])

    def test_call_without_its_own_limit_keeps_none(self):
        for level in (None, "high"):
            with self.subTest(level=level), mock.patch.object(oc, "AI_THINKING", level):
                client, provider = self.client()
                self.ask(client)
                self.assertNotIn("max_tokens", provider.bodies[0])


class ThinkingIsNeverTheAnswerTests(RoomCase):
    def test_empty_answer_with_thinking_is_retried_then_none(self):
        client, provider = self.client({"content": "", "reasoning_content": THINKING, "finish_reason": "length"})
        with contextlib.redirect_stdout(io.StringIO()):
            answer = oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=500, max_retries=3)
        self.assertIsNone(answer)
        self.assertEqual(len(provider.bodies), 3)

    def test_robust_call_never_copies_thinking_even_from_an_unwrapped_client(self):
        requests = []

        def create(**kwargs):
            requests.append(kwargs)
            message = SimpleNamespace(content="", reasoning_content=THINKING)
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="length")])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with contextlib.redirect_stdout(io.StringIO()):
            answer = oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_retries=2)
        self.assertIsNone(answer)
        self.assertEqual(len(requests), 2)

    def test_app_code_never_sees_the_thinking(self):
        client, _ = self.client({"content": "The answer.", "reasoning_content": THINKING, "reasoning": THINKING})
        message = self.ask(client, max_tokens=100).choices[0].message
        self.assertEqual(message.content, "The answer.")
        self.assertIsNone(getattr(message, "reasoning_content", None))
        self.assertIsNone(getattr(message, "reasoning", None))
        self.assertEqual(self.entries()[0]["thinking"], THINKING)  # it went to the private log instead


class LogTests(RoomCase):
    def test_one_entry_per_request_with_every_field(self):
        client, _ = self.client({"content": "", "reasoning_content": THINKING, "finish_reason": "length"},
                                {"content": "A scene.", "reasoning_content": THINKING})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=300),
                             "A scene.")
        entries = self.entries()
        self.assertEqual(len(entries), 2)
        day = datetime.datetime.fromtimestamp(CREATED, datetime.timezone.utc)
        self.assertEqual([p.name for p in self.log_dir.iterdir()], [day.strftime("%Y-%m-%d") + ".jsonl"])
        first, second = entries
        self.assertEqual(set(first), {"time", "run_mode", "pid", "caller", "model", "thinking_setting",
                                      "reasoning_effort_sent", "answer_limit", "limit_sent", "finish_reason", "usage",
                                      "thinking", "answer", "error", "request", "duration_s"})
        self.assertEqual(first["time"], day.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(first["run_mode"], "normal")
        self.assertEqual(first["pid"], os.getpid())
        self.assertTrue(first["caller"].startswith(THIS_FILE + ":"), first["caller"])
        self.assertTrue(first["caller"].endswith(" in test_one_entry_per_request_with_every_field"))
        self.assertEqual(first["model"], oc.AI_MODEL)
        self.assertIsNone(first["thinking_setting"])
        self.assertIsNone(first["reasoning_effort_sent"])
        self.assertEqual((first["answer_limit"], first["limit_sent"]), (300, 4300))
        self.assertEqual((first["finish_reason"], first["thinking"], first["answer"]), ("length", THINKING, ""))
        self.assertEqual(first["usage"]["completion_tokens"], 22)
        self.assertIsNone(first["error"])
        self.assertEqual((second["finish_reason"], second["answer"]), ("stop", "A scene."))

    def test_nothing_is_printed(self):
        client, _ = self.client({"content": "Quiet.", "reasoning_content": THINKING})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.ask(client, max_tokens=50)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertEqual(len(self.entries()), 1)

    def test_key_like_values_are_never_saved(self):
        other = "sk-or-v1-" + "0a1b2c3d" * 4
        client, _ = self.client({"content": f"key {FAKE_KEY} and {other}", "reasoning_content": f"{FAKE_KEY} {other}"})
        self.ask(client, max_tokens=50)
        text = "".join(path.read_text(encoding="utf-8") for path in self.log_dir.glob("*.jsonl"))
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(other, text)
        self.assertIn("[REDACTED]", text)
        self.assertEqual(len(self.entries()), 1)

    def test_failed_request_is_logged_and_still_raises(self):
        client, _ = self.client(500)
        with self.assertRaises(openai.APIStatusError):
            self.ask(client, max_tokens=50)
        (entry,) = self.entries()
        self.assertIn("InternalServerError", entry["error"])
        self.assertEqual(entry["limit_sent"], 4050)

    def test_failed_write_is_ignored_silently(self):
        blocker = self.scratch / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        client, _ = self.client({"content": "Still here."})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ai_thinking, "LOG_DIR", blocker / "ai_thinking"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(self.ask(client, max_tokens=50).choices[0].message.content, "Still here.")
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_log_lives_under_the_gitignored_logs_folder(self):
        self.assertEqual(DEFAULT_LOG_DIR, REPO / "logs" / "ai_thinking")
        self.assertIn("logs/", (REPO / ".gitignore").read_text(encoding="utf-8").splitlines())


# Stands in for the hook in replay/calls.py: compiled under that file name, so the
# replay tool's caller finder skips it exactly as it skips the real hook.
HOOK_SOURCE = '''
def make_hook(original, finder, seen):
    def create(resource, *args, **kwargs):
        seen.append((finder.find(), kwargs.get("max_tokens")))
        return original(resource, *args, **kwargs)
    return create
'''


class ReplayHookTests(RoomCase):
    def test_replay_hook_sees_the_room_and_names_the_real_caller(self):
        namespace = {}
        exec(compile(HOOK_SOURCE, str(REPO / "replay" / "calls.py"), "exec"), namespace)
        seen = []
        target = door_class()
        hook = namespace["make_hook"](target.create, CallerFinder(REPO, REPO / "replay"), seen)
        client, _ = self.client()
        with mock.patch.object(target, "create", hook):  # installed after the client was built
            self.ask(client, max_tokens=150)
            oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=200)
        callers = [(caller["file"], caller["function"]) for caller, _ in seen]
        self.assertEqual(callers, [(THIS_FILE, "ask"), (THIS_FILE, "test_replay_hook_sees_the_room_and_names_the_real_caller")])
        self.assertEqual([limit for _, limit in seen], [4150, 4200])

    def test_log_tells_a_replay_from_a_real_run(self):
        self.assertEqual(ai_thinking.run_mode(), "normal")
        target = door_class()
        door = Door(mode="replay", callers=None, normalizer=None, scanner=None, pins=None, fatal=None, recorded=[])
        with mock.patch.object(target, "create", target.create):  # puts openai's create() back afterwards
            door.install()  # replay mode only replaces create(); it hooks nothing else
            self.assertEqual(ai_thinking.run_mode(), "replay")
            ai_thinking.log_call("x.py:1 in f", {"model": oc.AI_MODEL}, {}, None,
                                 response=SimpleNamespace(created=CREATED, choices=[], usage=None))
        self.assertEqual(ai_thinking.run_mode(), "normal")
        self.assertEqual([entry["run_mode"] for entry in self.entries()], ["replay"])


if __name__ == "__main__":
    unittest.main()

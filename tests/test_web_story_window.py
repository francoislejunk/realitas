"""Tests for the Distortia web story window (card #394).

No real model, no network, no key: the simulation is a fake (FakePopen, or a
tiny entry script run through the real web/sim_child.py), the AI is a fake HTTP
transport, and every database and log goes to a scratch folder.

    python3 -m pytest -p no:cacheprovider -q tests/test_web_story_window.py
"""
import contextlib
import datetime
import hashlib
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

# Like tests/test_replay.py: without the packages these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
KEY_ENV = "REALITAS_TEST_WEB_KEY"
FAKE_KEY = "rfl-" + "w3bk" * 12
OTHER_KEY = "sk-or-v1-" + "0a1b2c3d" * 4
EMAIL = "frank@example.invalid"
PASSWORD = "correct horse battery staple 394"
BASE_URL = "https://ai.example.invalid/v1"
MODEL = "test-model"
START = 1796256000.0          # 2026-12-03T00:00:00Z, when the fake runs start
CREATED = 1796256000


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
    from argon2 import PasswordHasher
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    oc = _import_without_dotenv(lambda: importlib.import_module("openrouter_config"))
    import ai_thinking
    import pygame_narrative_display as display
    from pygame_narrative_display import MessageType
    from web import auth, sim_child
    from web.app import PUBLIC_PATHS, create_app
    from web.bridge import Bridge, theme
    from web.runner import Runner, RunnerBusy, strip_ansi
    from web.thinking import ThinkingBox
    MISSING = None
except ImportError as exc:
    MISSING = exc


def setUpModule():
    if MISSING is None:
        return
    if ALLOW_SKIP:
        raise unittest.SkipTest(f"{MISSING} and REPLAY_ALLOW_SKIP=1")
    raise AssertionError(f"{MISSING} in {sys.executable}: install requirements.txt in the project virtualenv, "
                         "or set REPLAY_ALLOW_SKIP=1 to skip these tests")


def wait_until(predicate, timeout=15.0, what="the condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def utc(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


class FakePopen:
    """Stands in for the simulation process: it never runs anything and never calls an AI."""

    def __init__(self, command, **kwargs):
        FakePopen.made.append(self)
        self.command = command
        self.kwargs = kwargs
        self.pid = 41000 + len(FakePopen.made)
        self.stdout = io.BytesIO(b"\x1b[92mfake simulation\x1b[0m " + FAKE_KEY.encode() + b"\n")
        self.returncode = None
        self._done = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.returncode

    def finish(self, code=0):
        self.returncode = code
        self._done.set()

    def exit_unreaped(self, code):
        """The process has exited (poll() answers) but wait() has not returned yet."""
        self.returncode = code

    def let_reaper_run(self):
        self._done.set()

    def terminate(self):
        if self.returncode is None:    # like Popen: an exited process keeps its own exit code
            self.returncode = -15
        self._done.set()

    kill = terminate


FakePopen.made = []


class WebCase(unittest.TestCase):
    """A web app over scratch storage with a fake simulation process."""

    popen = FakePopen
    entry = None

    def setUp(self):
        FakePopen.made = []
        self.scratch = Path(tempfile.mkdtemp(prefix="t-web-story-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.clock = Clock()
        self.log_dir = self.scratch / "logs" / "ai_thinking"
        self.environ = dict(os.environ)
        self.environ[KEY_ENV] = FAKE_KEY
        self.bridge = Bridge()
        self.runner = self.make_runner(self.bridge)
        self.store = auth.Store(self.scratch / "web.sqlite3", clock=self.clock,
                                hasher=PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1))
        prices = self.scratch / "prices.json"
        prices.write_text(json.dumps({"prices": [{"base_url": BASE_URL, "model": MODEL, "input_per_m": 1.0,
                                                  "output_per_m": 2.0, "source": "test"}]}), encoding="utf-8")
        self.thinking = ThinkingBox(self.log_dir, scanner=self.runner.scanner, base_url=BASE_URL, prices_path=prices)
        self.app = create_app(bridge=self.bridge, runner=self.runner, store=self.store, thinking=self.thinking,
                              app_version="test", clock=self.clock)
        self.addCleanup(self.bridge.close)
        self.addCleanup(self.runner.stop)
        self.store.set_password(EMAIL, PASSWORD)
        self.client = self.new_client()

    def make_runner(self, bridge, **overrides):
        options = dict(entry=self.entry or (REPO / "MAIN" / "redesigned_main.py"),
                       lock_path=self.scratch / "simulation.lock", map_strip=False, key_env_name=KEY_ENV,
                       environ=self.environ, popen=self.popen)
        options.update(overrides)
        return Runner(bridge, **options)

    def new_client(self):
        return TestClient(self.app, base_url="https://testserver")

    def login(self, client=None, stay=True, ip=None, email=EMAIL, password=PASSWORD):
        client = client or self.client
        headers = {"X-Forwarded-For": ip} if ip else {}
        reply = client.post("/api/login", json={"email": email, "password": password, "stay_signed_in": stay},
                            headers=headers)
        return reply

    def signed_in(self, client=None, stay=True):
        client = client or self.client
        reply = self.login(client, stay=stay)
        self.assertEqual(reply.status_code, 200, reply.text)
        token = reply.cookies.get(auth.COOKIE_NAME)
        self.assertTrue(token)
        return token, reply.json()["csrf_token"]

    def post(self, path, csrf, body=None, client=None):
        return (client or self.client).post(path, json={} if body is None else body, headers={"X-CSRF-Token": csrf})

    def attach_display(self):
        """Point this process's pygame_narrative_display client at the bridge, as web/sim_child.py does."""
        saved = (display._client, display.start_narrative_display)

        def restore():
            display._client, display.start_narrative_display = saved

        self.addCleanup(restore)
        return sim_child.attach_display(self.bridge.port)

    def story(self, after=0, client=None):
        reply = (client or self.client).get(f"/api/story?after={after}")
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def ask_in_thread(self, ask, prompt="What do you want to do?"):
        result = {}

        def run():
            result["text"] = ask(prompt)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        wait_until(lambda: self.bridge.waiting, what="the input request")
        return thread, result


# -- the story stream ----------------------------------------------------------------------


class StreamTests(WebCase):
    def test_every_display_call_reaches_the_page_in_order_with_its_type(self):
        token, csrf = self.signed_in()
        d = self.attach_display()
        tricky = "Ünïcödé — 'quotes' & <script>alert(1)</script>\nsecond line"
        calls = [
            (d.send_scene, "scene", "A narrow hallway. " + tricky),
            (d.send_narrator, "narrator", "You step forward."),
            (d.send_perceptual, "perceptual", "Cold wood under your fingers."),
            (d.send_internal_voice, "iv", "We have been here before."),
            (d.send_iv_exchange_iv, "iv_voice", "What have we done..."),
            (d.send_iv_exchange_ua, "iv_ua", "I did what I had to."),
            (d.send_system, "system", "Exchange complete."),
        ]
        for send, _, text in calls:
            send(text)
        d.send_separator()
        state = {"location_name": "Safehouse", "width": 20.0, "height": 12.5,
                 "actors": {"ua": {"name": "Elias", "type": "ua", "x": 3.0, "y": 4.0}},
                 "obstacles": {"t": {"name": "table", "x": 5, "y": 5, "width": 2, "height": 1}}}
        d.send_map_state(state)
        d.set_vessel_name("Elias")
        wait_until(lambda: self.bridge.snapshot()["vessel_name"] == "Elias", what="all display messages")

        data = self.story()
        got = [(m["type"], m["text"]) for m in data["messages"]]
        expected = ([("separator", "")] + [(kind, text) for _, kind, text in calls] + [("separator", "")])
        self.assertEqual(got, expected)
        self.assertEqual(data["map_state"], state)
        self.assertEqual(data["vessel_name"], "Elias")
        self.assertFalse(data["waiting"])
        # The aliases the simulation imports send the same way.
        self.assertIs(d.send_display_separator, d.send_separator)
        self.assertIs(d.send_display_system, d.send_system)

    def test_window_rules_for_unknown_types_empty_text_and_the_limit(self):
        bridge = Bridge(max_messages=5)
        bridge.handle({"type": "mystery", "text": "falls back"})
        bridge.handle({"type": "scene", "text": ""})
        bridge.handle({"type": "narrator"})
        for n in range(6):
            bridge.handle({"type": "system", "text": f"s{n}"})
        messages = bridge.snapshot()["messages"]
        self.assertEqual(len(messages), 5)
        self.assertEqual([m["text"] for m in messages], ["s1", "s2", "s3", "s4", "s5"])
        first = Bridge()
        first.handle({"type": "mystery", "text": "falls back"})
        self.assertEqual(first.snapshot()["messages"][-1], {"seq": 2, "type": "narrator", "text": "falls back"})

    def test_the_page_gets_the_windows_own_colours_and_labels(self):
        self.signed_in()
        served = self.client.get("/api/theme").json()
        self.assertEqual(served, json.loads(json.dumps(theme())))
        for member in MessageType:
            look = served["types"][member.value]
            self.assertEqual(look["color"], "rgb({}, {}, {})".format(*display.TYPE_COLORS[member]))
            accent = display.ACCENT_COLORS.get(member)
            self.assertEqual(look["accent"], None if accent is None else "rgb({}, {}, {})".format(*accent))
            tint = display.BG_TINTS.get(member)
            self.assertEqual(look["tint"], None if tint is None else "rgb({}, {}, {})".format(*tint))
        labels = {kind: served["types"][kind]["label"] for kind in served["types"]}
        self.assertEqual(labels, {"scene": "Perception", "narrator": "Perception", "perceptual": "Perception",
                                  "iv": "Inner Voice", "iv_voice": "Inner Voice", "iv_ua": "{vessel}",
                                  "prompt": "{vessel}", "user_input": "{vessel}", "system": None, "separator": None})
        self.assertEqual(served["chrome"]["MAP_BG"], "rgb(245, 240, 230)")
        self.assertEqual(served["sizes"]["MAP_H"], display.MAP_H)
        self.assertEqual(served["sizes"]["HEADER_H"], display.HEADER_H)
        self.assertEqual(served["sizes"]["INPUT_H"], display.INPUT_H)

    def test_public_page_health_and_assets(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        for text in ("Realitas", "Pipeline online", 'id="map"', 'id="feed"', 'id="typing-input"', 'id="private"'):
            self.assertIn(text, page.text)
        self.assertNotIn("<script>", page.text)  # no inline script: the CSP allows only /static
        self.assertIn("script-src 'self'", page.headers["content-security-policy"])
        self.assertEqual(self.client.get("/health").json(), {"ok": True, "service": "realitas", "version": "test"})
        for asset in ("/static/story.js", "/static/story.css"):
            self.assertEqual(self.client.get(asset).status_code, 200, asset)
        self.assertNotIn("game", page.text.lower())

    def test_bridge_listens_on_loopback_only_on_an_os_chosen_port(self):
        other = Bridge()
        other.start()
        self.addCleanup(other.close)
        for bridge in (self.bridge, other):
            host, port = bridge._sock.getsockname()
            self.assertEqual(host, "127.0.0.1")
            self.assertEqual(port, bridge.port)
            self.assertGreater(port, 0)
        self.assertNotEqual(self.bridge.port, other.port)


# -- typing ------------------------------------------------------------------------------


class InputTests(WebCase):
    def test_typed_text_answers_get_input_from_display_exactly_once(self):
        token, csrf = self.signed_in()
        d = self.attach_display()
        thread, result = self.ask_in_thread(d.get_input_from_display)
        data = self.story()
        self.assertTrue(data["waiting"])
        request_id = data["request_id"]
        self.assertEqual(self.post("/api/input", csrf, {"request_id": request_id, "text": "  walk north  "}).status_code, 200)
        thread.join(5)
        self.assertEqual(result["text"], "walk north")
        again = self.post("/api/input", csrf, {"request_id": request_id, "text": "walk north"})
        self.assertEqual(again.status_code, 409)
        typed = [m for m in self.story()["messages"] if m["type"] == "user_input"]
        self.assertEqual(typed, [{"seq": typed[0]["seq"], "type": "user_input", "text": "walk north"}])
        self.assertFalse(self.story()["waiting"])
        self.assertEqual(len(self.runner.inputs), 1)

    def test_make_input_func_and_input_use_the_same_path(self):
        token, csrf = self.signed_in()
        d = self.attach_display()
        for ask, text in ((d.make_input_func(), "1"), (sim_child.make_web_input(d), "look around")):
            with self.subTest(text=text), contextlib.redirect_stdout(io.StringIO()):
                thread, result = self.ask_in_thread(ask, "Choose: ")
                request_id = self.story()["request_id"]
                self.assertEqual(self.post("/api/input", csrf, {"request_id": request_id, "text": text}).status_code, 200)
                thread.join(5)
                self.assertEqual(result["text"], text)

    def test_nothing_is_sent_when_nothing_waits_or_the_request_is_wrong(self):
        token, csrf = self.signed_in()
        self.assertEqual(self.post("/api/input", csrf, {"request_id": 1, "text": "hello"}).status_code, 409)
        d = self.attach_display()
        thread, result = self.ask_in_thread(d.get_input_from_display)
        request_id = self.story()["request_id"]
        self.assertEqual(self.post("/api/input", csrf, {"request_id": request_id + 1, "text": "x"}).status_code, 409)
        self.assertTrue(self.bridge.waiting)
        self.assertNotIn("user_input", [m["type"] for m in self.story()["messages"]])
        self.post("/api/input", csrf, {"request_id": request_id, "text": "done"})
        thread.join(5)

    def test_web_input_writes_the_prompt_as_a_line_before_the_answer(self):
        out, seen = io.StringIO(), {}

        def ask(prompt):
            seen["prompt"], seen["printed_before_answer"] = prompt, out.getvalue()
            return "1"

        with contextlib.redirect_stdout(out):
            answer = sim_child.make_web_input(SimpleNamespace(get_input_from_display=ask))("Your choice: ")
        self.assertEqual(answer, "1")
        self.assertEqual(seen, {"prompt": "Your choice: ", "printed_before_answer": "Your choice: \n"})
        self.assertEqual(out.getvalue(), "Your choice: \n1\n")

    def test_web_input_gives_up_instead_of_looping_when_the_bridge_is_gone(self):
        fake = SimpleNamespace(get_input_from_display=lambda prompt: None)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(EOFError):
            sim_child.make_web_input(fake)("Your choice: ")


# -- money safety: no run and no turn without typing, one run at a time ------------------


class RunGuardTests(WebCase):
    def test_page_loads_and_refreshes_never_start_a_run_or_answer_input(self):
        token, csrf = self.signed_in()
        d = self.attach_display()
        thread, result = self.ask_in_thread(d.get_input_from_display)
        for _ in range(3):
            for client in (self.client, self.new_client()):   # this tab, and a fresh one with the cookie
                headers = {"Cookie": f"{auth.COOKIE_NAME}={token}"}
                for path in ("/", "/api/me", "/api/theme", "/api/story", "/api/story?after=0&version=0&wait=0.05",
                             "/api/thinking", "/api/terminal", "/health", "/static/story.js"):
                    self.assertLess(client.get(path, headers=headers).status_code, 400, path)
        self.assertEqual(FakePopen.made, [])
        self.assertEqual(self.runner.starts, 0)
        self.assertEqual(self.runner.status()["state"], "idle")
        self.assertTrue(thread.is_alive())                     # the turn still waits for typing
        self.assertTrue(self.bridge.waiting)
        self.assertNotIn("text", result)

    def test_a_run_starts_only_from_the_typed_word_start(self):
        token, csrf = self.signed_in()
        for text in ("", "go", "start now", "begin"):
            self.assertEqual(self.post("/api/start", csrf, {"text": text}).status_code, 400, text)
        self.assertEqual(FakePopen.made, [])
        reply = self.post("/api/start", csrf, {"text": " Start "})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(len(FakePopen.made), 1)
        command = FakePopen.made[0].command
        self.assertEqual(command[1:3], ["-m", "web.sim_child"])
        self.assertIn(str(self.bridge.port), command)
        env = FakePopen.made[0].kwargs["env"]
        self.assertEqual(env[KEY_ENV], FAKE_KEY)        # the key comes from the server's environment
        self.assertEqual(env["VIS_IMAGE_ENABLED"], "0")
        self.assertEqual(self.story()["run"]["state"], "running")

    def test_only_one_simulation_at_a_time(self):
        token, csrf = self.signed_in()
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 409)
        self.assertEqual(len(FakePopen.made), 1)
        # A second web server on the same machine is refused by the lock file.
        second = self.make_runner(Bridge())
        with self.assertRaises(RunnerBusy):
            second.start()
        self.assertEqual(len(FakePopen.made), 1)
        FakePopen.made[0].finish(0)
        wait_until(lambda: self.runner.status()["state"] == "ended", what="the run to end")
        self.assertEqual(self.runner.status()["exit_code"], 0)
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        self.assertEqual(len(FakePopen.made), 2)

    def test_a_run_counts_as_ended_only_after_the_reaper_recorded_it(self):
        token, csrf = self.signed_in()
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        proc = FakePopen.made[0]
        proc.exit_unreaped(3)                  # poll() says 3, the reaper is still in wait()
        self.assertEqual(proc.poll(), 3)
        status = self.story()["run"]
        self.assertEqual((status["state"], status["exit_code"], status["ended_at"]), ("running", None, None))
        self.assertTrue(self.runner.running)
        self.assertIsNone(self.runner.run_window()["ended_at"])
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 409)
        with self.assertRaises(RunnerBusy):    # the lock file is still held, too
            self.make_runner(Bridge()).start()
        self.assertEqual(len(FakePopen.made), 1)

        proc.let_reaper_run()
        wait_until(lambda: self.runner.status()["state"] == "ended", what="the reaper")
        status = self.story()["run"]
        self.assertEqual((status["state"], status["exit_code"]), ("ended", 3))
        self.assertIsNotNone(status["ended_at"])
        self.assertFalse(self.runner.running)
        window = self.runner.run_window()
        self.assertIsNotNone(window["ended_at"])
        self.assertGreaterEqual(window["ended_at"], window["started_at"])
        self.assertEqual(utc(window["ended_at"]), status["ended_at"])
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        self.assertEqual(len(FakePopen.made), 2)

    def test_no_key_on_the_server_means_no_run(self):
        token, csrf = self.signed_in()
        del self.environ[KEY_ENV]
        reply = self.post("/api/start", csrf, {"text": "start"})
        self.assertEqual(reply.status_code, 503)
        self.assertNotIn(KEY_ENV, reply.text)
        self.assertEqual(FakePopen.made, [])

    def test_stop_ends_the_run(self):
        token, csrf = self.signed_in()
        self.post("/api/start", csrf, {"text": "start"})
        reply = self.post("/api/stop", csrf)
        self.assertEqual(reply.status_code, 200)
        self.assertTrue(reply.json()["stopped"])
        wait_until(lambda: self.runner.status()["state"] == "ended", what="the run to end")
        self.assertFalse(self.post("/api/stop", csrf).json()["stopped"])

    def test_terminal_tail_is_masked_and_without_colour_codes(self):
        token, csrf = self.signed_in()
        self.post("/api/start", csrf, {"text": "start"})
        wait_until(lambda: self.runner.tail()["lines"], what="the terminal tail")
        lines = self.client.get("/api/terminal").json()["lines"]
        self.assertEqual(lines[0]["text"], "fake simulation [REDACTED]")
        self.assertEqual(strip_ansi("\x1b[1;93mWarn\x1b[0m\r"), "Warn")

    def test_a_key_across_the_4000_character_cut_is_masked_whole(self):
        from web.runner import MAX_TAIL_LINE
        half = len(FAKE_KEY) // 2
        line = "x" * (MAX_TAIL_LINE - half) + FAKE_KEY + "y" * 200   # the cut falls in the middle of the key
        self.runner.add_output("\x1b[0m" + line + "\n")
        (text,) = [entry["text"] for entry in self.runner.tail()["lines"]]
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(FAKE_KEY[:half], text)
        self.assertNotIn(FAKE_KEY[half:], text)
        self.assertIn("[REDACTED]", text)
        self.assertTrue(text.endswith(" ..."))
        self.assertEqual(len(text), MAX_TAIL_LINE + len(" ..."))


class StubbornPopen(FakePopen):
    """A process that ignores terminate() and kill(): every wait with a time limit times out."""

    def terminate(self):
        pass

    kill = terminate


class StubbornStopTests(WebCase):
    popen = StubbornPopen

    def test_stop_answers_even_when_the_process_will_not_die(self):
        token, csrf = self.signed_in()
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        proc = FakePopen.made[0]
        self.addCleanup(proc.let_reaper_run)
        with mock.patch("web.runner.STOP_GRACE", 0.05):
            reply = self.post("/api/stop", csrf)
        self.assertEqual(reply.status_code, 200, reply.text)       # no 500 from the second timeout
        self.assertTrue(reply.json()["stopped"])
        self.assertEqual(reply.json()["run"]["state"], "running")  # it ends when the reaper sees it go


class RealChildTests(WebCase):
    """The real web/sim_child.py runs a small stand-in entry script: no AI, no pygame window."""

    popen = subprocess.Popen

    def setUp(self):
        self.entry = Path(tempfile.mkdtemp(prefix="t-web-entry-")) / "fake_main.py"
        self.addCleanup(shutil.rmtree, self.entry.parent, True)
        self.marker = self.entry.parent / "turns.txt"
        self.entry.write_text(ENTRY_SCRIPT, encoding="utf-8")
        super().setUp()
        self.environ["WEB_TEST_MARKER"] = str(self.marker)

    def test_the_simulation_waits_for_each_typed_action(self):
        token, csrf = self.signed_in()
        self.assertEqual(self.post("/api/start", csrf, {"text": "start"}).status_code, 200)
        wait_until(lambda: self.bridge.waiting, timeout=60, what="the first prompt")
        self.assertFalse(self.marker.exists())                 # nothing happened before a typed answer
        data = self.story()
        self.assertEqual([(m["type"], m["text"]) for m in data["messages"]],
                         [("separator", ""), ("scene", "You wake in a narrow room.")])
        self.assertEqual(data["vessel_name"], "Elias")
        wait_until(lambda: any("Choose a vessel" in line["text"] for line in self.runner.tail()["lines"]),
                   what="the terminal tail")
        tail = "\n".join(line["text"] for line in self.client.get("/api/terminal").json()["lines"])
        self.assertIn("Choose a vessel: 1) Elias [REDACTED]", tail)
        self.assertNotIn(FAKE_KEY, tail)
        self.assertNotIn("\x1b", tail)
        # SF2: the input() prompt is a whole line in the tail before anything is answered.
        wait_until(lambda: any(line["text"] == "Your choice: " for line in self.runner.tail()["lines"]),
                   what="the prompt in the terminal tail")
        self.assertFalse(self.marker.exists())
        self.assertEqual([(m["type"], m["text"]) for m in self.story()["messages"]],
                         [("separator", ""), ("scene", "You wake in a narrow room.")])

        self.assertEqual(self.post("/api/input", csrf, {"request_id": data["request_id"], "text": "1"}).status_code, 200)
        wait_until(lambda: self.marker.exists() and self.bridge.waiting, timeout=30, what="the second prompt")
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "turns=1 choice=1")
        time.sleep(0.3)
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "turns=1 choice=1")   # still waiting

        request_id = self.story()["request_id"]
        self.assertEqual(self.post("/api/input", csrf, {"request_id": request_id, "text": "look around"}).status_code, 200)
        wait_until(lambda: self.runner.status()["state"] == "ended", timeout=30, what="the run to end")
        self.assertEqual(self.runner.status()["exit_code"], 0)
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "turns=2")
        wait_until(lambda: self.bridge.snapshot()["messages"][-1]["type"] == "narrator", what="the last message")
        texts = [(m["type"], m["text"]) for m in self.story()["messages"]]
        self.assertEqual(texts[2:], [("user_input", "1"), ("user_input", "look around"),
                                     ("narrator", "You look around.")])


ENTRY_SCRIPT = '''
import os
from pathlib import Path

from pygame_narrative_display import (get_input_from_display, send_narrator, send_scene, set_vessel_name,
                                      start_narrative_display)

marker = Path(os.environ["WEB_TEST_MARKER"])
assert start_narrative_display()
set_vessel_name("Elias")
send_scene("You wake in a narrow room.")
print("\\x1b[92mChoose a vessel:\\x1b[0m 1) Elias " + os.environ["REALITAS_TEST_WEB_KEY"], flush=True)
choice = input("Your choice: ")
marker.write_text("turns=1 choice=" + choice)
action = get_input_from_display("What do you want to do?")
send_narrator("You " + action + ".")
marker.write_text("turns=2")
'''


# -- Frank's private box -------------------------------------------------------------------


class PrivateBoxTests(WebCase):
    def write_log(self, entries):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        by_day = {}
        for entry in entries:
            by_day.setdefault(entry["time"][:10], []).append(json.dumps(entry))
        for day, lines in by_day.items():
            (self.log_dir / f"{day}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def log_entry(self, at, **fields):
        base = {"time": utc(at), "run_mode": "normal", "pid": 4242, "caller": "MAIN/redesigned_main.py:1 in f",
                "model": MODEL, "thinking_setting": None, "reasoning_effort_sent": None, "answer_limit": 300,
                "limit_sent": 4300, "finish_reason": "stop", "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "thinking": "thought", "answer": "answer", "error": None,
                "request": {"messages": [{"role": "user", "content": "Hi"}]}, "duration_s": 1.25}
        base.update(fields)
        return base

    def test_only_the_current_runs_calls_with_every_field(self):
        token, csrf = self.signed_in()
        messages = [{"role": "system", "content": "You narrate Distortia."},
                    {"role": "user", "content": f"Describe the room. {OTHER_KEY}"}]
        self.write_log([
            self.log_entry(START - 7200, answer="older run, same pid"),
            self.log_entry(START + 10, request={"messages": messages}, thinking="We need a room.", answer="A room.",
                       finish_reason="length", duration_s=2.5, usage={"prompt_tokens": 9, "completion_tokens": 3,
                                                                     "cost": 0.0012}),
            self.log_entry(START + 20, pid=999, answer="other process"),
            self.log_entry(START + 25, run_mode="replay", answer="replayed"),
            self.log_entry(START + 40, answer=f"second call {FAKE_KEY}"),
        ])
        self.runner.pid, self.runner.started_at, self.runner.inputs = 4242, START, [START + 30]
        self.clock.now = START + 120

        calls = self.client.get("/api/thinking").json()
        self.assertEqual(calls["count"], 2)
        first, second = calls["calls"]
        self.assertEqual((first["number"], first["turn"], second["number"], second["turn"]), (1, 0, 2, 1))
        self.assertEqual(first["time"], utc(START + 10))
        self.assertEqual(first["messages"][0], messages[0])
        self.assertEqual(first["messages"][1]["content"], "Describe the room. [REDACTED]")
        self.assertEqual((first["thinking"], first["answer"], first["finish_reason"], first["duration_s"]),
                         ("We need a room.", "A room.", "length", 2.5))
        self.assertEqual((first["cost_usd"], first["cost_source"]), (0.0012, "provider-reported"))
        self.assertAlmostEqual(second["cost_usd"], (100 * 1.0 + 50 * 2.0) / 1_000_000)
        self.assertEqual(second["cost_source"], "price table")
        self.assertEqual(second["answer"], "second call [REDACTED]")
        self.assertEqual((first["caller"], first["model"], first["answer_limit"], first["limit_sent"]),
                         ("MAIN/redesigned_main.py:1 in f", MODEL, 300, 4300))
        self.assertEqual([c["number"] for c in self.client.get("/api/thinking?after=1").json()["calls"]], [2])
        body = self.client.get("/api/thinking").text
        self.assertNotIn(FAKE_KEY, body)
        self.assertNotIn(OTHER_KEY, body)

    def append_log(self, entry, newline=True):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{entry['time'][:10]}.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + ("\n" if newline else ""))

    def answers(self):
        reply = self.client.get("/api/thinking")
        self.assertEqual(reply.status_code, 200, reply.text)
        return [call["answer"] for call in reply.json()["calls"]]

    def parsed(self):
        return self.thinking._run_log.lines_parsed

    def test_a_poll_reads_only_the_lines_appended_since_the_last_one(self):
        self.signed_in()
        self.write_log([self.log_entry(START + 10, answer="one"), self.log_entry(START + 20, answer="two")])
        self.runner.pid, self.runner.started_at = 4242, START
        self.clock.now = START + 120
        self.assertEqual(self.answers(), ["one", "two"])
        self.assertEqual(self.parsed(), 2)
        self.assertEqual(self.answers(), ["one", "two"])          # nothing new: nothing parsed
        self.assertEqual(self.parsed(), 2)

        self.append_log(self.log_entry(START + 30, answer="three"))
        self.assertEqual(self.answers(), ["one", "two", "three"])  # the full list for the run
        self.assertEqual(self.parsed(), 3)                         # only the new line was parsed

        self.append_log(self.log_entry(START + 40, answer="four"), newline=False)   # still being written
        self.assertEqual(self.answers(), ["one", "two", "three"])
        self.assertEqual(self.parsed(), 3)
        with open(self.log_dir / f"{utc(START)[:10]}.jsonl", "a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertEqual(self.answers(), ["one", "two", "three", "four"])
        self.assertEqual(self.parsed(), 4)

    def test_a_truncated_or_rotated_file_is_read_again_from_the_start(self):
        self.signed_in()
        path = self.log_dir / f"{utc(START)[:10]}.jsonl"
        self.write_log([self.log_entry(START + 10, answer="one"), self.log_entry(START + 20, answer="two")])
        self.runner.pid, self.runner.started_at = 4242, START
        self.clock.now = START + 120
        self.assertEqual(self.answers(), ["one", "two"])

        self.write_log([self.log_entry(START + 30, answer="after truncation")])   # same file, now shorter
        self.assertEqual(self.answers(), ["after truncation"])
        self.assertEqual(self.parsed(), 3)

        rotated = self.log_dir / "rotated.tmp"
        rotated.write_text("".join(json.dumps(self.log_entry(START + n, answer=f"new {n}")) + "\n"
                                   for n in (40, 50, 60)), encoding="utf-8")
        os.replace(rotated, path)                                   # a new file in its place
        self.assertEqual(self.answers(), ["new 40", "new 50", "new 60"])
        self.assertEqual(self.parsed(), 6)

    def test_the_next_days_file_is_picked_up_when_the_date_rolls_over(self):
        self.signed_in()
        started = START + 86400 - 100                               # 23:58:20 UTC
        self.write_log([self.log_entry(started + 10, answer="before midnight")])
        self.runner.pid, self.runner.started_at = 4242, started
        self.clock.now = started + 30
        self.assertEqual(self.answers(), ["before midnight"])
        self.append_log(self.log_entry(started + 200, answer="after midnight"))
        self.assertNotEqual(utc(started + 200)[:10], utc(started)[:10])
        self.clock.now = started + 300
        self.assertEqual(self.answers(), ["before midnight", "after midnight"])
        self.assertEqual(self.parsed(), 2)

    def test_a_new_run_starts_a_new_reader(self):
        self.signed_in()
        self.write_log([self.log_entry(START + 10, answer="first run"),
                        self.log_entry(START + 20, pid=5151, answer="second run")])
        self.runner.pid, self.runner.started_at = 4242, START
        self.clock.now = START + 120
        self.assertEqual(self.answers(), ["first run"])
        self.runner.pid, self.runner.started_at = 5151, START + 15
        self.assertEqual(self.answers(), ["second run"])

    def test_no_run_no_calls(self):
        self.signed_in()
        self.write_log([self.log_entry(START + 10)])
        self.assertEqual(self.client.get("/api/thinking").json(), {"calls": [], "count": 0})

    def test_a_finished_run_keeps_its_window(self):
        self.signed_in()
        self.write_log([self.log_entry(START + 10), self.log_entry(START + 600, answer="after the run")])
        self.runner.pid, self.runner.started_at, self.runner.ended_at = 4242, START, START + 100
        self.clock.now = START + 3600
        answers = [c["answer"] for c in self.client.get("/api/thinking").json()["calls"]]
        self.assertEqual(answers, ["answer"])


# -- sign-in -------------------------------------------------------------------------------


class AuthTests(WebCase):
    def cookie_header(self, reply):
        headers = [value for name, value in reply.headers.multi_items() if name.lower() == "set-cookie"]
        self.assertEqual(len(headers), 1, headers)
        return headers[0]

    def test_login_sets_the_canon_cookie_and_a_reload_stays_signed_in(self):
        reply = self.login(stay=True)
        self.assertEqual(reply.status_code, 200)
        cookie = self.cookie_header(reply)
        parts = [part.strip().lower() for part in cookie.split(";")]
        self.assertTrue(parts[0].startswith(auth.COOKIE_NAME + "="))
        for flag in ("httponly", "secure", "samesite=strict", "path=/", "max-age=315360000"):
            self.assertIn(flag, parts)
        token, csrf = reply.cookies.get(auth.COOKIE_NAME), reply.json()["csrf_token"]
        self.assertEqual(reply.json()["email"], EMAIL)

        reloaded = self.new_client()        # a new page load on the same device: only the cookie
        me = reloaded.get("/api/me", headers={"Cookie": f"{auth.COOKIE_NAME}={token}"})
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json(), {"email": EMAIL, "csrf_token": csrf})
        self.clock.now += 365 * 24 * 3600   # a year later it still holds
        self.assertEqual(reloaded.get("/api/me", headers={"Cookie": f"{auth.COOKIE_NAME}={token}"}).status_code, 200)

    def test_without_stay_signed_in_the_cookie_is_for_the_browser_session_and_ends_after_12_hours(self):
        reply = self.login(stay=False)
        cookie = self.cookie_header(reply).lower()
        self.assertNotIn("max-age", cookie)
        self.assertNotIn("expires", cookie)
        self.assertIn("httponly", cookie)
        token = reply.cookies.get(auth.COOKIE_NAME)
        headers = {"Cookie": f"{auth.COOKIE_NAME}={token}"}
        self.clock.now += 12 * 3600 - 1
        self.assertEqual(self.new_client().get("/api/me", headers=headers).status_code, 200)
        self.clock.now += 2
        self.assertEqual(self.new_client().get("/api/me", headers=headers).status_code, 401)

    def test_wrong_password_and_unknown_email_get_no_session(self):
        for email, password in ((EMAIL, "wrong password!"), ("someone@example.com", PASSWORD), (EMAIL, "")):
            reply = self.login(self.new_client(), email=email, password=password)
            self.assertEqual(reply.status_code, 401, email)
            self.assertNotIn("set-cookie", {name.lower() for name in reply.headers.keys()})
            self.assertNotIn(password or "\x00", reply.text)
        self.assertEqual(self.login(self.new_client(), email=" Frank@Example.Invalid ").status_code, 200)

    def test_only_hashes_are_stored(self):
        token, csrf = self.signed_in()
        raw = (self.scratch / "web.sqlite3").read_bytes()
        self.assertNotIn(token.encode(), raw)
        self.assertNotIn(PASSWORD.encode(), raw)
        import sqlite3
        with contextlib.closing(sqlite3.connect(str(self.scratch / "web.sqlite3"))) as db:
            (password_hash,) = db.execute("SELECT password_hash FROM users").fetchone()
            (stored, stored_csrf, revoked) = db.execute(
                "SELECT token_sha256, csrf_token, revoked_at FROM sessions").fetchone()
        self.assertTrue(password_hash.startswith("$argon2id$"))
        self.assertEqual(stored, hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(stored_csrf, csrf)
        self.assertIsNone(revoked)

    def test_logout_needs_the_csrf_token_and_revokes(self):
        token, csrf = self.signed_in()
        headers = {"Cookie": f"{auth.COOKIE_NAME}={token}"}
        self.assertEqual(self.new_client().post("/api/logout", json={}, headers=headers).status_code, 403)
        self.assertEqual(self.new_client().get("/api/me", headers=headers).status_code, 200)
        reply = self.post("/api/logout", csrf)
        self.assertEqual(reply.status_code, 200)
        self.assertIn(auth.COOKIE_NAME, self.cookie_header(reply))
        self.assertEqual(self.new_client().get("/api/me", headers=headers).status_code, 401)
        self.assertEqual(self.new_client().get("/api/story", headers=headers).status_code, 401)

    def test_every_story_and_private_route_refuses_without_a_valid_session(self):
        routes = [(route.path, method) for route in self.app.routes if isinstance(route, APIRoute)
                  for method in sorted(route.methods) if route.path not in PUBLIC_PATHS]
        paths = {path for path, _ in routes}
        self.assertTrue({"/api/me", "/api/logout", "/api/theme", "/api/story", "/api/start", "/api/input",
                         "/api/stop", "/api/thinking", "/api/terminal"} <= paths, paths)

        revoked_token, revoked_csrf = self.signed_in(self.new_client())
        self.store.revoke_all()
        expired_reply = self.login(self.new_client(), stay=False)
        expired_token = expired_reply.cookies.get(auth.COOKIE_NAME)
        valid_token, valid_csrf = self.signed_in(self.new_client())
        bad_sessions = {"no cookie": None, "made-up cookie": "not-a-session-token", "revoked": revoked_token,
                        "expired": expired_token}
        self.clock.now += 12 * 3600 + 1     # ends the session without "stay signed in"
        body = {"request_id": 1, "text": "start"}
        for path, method in routes:
            for name, token in bad_sessions.items():
                with self.subTest(path=path, method=method, session=name):
                    headers = {"X-CSRF-Token": revoked_csrf}
                    if token:
                        headers["Cookie"] = f"{auth.COOKIE_NAME}={token}"
                    reply = self.new_client().request(method, path, json=body if method == "POST" else None,
                                                      headers=headers)
                    self.assertEqual(reply.status_code, 401, reply.text)
            if method == "POST":
                for name, csrf in (("no CSRF", None), ("wrong CSRF", "x" + valid_csrf)):
                    with self.subTest(path=path, method=method, session=name):
                        headers = {"Cookie": f"{auth.COOKIE_NAME}={valid_token}"}
                        if csrf:
                            headers["X-CSRF-Token"] = csrf
                        reply = self.new_client().post(path, json=body, headers=headers)
                        self.assertEqual(reply.status_code, 403, reply.text)
        self.assertEqual(FakePopen.made, [])

    def test_five_wrong_passwords_for_an_email_lock_it_for_15_minutes(self):
        for n in range(5):
            self.assertEqual(self.login(self.new_client(), password=f"wrong {n}", ip=f"198.51.100.{n}").status_code, 401)
        self.assertEqual(self.login(self.new_client(), ip="198.51.100.77").status_code, 429)
        self.clock.now += 15 * 60 - 1
        self.assertEqual(self.login(self.new_client(), ip="198.51.100.78").status_code, 429)
        self.clock.now += 2
        self.assertEqual(self.login(self.new_client(), ip="198.51.100.79").status_code, 200)

    def test_five_wrong_passwords_from_an_address_lock_it_for_15_minutes(self):
        ip = "203.0.113.7, 127.0.0.1"       # what nginx passes on: the client, then the tunnel
        for n in range(5):
            reply = self.login(self.new_client(), email=f"guess{n}@example.com", password="nope", ip=ip)
            self.assertEqual(reply.status_code, 401)
        # The same address, even behind a made-up entry on the left, is refused; another is not.
        self.assertEqual(self.login(self.new_client(), ip="1.2.3.4, 203.0.113.7, 127.0.0.1").status_code, 429)
        self.assertEqual(self.login(self.new_client(), ip="198.51.100.9, 127.0.0.1").status_code, 200)
        self.clock.now += 15 * 60 + 1
        self.assertEqual(self.login(self.new_client(), ip=ip).status_code, 200)

    def lock_rows(self):
        import sqlite3
        with contextlib.closing(sqlite3.connect(str(self.scratch / "web.sqlite3"))) as db:
            return db.execute("SELECT kind, value FROM login_locks").fetchall()

    def test_an_expired_lock_row_is_deleted_on_the_next_attempt(self):
        for n in range(5):
            self.login(self.new_client(), password=f"wrong {n}", ip=f"198.51.100.{n}")
        self.assertEqual(self.lock_rows(), [("email", EMAIL)])
        self.clock.now += 15 * 60 - 1
        self.assertEqual(self.login(self.new_client(), ip="198.51.100.50").status_code, 429)
        self.assertEqual(self.lock_rows(), [("email", EMAIL)])     # still running: kept
        self.clock.now += 2
        self.assertEqual(self.login(self.new_client(), password="wrong again", ip="198.51.100.51").status_code, 401)
        self.assertEqual(self.lock_rows(), [])                     # expired: gone

    def test_the_app_creates_web_data_for_the_owner_only(self):
        import stat
        folder = self.scratch / "fresh" / "web_data"
        database = folder / "realitas_web.sqlite3"
        bridge = Bridge()
        self.addCleanup(bridge.close)
        create_app(db_path=database, bridge=bridge, runner=self.make_runner(bridge), log_dir=self.log_dir)
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(database).st_mode), 0o600)

    def test_a_right_password_clears_the_count(self):
        for n in range(4):
            self.login(self.new_client(), password="wrong", ip="192.0.2.1")
        self.assertEqual(self.login(self.new_client(), ip="192.0.2.1").status_code, 200)
        for n in range(4):
            self.assertEqual(self.login(self.new_client(), password="wrong", ip="192.0.2.1").status_code, 401)
        self.assertEqual(self.login(self.new_client(), ip="192.0.2.1").status_code, 200)


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="t-web-admin-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.db = self.scratch / "web.sqlite3"
        from web import admin
        self.admin = admin

    def run_admin(self, args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.admin.main(["--db", str(self.db)] + args, stdin=io.StringIO(stdin), stdout=out)
        return code, out.getvalue() + err.getvalue()

    def test_set_password_reads_stdin_and_never_echoes_it(self):
        code, output = self.run_admin(["set-password", "--email", EMAIL, "--password-stdin"], PASSWORD + "\n")
        self.assertEqual(code, 0)
        self.assertIn("created", output)
        self.assertNotIn(PASSWORD, output)
        store = auth.Store(self.db)
        self.assertIsNotNone(store.login(EMAIL, PASSWORD, stay_signed_in=True, client_ip="192.0.2.1"))
        code, output = self.run_admin(["set-password", "--email", EMAIL, "--password-stdin"], "a new long password\n")
        self.assertEqual((code, "updated" in output), (0, True))
        self.assertIsNone(store.login(EMAIL, PASSWORD, stay_signed_in=True, client_ip="192.0.2.2"))
        self.assertIsNotNone(store.login(EMAIL, "a new long password", stay_signed_in=True, client_ip="192.0.2.3"))

    def test_password_only_from_stdin_and_not_too_short(self):
        with self.assertRaises(SystemExit):
            self.run_admin(["set-password", "--email", EMAIL])
        with self.assertRaises(SystemExit):
            self.run_admin(["set-password", "--email", EMAIL, "--password", PASSWORD])
        code, output = self.run_admin(["set-password", "--email", EMAIL, "--password-stdin"], "short\n")
        self.assertEqual(code, 2)
        self.assertNotIn("short\n", output.replace("refused", ""))

    def test_revoke_all_signs_every_device_out(self):
        self.run_admin(["set-password", "--email", EMAIL, "--password-stdin"], PASSWORD)
        store = auth.Store(self.db)
        made = [store.login(EMAIL, PASSWORD, stay_signed_in=True, client_ip="192.0.2.1") for _ in range(2)]
        code, output = self.run_admin(["revoke-all"])
        self.assertEqual(code, 0)
        self.assertIn("2", output)
        self.assertEqual([store.session(m["token"]) for m in made], [None, None])


# -- the private thinking log now holds the request and the seconds (C6) ------------------


class FakeProvider:
    def __init__(self, answer):
        self.answer = answer
        self.bodies = []

    def serve(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        return httpx2.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": CREATED, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": self.answer["content"],
                                     "reasoning_content": self.answer.get("reasoning_content")}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        })


class ThinkingLogTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="t-web-log-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.log_dir = self.scratch / "logs" / "ai_thinking"
        for patch in (mock.patch.object(ai_thinking, "LOG_DIR", self.log_dir),
                      mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY})):
            patch.start()
            self.addCleanup(patch.stop)

    def wrapped(self, answer):
        provider = FakeProvider(answer)

        def build(**kwargs):
            return openai.OpenAI(max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(provider.serve)),
                                 **kwargs)

        with mock.patch.object(oc, "OpenAI", build):
            return oc.create_openrouter_client(), provider

    def bare(self, answer):
        provider = FakeProvider(answer)
        client = openai.OpenAI(api_key="unused-in-tests", base_url=oc.AI_BASE_URL, max_retries=0,
                               http_client=httpx2.Client(transport=httpx2.MockTransport(provider.serve)))
        return client, provider

    def entries(self):
        return [json.loads(line) for path in sorted(self.log_dir.glob("*.jsonl"))
                for line in path.read_text(encoding="utf-8").splitlines()]

    def test_the_request_messages_and_duration_are_logged(self):
        client, _ = self.wrapped({"content": "A room.", "reasoning_content": "thinking"})
        messages = [{"role": "system", "content": "You narrate Distortia."}, {"role": "user", "content": "Describe it."}]
        with mock.patch.object(ai_thinking, "clock", side_effect=[10.0, 12.5]):
            client.chat.completions.create(model=oc.AI_MODEL, messages=messages, max_tokens=100)
        (entry,) = self.entries()
        self.assertEqual(entry["request"], {"messages": messages})
        self.assertEqual(entry["duration_s"], 2.5)
        self.assertEqual((entry["thinking"], entry["answer"]), ("thinking", "A room."))

    def test_a_key_like_string_in_the_prompt_is_masked_in_the_log_only(self):
        client, provider = self.wrapped({"content": "Fine."})
        prompt = f"use {FAKE_KEY} and {OTHER_KEY}"
        client.chat.completions.create(model=oc.AI_MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=50)
        text = "".join(path.read_text(encoding="utf-8") for path in self.log_dir.glob("*.jsonl"))
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(OTHER_KEY, text)
        (entry,) = self.entries()
        self.assertEqual(entry["request"]["messages"][0]["content"], "use [REDACTED] and [REDACTED]")
        self.assertEqual(provider.bodies[0]["messages"][0]["content"], prompt)   # the AI got the prompt as it was

    def test_the_answer_the_app_receives_and_the_request_sent_are_unchanged(self):
        answer = {"content": "The answer, exactly.", "reasoning_content": "private thinking"}
        wrapped, sent = self.wrapped(answer)
        bare, _ = self.bare(answer)
        messages = [{"role": "user", "content": "Hi"}]
        got = wrapped.chat.completions.create(model=oc.AI_MODEL, messages=messages, max_tokens=150)
        plain = bare.chat.completions.create(model=oc.AI_MODEL, messages=messages, max_tokens=150)
        ai_thinking.strip_thinking(plain)    # what the wrapper always did before this card
        self.assertEqual(got.model_dump_json(), plain.model_dump_json())
        self.assertEqual(sent.bodies[0], {"model": oc.AI_MODEL, "messages": messages, "max_tokens": 150 + 4000})
        self.assertIsNone(oc.AI_THINKING)

    def test_a_failed_request_still_logs_its_seconds_and_request(self):
        client, _ = self.wrapped({"content": "x"})
        with mock.patch.object(type(client.chat.completions), "create", side_effect=RuntimeError("down")), \
                mock.patch.object(ai_thinking, "clock", side_effect=[1.0, 1.75]), self.assertRaises(RuntimeError):
            client.chat.completions.create(model=oc.AI_MODEL, messages=[{"role": "user", "content": "Hi"}])
        (entry,) = self.entries()
        self.assertEqual((entry["duration_s"], entry["error"]), (0.75, "RuntimeError: down"))
        self.assertEqual(entry["request"]["messages"], [{"role": "user", "content": "Hi"}])

    def test_inside_the_replay_tool_the_real_clock_is_used(self):
        missing = object()
        saved = sys.modules.get("replay.pins", missing)
        sys.modules["replay.pins"] = SimpleNamespace(real_perf_counter=lambda: 7.0)
        try:
            self.assertEqual(ai_thinking.clock(), 7.0)
        finally:
            if saved is missing:
                del sys.modules["replay.pins"]
            else:
                sys.modules["replay.pins"] = saved


class PygameWindowUntouchedTests(unittest.TestCase):
    def test_importing_the_web_page_leaves_the_pygame_window_as_it_was(self):
        code = ("import web.app, pygame_narrative_display as d; "
                "assert d._client is None; "
                "assert d.start_narrative_display.__module__ == 'pygame_narrative_display'; "
                "assert d.start_narrative_display.__qualname__ == 'start_narrative_display'; print('ok')")
        env = dict(os.environ, PYTHONPATH=str(REPO), PYGAME_HIDE_SUPPORT_PROMPT="1")
        result = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env, capture_output=True, text=True,
                                timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "ok")


if __name__ == "__main__":
    unittest.main()

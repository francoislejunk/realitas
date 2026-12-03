"""Tests for the map-drawing call's own answer room (card #27).

Only the LAYOUT_GENERATION call gets the larger limit; every other call keeps
its own, and how hard the AI thinks is unchanged. A cut-off is printed, and the
redo and fallback layout still work. Every model call goes through the real
openai client, built by openrouter_config.create_client(), over a fake HTTP
transport: no network, no real key and no real model are involved.

    python3 -m pytest -p no:cacheprovider -q tests/test_layout_answer_room.py
"""
import contextlib
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

FAKE_KEY = "rfl-" + "f4k3" * 12
# Like tests/test_ai_room_and_thinking.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
THINKING = "The office is cramped; the terminal goes against the north wall, the door stays clear."
LAYOUT = {
    "rooms": [{"id": "office", "name": "Audit Office", "x": 1, "y": 1, "width": 20, "height": 15}],
    "walls": [{"id": "north", "start": [1, 1], "end": [21, 1], "has_door": True, "door_position": 0.5}],
    "furniture": [{"name": "Audit Terminal", "x": 3, "y": 3, "width": 2, "height": 1, "type": "furniture"}],
}
GOOD = {"content": "```json\n" + json.dumps(LAYOUT) + "\n```", "reasoning_content": THINKING}
CUT_EMPTY = {"content": "", "reasoning_content": THINKING, "finish_reason": "length"}
CUT_PARTIAL = {"content": '```json\n{"rooms": [{"id": "office", "na', "reasoning_content": THINKING,
               "finish_reason": "length"}
CUT_OFF = "Answer cut off (finish_reason length"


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
    import llm_layout_generator as llg
    from location_sizer import LocationSizer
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
    """The HTTP side of the AI: records every request body and answers from a script. The last answer repeats."""

    def __init__(self, *answers):
        self.answers = list(answers) or [GOOD]
        self.bodies = []

    def serve(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        message = {"role": "assistant", "content": answer.get("content", "")}
        if "reasoning_content" in answer:
            message["reasoning_content"] = answer["reasoning_content"]
        return httpx2.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": 1796256000, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": answer.get("finish_reason", "stop"), "message": message}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        })


class LayoutRoomCase(unittest.TestCase):
    """A scratch log folder, a fake key, no real sleeping, and clients over a fake transport."""

    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="t-layout-room-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)
        patches = [
            mock.patch.object(ai_thinking, "LOG_DIR", self.scratch / "logs" / "ai_thinking"),
            mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY}),
            mock.patch.object(oc.time, "sleep", lambda *args, **kwargs: None),
            mock.patch.object(oc, "AI_THINKING", None),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.out = io.StringIO()

    @contextlib.contextmanager
    def fake_ai(self, *answers):
        """Every client built inside this block talks to one FakeProvider."""
        provider = FakeProvider(*answers)

        def build(**kwargs):
            return openai.OpenAI(max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(provider.serve)),
                                 **kwargs)

        with mock.patch.object(oc, "OpenAI", build), contextlib.redirect_stdout(self.out):
            yield provider

    def draw_map(self, *answers):
        with self.fake_ai(*answers) as provider:
            generator = llg.LLMLayoutGenerator(width=24.0, height=18.0, use_vision=False)
            layout = generator.generate("A cramped audit office with one terminal.", "Audit Office", "interior")
        return layout, provider

    def furniture(self, layout):
        return [obstacle.name for obstacle in layout.obstacles]

    def assert_fallback(self, layout):
        self.assertEqual(list(layout.rooms), ["main"])
        self.assertIn("Filing Cabinet", self.furniture(layout))


class RoomTests(LayoutRoomCase):
    def test_map_call_sends_its_own_larger_room(self):
        layout, provider = self.draw_map(GOOD)
        self.assertEqual(llg.LAYOUT_ANSWER_LIMIT, 16000)
        self.assertEqual(len(provider.bodies), 1)
        self.assertEqual(provider.bodies[0]["max_tokens"], 16000 + 4000)
        self.assertEqual(provider.bodies[0]["model"], oc.AI_MODEL)
        self.assertNotIn("reasoning_effort", provider.bodies[0])
        self.assertEqual(list(layout.rooms), ["office"])
        self.assertEqual(self.furniture(layout), ["Audit Terminal"])

    def test_other_calls_keep_their_previous_room(self):
        with self.fake_ai({"content": "Fine."}) as provider:
            client = oc.create_openrouter_client()
            client.chat.completions.create(model=oc.AI_MODEL, messages=[{"role": "user", "content": "Hi"}], max_tokens=150)
            oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}], max_tokens=500, call_name="NARRATION")
            oc.robust_llm_call(client, [{"role": "user", "content": "Hi"}])
            with mock.patch.dict(os.environ, {"LOCATION_SIZER_USE_LLM": "1"}):
                LocationSizer.decide("Back Office")  # a real caller: location_sizer.py, LOCATION_SIZER, 220
        self.assertEqual([body["max_tokens"] for body in provider.bodies], [150 + 4000, 500 + 4000, 500 + 4000, 220 + 4000])

    def test_thinking_and_ai_settings_are_unchanged(self):
        lines = (REPO / "openrouter_config.py").read_text(encoding="utf-8").splitlines()
        self.assertIn('AI_BASE_URL = "https://api.refuseless.com/v1"', lines)
        index = lines.index('AI_MODEL = "deepseek-v4.1-flash-abliterated-fast"')
        self.assertEqual(lines[index + 1], "AI_THINKING = None")
        self.assertEqual(ai_thinking.THINKING_ROOM, {None: 4000, "low": 4000, "high": 8000, "max": 16000, "off": 0})
        with mock.patch.object(oc, "AI_THINKING", "high"):  # the room is added on top; the effort is untouched
            _, provider = self.draw_map(GOOD)
        self.assertEqual((provider.bodies[0]["max_tokens"], provider.bodies[0]["reasoning_effort"]), (16000 + 8000, "high"))


class CutOffTests(LayoutRoomCase):
    def test_cut_off_then_redo_draws_the_real_map(self):
        layout, provider = self.draw_map(CUT_EMPTY, GOOD)
        self.assertEqual([body["max_tokens"] for body in provider.bodies], [20000, 20000])
        self.assertEqual(self.furniture(layout), ["Audit Terminal"])
        self.assertIn(f"[LAYOUT_GENERATION] {CUT_OFF}, 22 tokens used, attempt 1/3)", self.out.getvalue())

    def test_cut_off_every_time_falls_back(self):
        layout, provider = self.draw_map(CUT_EMPTY)
        self.assertEqual(len(provider.bodies), 3)
        self.assert_fallback(layout)
        self.assertEqual(self.out.getvalue().count(CUT_OFF), 3)
        self.assertIn("[LAYOUT_GENERATION] Failed after 3 attempts", self.out.getvalue())

    def test_cut_off_mid_answer_is_shown_and_falls_back(self):
        layout, provider = self.draw_map(CUT_PARTIAL)
        self.assertEqual(len(provider.bodies), 1)  # today's behaviour: no redo for a partial answer
        self.assert_fallback(layout)
        self.assertIn(f"[LAYOUT_GENERATION] {CUT_OFF}", self.out.getvalue())

    def test_complete_answer_shows_no_cut_off(self):
        layout, _ = self.draw_map(GOOD)
        self.assertEqual(self.furniture(layout), ["Audit Terminal"])
        self.assertNotIn(CUT_OFF, self.out.getvalue())


if __name__ == "__main__":
    unittest.main()

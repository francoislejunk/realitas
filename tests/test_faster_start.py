"""Tests for the faster start (Realitas card #398).

No network, no key and no real model: the AI is a fake client, or the real
openai client over a fake HTTP transport. Overlap is proven with barriers: a
barrier only opens when all its calls are waiting at the same time, so calls
made one after another would time out.

    python3 -m pytest -p no:cacheprovider -q tests/test_faster_start.py
"""
import ast
import contextlib
import importlib
import io
import json
import logging
import os
import re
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

FIXTURES = REPO / "tests" / "fixtures" / "faster_start"
MAIN_FILE = REPO / "MAIN" / "redesigned_main.py"
VOICE_FILE = REPO / "agents" / "internal_voice_creator_agent.py"
REPLAY_INPUTS = REPO / "tests" / "fixtures" / "replay" / "inputs.txt"
SCRATCH_ROOT = REPO / "replay" / "runs" / "_tests"
FAKE_KEY = "rfl-" + "f4k3" * 12
SWITCHES = ("REALITAS_PARALLEL_START", "REALITAS_START_CONCURRENCY", "REALITAS_INITIAL_MEMORY_PIECES",
            "REALITAS_STRICT_GROUNDING")
# Like tests/test_replay.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
WAIT = 10  # seconds a barrier waits before it counts as "the calls did not overlap"


def _import_without_dotenv(name):
    """openrouter_config runs load_dotenv(override=True); keep a local .env out of the tests."""
    saved = dict(os.environ)
    try:
        return importlib.import_module(name)
    finally:
        os.environ.clear()
        os.environ.update(saved)


try:
    import openai
    try:
        import httpx2
    except ImportError:  # plain openai releases use httpx
        import httpx as httpx2
    oc = _import_without_dotenv("openrouter_config")
    import ai_thinking
    import parallel_calls
    import memory_consistency
    from actor_sheet import SFactorType, StatusType
    ivc = _import_without_dotenv("agents.internal_voice_creator_agent")
    from agents.internal_voice_interpreter_agent import InternalVoiceInterpreterAgent
    vss = _import_without_dotenv("vessel_selection_system")
    from replay import EXIT_OK, store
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


class StartCase(unittest.TestCase):
    """The switches unset (their defaults), a normal run (not the replay tool), a scratch folder."""

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in SWITCHES:
            os.environ.pop(name, None)
        normal = mock.patch.object(ai_thinking, "run_mode", lambda: "normal")
        normal.start()
        self.addCleanup(normal.stop)
        self.scratch = Path(tempfile.mkdtemp(prefix="t-faster-start-"))
        self.addCleanup(shutil.rmtree, self.scratch, True)


class Clock:
    """Start and end times of calls, safe to use from several threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.events = []

    def note(self, what, **details):
        with self.lock:
            self.events.append(dict(details, what=what, at=time.monotonic(),
                                    thread=threading.current_thread().name))

    def of(self, what):
        with self.lock:
            return [e for e in self.events if e["what"] == what]


# -- the parallel helper ---------------------------------------------------------------------------


class ParallelHelperTests(StartCase):
    def test_settings_and_their_defaults(self):
        self.assertEqual(parallel_calls.START_CONCURRENCY, 4)
        self.assertEqual(parallel_calls.CONCURRENCY_ENV, "REALITAS_START_CONCURRENCY")
        self.assertEqual(parallel_calls.PARALLEL_ENV, "REALITAS_PARALLEL_START")
        self.assertEqual(parallel_calls.start_concurrency(), 4)
        self.assertTrue(parallel_calls.switch_on())
        for value, expected in (("2", 2), ("0", 4), ("-1", 4), ("many", 4)):
            os.environ["REALITAS_START_CONCURRENCY"] = value
            self.assertEqual(parallel_calls.start_concurrency(), expected, value)
        for value in ("0", "false", "OFF", "no"):
            os.environ["REALITAS_PARALLEL_START"] = value
            self.assertFalse(parallel_calls.switch_on(), value)
        os.environ["REALITAS_PARALLEL_START"] = "1"
        self.assertTrue(parallel_calls.switch_on())

    def test_jobs_overlap_and_results_keep_job_order(self):
        barrier = threading.Barrier(3, timeout=WAIT)

        def job(number, pause):
            def run():
                barrier.wait()  # opens only when all three run at the same time
                time.sleep(pause)
                return number
            return run

        # The first job finishes last: results still come back in job order.
        self.assertEqual(parallel_calls.run_together([job(1, 0.3), job(2, 0.0), job(3, 0.1)]), [1, 2, 3])

    def test_every_job_finishes_then_the_first_error_in_job_order_is_raised(self):
        finished = []

        def slow_error():
            time.sleep(0.2)
            raise ValueError("first job")

        def quick_error():
            raise KeyError("second job")

        def fine():
            time.sleep(0.3)
            finished.append("third job")
            return 3

        with self.assertRaises(ValueError):
            parallel_calls.run_together([slow_error, quick_error, fine])
        self.assertEqual(finished, ["third job"])

    def test_no_more_than_start_concurrency_jobs_at_once(self):
        os.environ["REALITAS_START_CONCURRENCY"] = "2"
        lock = threading.Lock()
        running = {"now": 0, "most": 0}

        def job():
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
            time.sleep(0.15)
            with lock:
                running["now"] -= 1

        parallel_calls.run_together([job] * 5)
        self.assertEqual(running["most"], 2)

    def _assert_one_after_another(self):
        clock = Clock()

        def job(number):
            def run():
                clock.note("start", number=number)
                time.sleep(0.02)
                clock.note("end", number=number)
                return number
            return run

        self.assertEqual(parallel_calls.run_together([job(1), job(2), job(3)]), [1, 2, 3])
        order = [(e["what"], e["number"]) for e in clock.events]
        self.assertEqual(order, [("start", 1), ("end", 1), ("start", 2), ("end", 2), ("start", 3), ("end", 3)])
        self.assertEqual({e["thread"] for e in clock.events}, {threading.current_thread().name})

        background = parallel_calls.start_in_background(lambda: threading.current_thread().name)
        self.assertFalse(background.in_background)
        self.assertTrue(background.done())  # it already ran, in place, as before card #398
        self.assertEqual(background.wait(), threading.current_thread().name)

    def test_kill_switch_runs_everything_one_after_another(self):
        os.environ["REALITAS_PARALLEL_START"] = "0"
        self._assert_one_after_another()

    def test_replay_tool_runs_everything_one_after_another_in_a_fixed_order(self):
        for mode in ("record", "replay", "live"):
            with self.subTest(mode=mode), mock.patch.object(ai_thinking, "run_mode", lambda mode=mode: mode):
                self.assertTrue(parallel_calls.replay_tool_running())
                self.assertFalse(parallel_calls.can_overlap())
                self._assert_one_after_another()

    def test_background_job_returns_at_once_and_wait_gives_its_result(self):
        release = threading.Event()

        def job():
            release.wait(WAIT)
            return "memories written"

        background = parallel_calls.start_in_background(job, name="t-background")
        self.assertTrue(background.in_background)
        self.assertFalse(background.done())
        release.set()
        self.assertEqual(background.wait(), "memories written")

        def broken():
            raise RuntimeError("the memories failed")

        with self.assertRaises(RuntimeError):
            parallel_calls.start_in_background(broken).wait()


# -- item 1: the three characters -----------------------------------------------------------------

ARCHETYPES = {  # meets VesselSelectionSystem._meets_archetype for options 1, 2 and 3
    1: ({"swiftness": 3, "sociability": 1, "sturdiness": 2, "smarts": 2, "shadow": 4}, {"Stealth": 3}),
    2: ({"swiftness": 2, "sociability": 4, "sturdiness": 2, "smarts": 2, "shadow": 1}, {"Barter": 2}),
    3: ({"swiftness": 2, "sociability": 2, "sturdiness": 4, "smarts": 2, "shadow": 2}, {"Endurance": 2}),
}
OCCUPATIONS = {1: "Lamplighter", 2: "Ferryman", 3: "Bookbinder"}


class FakeSFactors:
    def __init__(self, values):
        self.values = values

    def get_factor(self, factor):
        return self.values[factor.name.lower()]


def fake_vessel(option, city):
    s_factors, skills = ARCHETYPES[option]
    sheet = SimpleNamespace(
        name=f"Vessel {option}", occupation=OCCUPATIONS[option], location=city, faction="None",
        s_factors=FakeSFactors(s_factors), skills=dict(skills),
        statuses={status: SimpleNamespace(value=3) for status in (StatusType.STAMINA, StatusType.SPIRIT, StatusType.SUPPLY)},
    )
    return SimpleNamespace(sheet=sheet)


class FakeCreator:
    """generate_user_actor() for the vessel options; ``cities`` gives each option's city per try."""

    def __init__(self, cities, barrier=None, fail_remakes=()):
        self.cities = cities
        self.barrier = barrier
        self.fail_remakes = set(fail_remakes)  # options whose every try after the first fails
        self.clock = Clock()
        self.tries = {}
        self.lock = threading.Lock()

    def generate_user_actor(self, context=""):
        option = int(re.search(r"Character (\d+) of", context).group(1))
        with self.lock:
            self.tries[option] = self.tries.get(option, 0) + 1
            attempt = self.tries[option]
        self.clock.note("start", option=option, attempt=attempt, context=context)
        if option in self.fail_remakes and attempt > 1:
            raise RuntimeError("fake creator: this try fails")
        if self.barrier is not None and attempt == 1:
            self.barrier.wait()  # the first tries of all options must be running together
        time.sleep(0.02)
        city = self.cities[option][min(attempt, len(self.cities[option])) - 1]
        self.clock.note("end", option=option, attempt=attempt)
        return fake_vessel(option, city)


class CharacterTests(StartCase):
    def make(self, creator):
        no_canon = mock.patch.object(vss, "load_generated_cities", lambda: [])
        no_canon.start()
        self.addCleanup(no_canon.stop)
        return vss.VesselSelectionSystem(creator, self.scratch, rag_system=None)

    def assert_shape(self, options):
        for number, option in enumerate(options, 1):
            self.assertEqual(set(option), {"actor", "name", "occupation", "s_factors", "skills", "statuses"})
            self.assertEqual(option["name"], f"Vessel {number}")
            self.assertEqual(option["occupation"], OCCUPATIONS[number])
            self.assertEqual(set(option["s_factors"]), {factor.name for factor in SFactorType})
            self.assertEqual(set(option["statuses"]), {"STAMINA", "SPIRIT", "SUPPLY"})

    def test_three_characters_are_made_at_the_same_time_and_come_back_in_order(self):
        creator = FakeCreator({1: ["Vellmar"], 2: ["Kesh"], 3: ["Orrin"]}, barrier=threading.Barrier(3, timeout=WAIT))
        options = self.make(creator).generate_vessel_options(num_options=3)
        self.assert_shape(options)
        self.assertEqual(creator.tries, {1: 1, 2: 1, 3: 1})
        for start in creator.clock.of("start"):
            # No option sees the others' cities on its first try.
            self.assertIn("Already used locations: None yet", start["context"])

    def test_a_clash_remakes_that_option_with_the_cities_already_used(self):
        creator = FakeCreator({1: ["Vellmar"], 2: ["Vellmar", "Kesh"], 3: ["Orrin"]},
                              barrier=threading.Barrier(3, timeout=WAIT))
        options = self.make(creator).generate_vessel_options(num_options=3)
        self.assert_shape(options)
        self.assertEqual([o["actor"].sheet.location for o in options], ["Vellmar", "Kesh", "Orrin"])
        self.assertEqual(creator.tries, {1: 1, 2: 2, 3: 1})
        remake = [s for s in creator.clock.of("start") if s["attempt"] == 2]
        self.assertEqual(len(remake), 1)
        # Today's full prompt: the city of option 1 (accepted before it) is listed as used.
        self.assertIn("Already used locations: vellmar", remake[0]["context"])
        first_ends = [e["at"] for e in creator.clock.of("end") if e["attempt"] == 1]
        self.assertGreaterEqual(remake[0]["at"], max(first_ends))

    def test_a_failed_remake_keeps_the_first_try(self):
        creator = FakeCreator({1: ["Vellmar"], 2: ["Vellmar"], 3: ["Orrin"]},
                              barrier=threading.Barrier(3, timeout=WAIT), fail_remakes={2})
        options = self.make(creator).generate_vessel_options(num_options=3)
        self.assert_shape(options)  # still 3 options, in order
        self.assertEqual([o["actor"].sheet.location for o in options], ["Vellmar", "Vellmar", "Orrin"])
        self.assertEqual(creator.tries, {1: 1, 2: 6, 3: 1})  # the first try, then 5 failed tries to make it again

    def test_kill_switch_makes_them_one_after_another_as_before(self):
        os.environ["REALITAS_PARALLEL_START"] = "0"
        creator = FakeCreator({1: ["Vellmar"], 2: ["Kesh"], 3: ["Orrin"]})
        options = self.make(creator).generate_vessel_options(num_options=3)
        self.assert_shape(options)
        starts, ends = creator.clock.of("start"), creator.clock.of("end")
        self.assertEqual([s["option"] for s in starts], [1, 2, 3])
        for before, after in zip(ends, starts[1:]):
            self.assertLessEqual(before["at"], after["at"])
        self.assertIn("Already used locations: None yet", starts[0]["context"])
        self.assertIn("Already used locations: vellmar", starts[1]["context"])
        self.assertIn("kesh", starts[2]["context"].split("Already used locations:")[1].splitlines()[0])


# -- item 2: the 30 memories ----------------------------------------------------------------------

ACTOR = "Ilse Brandt"
BACKSTORY = "Lives/works in Vellmar. Works as a Lamplighter. Is 31 years old."
PERSONALITY = "**CHARACTER:** Ilse Brandt\n**OCCUPATION:** Lamplighter"
OUTLINE = "Family: mother Hana (alive), father Josef (dead), no brothers or sisters\nGrew up in Vellmar"
CATEGORIES = [spec[0] for spec in ivc.INITIAL_MEMORY_CATEGORIES] if MISSING is None else []


def single_call_prompt():
    """Today's single-answer prompt for ACTOR, word for word (the template is a copy of the old code)."""
    template = (FIXTURES / "single_call_prompt.txt").read_text(encoding="utf-8")
    for name, value in (("actor_name", ACTOR), ("backstory", BACKSTORY), ("personality_prompt", PERSONALITY),
                        ("worldbuilding_section", "")):
        template = template.replace("{" + name + "}", value)
    return template.replace("{{", "{").replace("}}", "}")


def asked_categories(prompt):
    section = prompt.split("**MEMORY CATEGORIES (create 2 memories each):**", 1)[1]
    return re.findall(r"^\d+\. (\w+) - ", section.split("\n\n", 1)[0], flags=re.MULTILINE)


class FakeMemoryAI:
    """chat.completions.create() for the memory agent; answers the outline or the categories asked."""

    def __init__(self, outline=OUTLINE, barrier=None, broken_category=None):
        self.outline = outline
        self.barrier = barrier
        self.broken_category = broken_category  # the piece asking for it never gets usable JSON
        self.clock = Clock()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        prompt = kwargs["messages"][0]["content"]
        kind = "outline" if prompt.startswith("Write a short life outline") else "memories"
        self.clock.note("start", kind=kind, prompt=prompt, max_tokens=kwargs.get("max_tokens"))
        if kind == "outline":
            content = self.outline
        elif self.broken_category in asked_categories(prompt):
            content = "this is not JSON"
        else:
            if self.barrier is not None:
                self.barrier.wait()
            content = json.dumps({
                category: [{"content": f"a quiet {category} memory, number {n}.", "emotional_tone": "calm"}
                           for n in (1, 2)]
                for category in asked_categories(prompt)
            })
        self.clock.note("end", kind=kind)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
                               usage=None)


class MemoryTests(StartCase):
    def make(self, client):
        agent = ivc.InternalVoiceCreatorAgent.__new__(ivc.InternalVoiceCreatorAgent)
        agent.client = client
        agent.logger = logging.getLogger("test_faster_start")
        agent.storage_directory = self.scratch
        agent.rag_system = None
        agent.used_phrases = set()
        agent.recent_outputs = []
        agent.max_recent_outputs = 20
        agent.created_memories = {}
        return agent

    def write(self, agent):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(oc.time, "sleep", lambda *a, **k: None):
            result = agent.create_initial_memories(actor_name=ACTOR, personality_prompt=PERSONALITY, backstory=BACKSTORY)
        return result, out.getvalue()

    def test_switch_name_and_default(self):
        self.assertEqual(ivc.INITIAL_MEMORY_PIECES_ENV, "REALITAS_INITIAL_MEMORY_PIECES")
        self.assertEqual(ivc.initial_memory_pieces(), 3)
        self.assertEqual(ivc.initial_memory_category_groups(3), [CATEGORIES[0:5], CATEGORIES[5:10], CATEGORIES[10:15]])
        self.assertEqual(ivc.piece_answer_limit(CATEGORIES[0:5]), 2000)

    def test_outline_first_then_three_pieces_at_the_same_time_in_todays_order(self):
        client = FakeMemoryAI(barrier=threading.Barrier(3, timeout=WAIT))
        agent = self.make(client)
        result, printed = self.write(agent)

        starts = client.clock.of("start")
        self.assertEqual([s["kind"] for s in starts], ["outline", "memories", "memories", "memories"])
        outline_end = client.clock.of("end")[0]
        self.assertEqual(outline_end["kind"], "outline")
        self.assertTrue(all(s["at"] >= outline_end["at"] for s in starts[1:]))
        self.assertEqual(starts[0]["max_tokens"], 800)

        pieces = sorted((asked_categories(s["prompt"]), s) for s in starts[1:])
        self.assertEqual(sorted(p for p, _ in pieces), sorted([CATEGORIES[0:5], CATEGORIES[5:10], CATEGORIES[10:15]]))
        for categories, start in pieces:
            self.assertIn(OUTLINE, start["prompt"])
            self.assertIn(f"{len(categories)} categories total ({2 * len(categories)} memories)", start["prompt"])
            self.assertEqual(start["max_tokens"], 2000)

        self.assertEqual(list(result), CATEGORIES)  # today's category order
        self.assertEqual(sum(len(memories) for memories in result.values()), 30)
        self.assertEqual(sum(len(m) for m in agent.created_memories.values()), 30)
        saved = json.loads((self.scratch / "internal_voice" / "created_memories.json").read_text(encoding="utf-8"))
        self.assertEqual(sum(len(m) for m in saved.values()), 30)
        self.assertIn("consistency check: 0 possible contradiction(s)", printed)

    def test_switch_set_to_one_is_todays_single_call_word_for_word(self):
        os.environ["REALITAS_INITIAL_MEMORY_PIECES"] = "1"
        client = FakeMemoryAI()
        result, _ = self.write(self.make(client))
        starts = client.clock.of("start")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["prompt"], single_call_prompt().strip())
        self.assertEqual(starts[0]["max_tokens"], 6000)
        self.assertEqual(list(result), CATEGORIES)
        self.assertEqual(sum(len(memories) for memories in result.values()), 30)

    def test_kill_switch_is_todays_single_call_word_for_word(self):
        os.environ["REALITAS_PARALLEL_START"] = "0"
        os.environ["REALITAS_INITIAL_MEMORY_PIECES"] = "3"  # the kill switch wins
        self.assertEqual(ivc.initial_memory_pieces(), 1)
        client = FakeMemoryAI()
        result, _ = self.write(self.make(client))
        starts = client.clock.of("start")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["prompt"], single_call_prompt().strip())
        self.assertEqual(starts[0]["max_tokens"], 6000)
        self.assertEqual(list(result), CATEGORIES)
        self.assertEqual(sum(len(memories) for memories in result.values()), 30)

    def test_a_failed_piece_is_named_with_its_memory_count(self):
        client = FakeMemoryAI(broken_category="relationship")
        result, printed = self.write(self.make(client))
        self.assertIn("Memory piece 2 of 3 (relationship, location, childhood, education, loss) failed: "
                      "0 of 10 memories made", printed)
        self.assertNotIn("Memory piece 1 of 3", printed)
        self.assertNotIn("Memory piece 3 of 3", printed)
        self.assertEqual(list(result), CATEGORIES[0:5] + CATEGORIES[10:15])
        self.assertEqual(sum(len(memories) for memories in result.values()), 20)

    def test_a_short_piece_is_named_with_its_memory_count(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ivc.warn_about_short_pieces([["family", "job"], ["friends"]],
                                        [{"family": [{"content": "a"}, {"content": "b"}], "job": [{"content": "c"}]},
                                         {"friends": [{"content": "d"}, {"content": "e"}]}])
        self.assertEqual(out.getvalue().strip(),
                         "[CREATE_INITIAL_MEMORIES] ⚠️ Memory piece 1 of 2 (family, job) came back short: "
                         "3 of 4 memories made")

    def test_piece_prompt_with_every_category_and_no_outline_is_the_single_answer_prompt(self):
        built = ivc.InternalVoiceCreatorAgent._initial_memories_piece_prompt(
            actor_name=ACTOR, backstory=BACKSTORY, personality_prompt=PERSONALITY,
            worldbuilding_section="", outline_section="", categories=CATEGORIES)
        self.assertEqual(built, single_call_prompt())

    def test_no_outline_falls_back_to_the_single_call(self):
        client = FakeMemoryAI(outline="")
        result, printed = self.write(self.make(client))
        kinds = [s["kind"] for s in client.clock.of("start")]
        self.assertEqual(kinds, ["outline"] * oc.RetryConfig.MAX_RETRIES + ["memories"])
        self.assertEqual(client.clock.of("start")[-1]["prompt"], single_call_prompt().strip())
        self.assertEqual(sum(len(memories) for memories in result.values()), 30)
        self.assertIn("writing the memories in one answer", printed)


class SheetReadByTheJob:
    """An actor sheet that fails the test if the background memory job reads it."""

    def __getattr__(self, name):
        raise AssertionError(f"the memory job read actor.sheet.{name}")


class PreparedMemoryInputTests(StartCase):
    def test_the_memory_job_gets_prebuilt_prompts_and_never_reads_the_sheet(self):
        sheet = SimpleNamespace(name=ACTOR, occupation="Lamplighter", age=31, location="Vellmar",
                                personality_traits={"internal": "watchful", "external": "quiet"},
                                goals=["find the archive"])
        actor = SimpleNamespace(sheet=sheet)
        system = vss.VesselSelectionSystem(SimpleNamespace(), self.scratch, rag_system=None)
        prepared = system.prepare_memories_for_actor(actor)  # on the main thread, before the job
        self.assertIsNone(prepared["error"])
        self.assertEqual(prepared["personality_prompt"], system._build_personality_prompt(actor))
        self.assertEqual(prepared["backstory"], system._build_backstory(actor))
        self.assertEqual((prepared["actor_name"], prepared["location"]), (ACTOR, "Vellmar"))

        actor.sheet = SheetReadByTheJob()  # the main thread goes on changing the actor
        received = []

        class FakeVoiceCreator:
            def __init__(self, storage_directory=None, rag_system=None):
                pass

            def create_initial_memories(self, **kwargs):
                received.append(kwargs)
                return {"family": [{"content": "a quiet family memory.", "emotional_tone": "calm"}]}

        key_memories = mock.Mock()
        out = io.StringIO()
        with mock.patch.object(vss, "InternalVoiceCreatorAgent", FakeVoiceCreator), \
                mock.patch.object(vss, "INTERNAL_VOICE_AVAILABLE", True), \
                mock.patch("key_memories_system.get_key_memories", return_value=key_memories), \
                contextlib.redirect_stdout(out):
            job = parallel_calls.start_in_background(
                lambda: system.create_memories_for_actor(prepared=prepared), name="t-initial-memories")
            job.wait()

        self.assertNotIn("Memory generation failed", out.getvalue())
        self.assertEqual(received, [{"actor_name": ACTOR, "personality_prompt": prepared["personality_prompt"],
                                     "backstory": prepared["backstory"]}])
        saved = key_memories.create_memory.call_args.kwargs
        self.assertEqual((saved["location"], saved["actors_involved"]), ("Vellmar", [ACTOR]))
        self.assertIn("ilse_brandt", saved["tags"])


class ConsistencyCheckTests(unittest.TestCase):
    def test_finds_the_plain_contradictions(self):
        cases = {
            "one person, two names": (["My mother Hana taught me to read.", "Then Mira, my mother, left for the coast."], 1),
            "same name twice": (["My mother Hana sang.", "Hana, my mother, never sang again."], 0),
            "only child with a brother": (["You were an only child.", "Your older brother carried you home."], 1),
            "two home towns": (["You grew up in Vellmar.", "You were born in Kesh."], 1),
            "nothing wrong": ({"family": [{"content": "My father Josef fixed lamps."}],
                               "location": [{"content": "You grew up in Vellmar."}]}, 0),
        }
        for name, (memories, expected) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(memory_consistency.count_contradictions(memories), expected,
                                 memory_consistency.find_contradictions(memories))

    def test_command_line_reads_a_memories_file(self):
        folder = Path(tempfile.mkdtemp(prefix="t-consistency-"))
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "created_memories.json"
        path.write_text(json.dumps({"family": [{"content": "My mother Hana."}, {"content": "Mira, my mother."}]}),
                        encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(memory_consistency.main([str(path)]), 0)
        self.assertIn("1 possible contradiction(s)", out.getvalue())


# -- item 3 (dropped) and 4C: the map stays before the opening Inner Voice -------------------------


def _function(tree, name):
    return next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)


def _call_name(call):
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _identifiers(function):
    """Names, attributes and imported modules used in a function, its docstring left out."""
    found = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


class OpeningOrderTests(unittest.TestCase):
    """The opening Inner Voice is built from the drawn map (Master Frank: the map comes first)."""

    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(MAIN_FILE.read_text(encoding="utf-8"))
        cls.main = _function(cls.tree, "main")

    def new_session_block(self):
        for node in ast.walk(self.main):
            if (isinstance(node, ast.If) and isinstance(node.test, ast.UnaryOp)
                    and getattr(node.test.operand, "id", None) == "resuming_session"
                    and any(isinstance(n, ast.Call) and _call_name(n) == "start_new_simulation" for n in ast.walk(node))):
                return node
        raise AssertionError("the new-session opening block was not found in main()")

    def first_line(self, root, name):
        lines = [n.lineno for n in ast.walk(root) if isinstance(n, ast.Call) and _call_name(n) == name]
        self.assertTrue(lines, f"{name}() not found")
        return min(lines)

    def opening_voice_call(self):
        for statement in self.main.body:
            if isinstance(statement, ast.Try):
                for node in ast.walk(statement):
                    if (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "_opening_iv"
                            and isinstance(node.value, ast.Call)
                            and _call_name(node.value) == "generate_unified_internal_voice"):
                        return node.value
        raise AssertionError("the opening Inner Voice is not made directly in main()")

    def test_map_is_drawn_before_the_opening_inner_voice(self):
        block = self.new_session_block()
        memories = next(n.lineno for n in ast.walk(self.main) if isinstance(n, ast.Call)
                        and _call_name(n) == "start_in_background"
                        and "create_memories_for_actor" in ast.unparse(n))
        seed = self.first_line(block, "start_new_simulation")
        interpreter = self.first_line(block, "start_voice_interpretation")
        draw_map = self.first_line(block, "sync_from_spatial_context")
        memories_done = next(n.lineno for n in ast.walk(self.main) if isinstance(n, ast.Call)
                             and _call_name(n) == "wait" and "_initial_memories" in ast.unparse(n.func))
        voice = self.opening_voice_call()
        self.assertLess(memories, seed)
        self.assertLess(seed, interpreter)
        self.assertLess(interpreter, draw_map)
        self.assertLess(draw_map, memories_done)
        self.assertLess(memories_done, voice.lineno)
        # The voice call runs on the main thread, after the map, and takes the early interpretation.
        self.assertIn("interpreted", [k.arg for k in voice.keywords])
        self.assertIn("take_voice_interpretation", ast.unparse(voice))
        # The rest spot is chosen from the drawn map right after it is drawn, before the voice.
        rest_spot = next(n.lineno for n in ast.walk(block) if isinstance(n, ast.Constant) and n.value == "straw")
        self.assertLess(draw_map, rest_spot)

    def test_memory_prompts_are_built_before_the_background_job_starts(self):
        start = next(n for n in ast.walk(self.main) if isinstance(n, ast.Call)
                     and _call_name(n) == "start_in_background" and "create_memories_for_actor" in ast.unparse(n))
        prepare = self.first_line(self.main, "prepare_memories_for_actor")
        self.assertLess(prepare, start.lineno)
        job = start.args[0]
        self.assertIsInstance(job, ast.Lambda)
        self.assertNotIn("actor", {n.id for n in ast.walk(job) if isinstance(n, ast.Name)})
        self.assertIn("prepared", [k.arg for k in job.body.keywords])

    def test_the_voice_reads_the_map_and_the_interpreter_does_not(self):
        voice_tree = ast.parse(VOICE_FILE.read_text(encoding="utf-8"))
        self.assertIn("build_spatial_facts", _identifiers(_function(voice_tree, "_generate_comment_voice")))
        interpreter = _identifiers(_function(self.tree, "_interpret_voice_situation"))
        for word in ("spatial", "obstacle", "position", "pygame", "layout", "map"):
            self.assertEqual([name for name in interpreter if word in name.lower()], [], word)

    def test_interpreter_prompt_has_no_spatial_facts(self):
        prompts = []

        def create(**kwargs):
            prompts.append(kwargs["messages"][0]["content"])
            answer = json.dumps({"primary_function": "comment", "urgency": "calm", "reasoning": "start"})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer), finish_reason="stop")])

        agent = InternalVoiceInterpreterAgent.__new__(InternalVoiceInterpreterAgent)
        agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        agent.logger = logging.getLogger("test_faster_start")
        agent.recent_functions, agent.max_recent_history = [], 5
        agent.recent_topics, agent.max_recent_topics = [], 10
        facts = mock.Mock(return_value="Landmarks:\n- Straw Pallet: (10.0, 12.0)")
        with mock.patch("spatial_context_system.build_spatial_facts", facts):
            agent.interpret_situation(scene_description="Your eyes open under a low roof.", user_action="waking up",
                                      action_outcome="The simulation begins", actor_state={},
                                      personality_context="calm")
        self.assertEqual(len(prompts), 1, "waking up must reach the interpreter's AI call")
        facts.assert_not_called()
        self.assertNotIn("Straw Pallet", prompts[0])


# -- thinking settings and the private thinking log ------------------------------------------------


class ThinkingLogTests(StartCase):
    def test_settings_are_unchanged(self):
        # Compared with the existing settings, not with a model name: the tests do not depend
        # on which model is chosen (docs/replay.md, "Switching the AI").
        self.assertIsNone(oc.AI_THINKING)
        self.assertEqual(set(oc.OpenRouterConfig.ROLE_MODELS.values()), {oc.AI_MODEL})
        self.assertEqual(oc.OpenRouterConfig.BASE_URL, oc.AI_BASE_URL)
        self.assertEqual(ai_thinking.THINKING_ROOM, {None: 4000, "low": 4000, "high": 8000, "max": 16000, "off": 0})

    def test_parallel_calls_each_write_one_intact_log_line(self):
        log_dir = self.scratch / "logs" / "ai_thinking"
        barrier = threading.Barrier(4, timeout=WAIT)
        lock = threading.Lock()
        bodies = []

        urls = []

        def serve(request):
            body = json.loads(request.content)
            with lock:
                bodies.append(body)
                urls.append(str(request.url))
            barrier.wait()  # all four requests are at the provider at the same time
            asked = body["messages"][-1]["content"]
            return httpx2.Response(200, json={
                "id": "gen-1", "object": "chat.completion", "created": 1796256000, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": f"answer to {asked}",
                                         "reasoning_content": f"thinking about {asked} " * 50}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
            })

        def build(**kwargs):
            return openai.OpenAI(max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(serve)), **kwargs)

        with mock.patch.object(ai_thinking, "LOG_DIR", log_dir), \
                mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY}), \
                mock.patch.object(oc, "OpenAI", build):
            client = oc.create_openrouter_client()

            def ask(number):
                def job():
                    answer = client.chat.completions.create(model=oc.AI_MODEL, max_tokens=50,
                                                            messages=[{"role": "user", "content": f"job {number}"}])
                    return answer.choices[0].message.content
                return job

            answers = parallel_calls.run_together([ask(n) for n in (1, 2, 3, 4)])

        self.assertEqual(answers, [f"answer to job {n}" for n in (1, 2, 3, 4)])
        self.assertEqual(urls, [oc.AI_BASE_URL.rstrip("/") + "/chat/completions"] * 4)  # the configured provider
        for body in bodies:  # what the provider got: settings untouched
            self.assertEqual(body["model"], oc.AI_MODEL)
            self.assertEqual(body["max_tokens"], 50 + ai_thinking.THINKING_ROOM[None])
            self.assertNotIn("reasoning_effort", body)
        lines = [line for path in sorted(log_dir.glob("*.jsonl"))
                 for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 4)
        entries = [json.loads(line) for line in lines]  # every line is whole JSON: nothing interleaved
        self.assertEqual(sorted(e["request"]["messages"][-1]["content"] for e in entries), [f"job {n}" for n in (1, 2, 3, 4)])
        for entry in entries:
            asked = entry["request"]["messages"][-1]["content"]
            self.assertEqual(entry["answer"], f"answer to {asked}")
            self.assertEqual(entry["thinking"], f"thinking about {asked} " * 50)
            self.assertEqual(entry["model"], oc.AI_MODEL)
            self.assertIsNone(entry["thinking_setting"])
            self.assertIsNone(entry["reasoning_effort_sent"])
            self.assertEqual(entry["limit_sent"], 50 + ai_thinking.THINKING_ROOM[None])
            self.assertTrue(entry["caller"].startswith("tests/test_faster_start.py:"), entry["caller"])


# -- record and replay stay deterministic ----------------------------------------------------------

STAND_IN = '''"""Stand-in program for tests/test_faster_start.py (not the Realitas simulation)."""
import json
import os
import threading

try:
    import httpx2
except ImportError:  # plain openai releases use httpx
    import httpx as httpx2
import openai

import parallel_calls
from openrouter_config import AI_API_KEY_ENV


def _fake_model(request):
    body = json.loads(request.content)
    asked = body["messages"][-1]["content"]
    return httpx2.Response(200, json={
        "id": "gen-1", "object": "chat.completion", "created": 1700000000, "model": body["model"],
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "answer to " + asked}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 3, "total_tokens": 6},
    })


def main():
    client = openai.OpenAI(api_key=os.environ[AI_API_KEY_ENV], base_url="https://openrouter.invalid/api/v1",
                           http_client=httpx2.Client(transport=httpx2.MockTransport(_fake_model)), max_retries=0)
    name = input("Name your traveller: ")

    def ask(number):
        def job():
            answer = client.chat.completions.create(model="fake/model-1", max_tokens=16,
                                                    messages=[{"role": "user", "content": f"vessel {number} for {name}"}])
            return threading.current_thread().name + " | " + answer.choices[0].message.content
        return job

    for line in parallel_calls.run_together([ask(n) for n in (1, 2, 3)]):
        print(line)
    input("What do you do? ")
    input("> ")


if __name__ == "__main__":
    main()
'''


class ReplayTests(unittest.TestCase):
    """The replay tool records and replays parallel jobs one after another, in job order."""

    def run_cli(self, *args):
        from replay.cli import key_env_name
        key_env = key_env_name()
        env = {k: v for k, v in os.environ.items()
               if k not in ("OPENROUTER_API_KEY", key_env, "REPLAY_CHILD_PYTHONPATH") and k not in SWITCHES}
        env[key_env] = FAKE_KEY
        env["PYTHONPATH"] = str(REPO)
        return subprocess.run([sys.executable, "-m", "replay", *args], cwd=str(REPO), env=env,
                              capture_output=True, text=True, timeout=300)

    def test_record_then_replay_with_parallel_jobs(self):
        SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix="t-faster-start-", dir=str(SCRATCH_ROOT)))
        self.addCleanup(shutil.rmtree, scratch, True)
        entry = scratch / "parallel_stand_in.py"
        entry.write_text(STAND_IN, encoding="utf-8")
        where = ["--recordings-dir", str(scratch / "recordings"), "--runs-dir", str(scratch / "runs")]

        recorded = self.run_cli("record", "parallel", "--entry", str(entry), "--inputs", str(REPLAY_INPUTS),
                                "--lore", "none", *where, "--quiet")
        self.assertEqual(recorded.returncode, EXIT_OK, recorded.stderr)
        rec_dir = scratch / "recordings" / "parallel"
        manifest = json.loads((rec_dir / store.MANIFEST).read_text(encoding="utf-8"))
        calls = store.read_calls(rec_dir, manifest["calls_file"])
        self.assertEqual([call["seq"] for call in calls], [1, 2, 3])
        self.assertEqual([call["request"]["messages"][-1]["content"] for call in calls],
                         ["vessel 1 for Mira", "vessel 2 for Mira", "vessel 3 for Mira"])
        transcript = (rec_dir / store.TRANSCRIPT).read_text(encoding="utf-8")
        self.assertIn("MainThread | answer to vessel 1 for Mira", transcript)
        self.assertIn("MainThread | answer to vessel 3 for Mira", transcript)

        for attempt in (1, 2):  # the same answers come back, run after run
            with self.subTest(replay=attempt):
                replayed = self.run_cli("replay", "parallel", *where, "--out", str(scratch / "replays" / str(attempt)),
                                        "--quiet")
                self.assertEqual(replayed.returncode, EXIT_OK, replayed.stderr)


if __name__ == "__main__":
    unittest.main()

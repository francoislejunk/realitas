"""Tests for the one AI settings spot (openrouter_config.AI_BASE_URL, AI_MODEL, AI_API_KEY_ENV).

Every model call here goes through the real openai client over a fake HTTP
transport: no network, no real key and no real model are involved.

    python3 -m unittest discover -s tests -p 'test_replay*.py' -v
"""
import contextlib
import importlib.util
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

from replay import EXIT_SETUP, cli  # noqa: E402
from replay.redact import REDACTED, SecretScanner  # noqa: E402

FAKE_KEY = "rfl-" + "f4k3" * 12
# Like tests/test_replay.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"


def _import_without_dotenv(load):
    """openrouter_config runs load_dotenv(override=True); keep a local .env out of the tests."""
    saved = dict(os.environ)
    try:
        return load()
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _load_file(name, relpath):
    """Load one module by path, without running the llm_agents package __init__."""
    spec = importlib.util.spec_from_file_location(name, REPO / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


try:
    import openai
    try:
        import httpx2
    except ImportError:  # plain openai releases use httpx
        import httpx as httpx2
    oc = _import_without_dotenv(lambda: importlib.import_module("openrouter_config"))
    diegetic = _import_without_dotenv(
        lambda: _load_file("_t_diegetic_momentum_tracker", "llm_agents/diegetic_momentum_tracker.py"))
    nua = _import_without_dotenv(lambda: _load_file("_t_nua_context_system", "llm_agents/nua_context_system.py"))
    journey = _import_without_dotenv(lambda: importlib.import_module("journey_chunking_system"))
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


class FakeModel:
    """A real openai client whose HTTP layer answers every call with ``answer``."""

    def __init__(self, answer):
        self.answer = answer
        self.bodies = []
        self.client = openai.OpenAI(
            api_key=FAKE_KEY, base_url=oc.AI_BASE_URL, max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self._serve)),
        )

    def _serve(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        return httpx2.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": self.answer}}],
        })

    def models(self):
        return [body["model"] for body in self.bodies]


class SettingsTests(unittest.TestCase):
    def test_the_three_settings(self):
        self.assertEqual(oc.AI_BASE_URL, "https://api.refuseless.com/v1")
        self.assertEqual(oc.AI_MODEL, "deepseek-v4.1-flash-abliterated-fast")
        self.assertEqual(oc.AI_API_KEY_ENV, "REALITAS_AI_API_KEY")

    def test_every_role_and_client_uses_the_settings(self):
        self.assertEqual(set(oc.OpenRouterConfig.ROLE_MODELS.values()), {oc.AI_MODEL})
        for role in ("narration", "coordination", "analysis", "interpretation", "no-such-role"):
            self.assertEqual(oc.OpenRouterConfig.get_model_for_role(role), oc.AI_MODEL, role)
        self.assertEqual(oc.OpenRouterConfig.get_default_model(), oc.AI_MODEL)
        self.assertEqual(oc.OpenRouterConfig.BASE_URL, oc.AI_BASE_URL)
        with mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: " " + FAKE_KEY + " "}):
            self.assertEqual(oc.OpenRouterConfig.get_api_key(), FAKE_KEY)
            for client in (oc.create_openrouter_client(), oc.create_role_client("narration")):
                self.assertEqual(str(client.base_url).rstrip("/"), oc.AI_BASE_URL)
                self.assertEqual(client.api_key, FAKE_KEY)

    def test_missing_key_names_the_variable(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(oc.AI_API_KEY_ENV, None)
            self.assertIsNone(oc.OpenRouterConfig.get_api_key())
            with self.assertRaises(ValueError) as caught:
                oc.OpenRouterConfig.create_client()
        self.assertIn("REALITAS_AI_API_KEY", str(caught.exception))


class CallsUseTheSettingTests(unittest.TestCase):
    def test_openai_refuses_a_call_without_model(self):
        # Control: this is the TypeError the three diegetic calls used to hit (and swallow).
        fake = FakeModel("0.7")
        with self.assertRaises(TypeError):
            fake.client.chat.completions.create(messages=[{"role": "user", "content": "x"}])
        self.assertEqual(fake.bodies, [])

    def test_diegetic_scene_energy_call_sends_the_model(self):
        fake = FakeModel("0.7")
        tracker = diegetic.DiegeticMomentumTracker(client=fake.client)
        # Keyword fallback for this input would give 0.5; 0.7 can only come from the model.
        self.assertEqual(tracker._analyze_scene_energy({"user_input": "xyz"}), 0.7)
        self.assertEqual(fake.models(), [oc.AI_MODEL])

    def test_diegetic_environmental_pressure_call_sends_the_model(self):
        fake = FakeModel("0.7")
        tracker = diegetic.DiegeticMomentumTracker(client=fake.client)
        # Keyword fallback gives 0.8, 0.6, 0.2 or 0.4; 0.7 can only come from the model.
        self.assertEqual(tracker.analyze_environmental_pressure("a plain room", None), 0.7)
        self.assertEqual(fake.models(), [oc.AI_MODEL])

    def test_diegetic_npc_pressure_call_sends_the_model(self):
        fake = FakeModel("0.7")
        tracker = diegetic.DiegeticMomentumTracker(client=fake.client)
        # Keyword fallback for this input and no NPCs gives 0.3; 0.7 can only come from the model.
        self.assertEqual(tracker.analyze_npc_driven_pressure({"user_input": "xyz"}, None), 0.7)
        self.assertEqual(fake.models(), [oc.AI_MODEL])

    def test_nua_context_calls_send_the_model(self):
        with mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY}), contextlib.redirect_stdout(io.StringIO()):
            tracker = nua.NUAContextTracker("Vendor")
            fake = FakeModel("DECEPTIVE")
            tracker.client = fake.client
            self.assertEqual(tracker._classify_action_type("I smile"), nua.ActionType.DECEPTIVE)
            fake.answer = "HOSTILE"
            self.assertEqual(tracker._determine_escalation_from_action({"narrative_description": "I smile"}),
                             nua.EscalationLevel.HOSTILE)
        self.assertEqual(fake.models(), [oc.AI_MODEL, oc.AI_MODEL])

    def test_journey_duration_call_sends_the_model(self):
        with mock.patch.dict(os.environ, {oc.AI_API_KEY_ENV: FAKE_KEY}):
            system = journey.JourneyChunkingSystem()
        fake = FakeModel("17")
        system.client = fake.client
        self.assertEqual(system._llm_estimate_duration("I walk to the pier", ""), 17.0)
        self.assertEqual(fake.models(), [oc.AI_MODEL])


class ReplayKeyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="t-ai-settings-"))
        # The tool must never see a real key or a real .env here.
        patches = [mock.patch.object(cli, "REPO_ROOT", self.root), mock.patch.dict(os.environ),
                   mock.patch.object(sys, "path", list(sys.path))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop(oc.AI_API_KEY_ENV, None)
        os.environ.pop("OPENROUTER_API_KEY", None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_key_name_comes_from_the_settings(self):
        self.assertEqual(cli.key_env_name(), oc.AI_API_KEY_ENV)
        env = cli.child_env(self.root / "sandbox", FAKE_KEY)
        self.assertEqual(env[oc.AI_API_KEY_ENV], FAKE_KEY)
        self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_key_from_environment_then_dotenv(self):
        os.environ[oc.AI_API_KEY_ENV] = FAKE_KEY
        self.assertEqual(cli._api_key(), FAKE_KEY)
        del os.environ[oc.AI_API_KEY_ENV]
        (self.root / ".env").write_text(f"{oc.AI_API_KEY_ENV}={FAKE_KEY}\n", encoding="utf-8")
        self.assertEqual(cli._api_key(), FAKE_KEY)

    def test_old_variable_is_not_used(self):
        os.environ["OPENROUTER_API_KEY"] = FAKE_KEY
        with self.assertRaises(cli.SetupError):
            cli._api_key()

    def test_record_without_key_fails_naming_the_variable(self):
        fake_sim = REPO / "tests" / "fixtures" / "replay" / "fake_sim.py"
        inputs = REPO / "tests" / "fixtures" / "replay" / "inputs.txt"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = cli.main(["record", "nokey", "--entry", str(fake_sim), "--inputs", str(inputs), "--lore", "none",
                             "--recordings-dir", str(self.root / "recordings"),
                             "--runs-dir", str(self.root / "runs"), "--quiet"])
        self.assertEqual(code, EXIT_SETUP)
        self.assertIn("REALITAS_AI_API_KEY is not set", stderr.getvalue())
        self.assertFalse((self.root / "recordings" / "nokey").exists())

    def test_scanner_strips_the_key(self):
        os.environ[oc.AI_API_KEY_ENV] = FAKE_KEY
        scanner = SecretScanner.from_environ(os.environ)
        problem = scanner.find("prompt with " + FAKE_KEY)
        self.assertIsNotNone(problem)
        self.assertNotIn(FAKE_KEY, problem)
        self.assertEqual(scanner.mask("k=" + FAKE_KEY), "k=" + REDACTED)


if __name__ == "__main__":
    unittest.main()

"""Tests for the record-and-replay tool in replay/.

The end-to-end tests record and replay tests/fixtures/replay/fake_sim.py: a tiny
program that uses the real openai client over a fake HTTP transport, so no
network, no API key and no real model are involved. They run with the project
virtualenv:

    .venv/bin/python -m pytest -p no:cacheprovider tests/test_replay*.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from replay import (  # noqa: E402
    EXIT_EXTRA_CALL, EXIT_MISMATCH, EXIT_MISSING_CALL, EXIT_NETWORK, EXIT_OK, EXIT_REJECTED, EXIT_SECRET,
)
from replay import store  # noqa: E402
from replay.calls import first_difference  # noqa: E402
from replay.cli import key_env_name  # noqa: E402
from replay.redact import REDACTED, SecretScanner, redact_sensitive_keys  # noqa: E402

try:
    import openai  # noqa: F401
    HAVE_OPENAI = True
except ImportError:
    HAVE_OPENAI = False
# Record/replay child runs use the interpreter that runs the tests.
PYTHON = sys.executable
# Without openai the end-to-end tests fail, so a wrong interpreter cannot pass by skipping.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"

FIXTURES = REPO / "tests" / "fixtures" / "replay"
FAKE_SIM = FIXTURES / "fake_sim.py"
INPUTS = FIXTURES / "inputs.txt"
TRAP_DIR = FIXTURES / "socket_trap"
SCRATCH_ROOT = REPO / "replay" / "runs" / "_tests"
# Matches none of the scanner's built-in patterns: only its env-var name gets it stripped.
FAKE_KEY = "rfl-" + "f4k3" * 12
try:
    KEY_ENV = key_env_name()
except ImportError:  # openrouter_config needs openai; without it the end-to-end tests fail below
    KEY_ENV = "REALITAS_AI_API_KEY"
CREATE_LINE = next(
    number for number, line in enumerate(FAKE_SIM.read_text(encoding="utf-8").splitlines(), 1)
    if "client.chat.completions.create(" in line
)


def make_scratch() -> Path:
    SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="t-", dir=str(SCRATCH_ROOT)))


def run_cli(*args, extra_env=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("OPENROUTER_API_KEY", KEY_ENV, "REPLAY_CHILD_PYTHONPATH")}
    env[KEY_ENV] = FAKE_KEY
    env["PYTHONPATH"] = str(REPO)
    env.update(extra_env or {})
    return subprocess.run([PYTHON, "-m", "replay", *args], cwd=str(REPO), env=env,
                          capture_output=True, text=True, timeout=300)


def variant(directory: Path, **flags) -> Path:
    """Copy fake_sim.py with some module-level flags changed (line numbers stay the same)."""
    lines = FAKE_SIM.read_text(encoding="utf-8").splitlines(keepends=True)
    for name, value in flags.items():
        index = next(i for i, line in enumerate(lines) if line.startswith(f"{name} = "))
        lines[index] = f"{name} = {value!r}\n"
    target = directory / ("fake_sim_" + "_".join(sorted(flags)) + ".py")
    target.write_text("".join(lines), encoding="utf-8")
    return target


def record(scratch: Path, name: str, entry: Path = FAKE_SIM, lore: str = "none"):
    return run_cli("record", name, "--entry", str(entry), "--inputs", str(INPUTS), "--lore", lore,
                   "--recordings-dir", str(scratch / "recordings"), "--runs-dir", str(scratch / "runs"), "--quiet")


def replay(scratch: Path, name: str, out: Path, entry: Path = None, extra_env=None):
    args = ["replay", name, "--recordings-dir", str(scratch / "recordings"), "--runs-dir", str(scratch / "runs"),
            "--out", str(out), "--quiet"]
    if entry is not None:
        args += ["--entry", str(entry)]
    return run_cli(*args, extra_env=extra_env)


def files_containing(root: Path, needle: str):
    hits = []
    for path in root.rglob("*"):
        if path.is_file() and needle.encode("utf-8") in path.read_bytes():
            hits.append(str(path))
    return hits


def write_recording(directory: Path, calls, status="ok"):
    """A tiny hand-made recording in the on-disk format."""
    directory.mkdir(parents=True)
    with open(directory / store.CALLS_FILE, "w", encoding="utf-8") as handle:
        for call in calls:
            handle.write(store.dumps_line(call) + "\n")
    (directory / store.INPUTS).write_text("hello\nquit\n", encoding="utf-8")
    manifest = {
        "format": store.FORMAT, "status": status, "calls": len(calls), "calls_file": store.CALLS_FILE,
        "calls_sha256": store.sha256_file(directory / store.CALLS_FILE), "inputs_file": store.INPUTS,
    }
    (directory / store.MANIFEST).write_text(store.dumps_pretty(manifest), encoding="utf-8")


def tiny_call(seq, ok=True):
    call = {"seq": seq, "caller": {"file": "x.py", "line": 1, "function": "f"},
            "request": {"model": "m", "messages": [{"role": "user", "content": f"q{seq}"}], "params": {}}, "ok": ok}
    if ok:
        call["response"] = {"id": f"r{seq}", "object": "chat.completion", "created": 1, "model": "m",
                            "choices": [{"index": 0, "finish_reason": "stop",
                                         "message": {"role": "assistant", "content": f"a{seq}"}}]}
    else:
        call["error"] = {"type": "openai.InternalServerError", "status_code": 500, "message": "boom"}
    return call


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.scratch = make_scratch()

    def tearDown(self):
        shutil.rmtree(self.scratch, ignore_errors=True)

    def test_first_difference_names_the_field(self):
        recorded = {"model": "m", "messages": [{"role": "system", "content": "s"},
                                               {"role": "user", "content": "hello world"}],
                    "params": {"temperature": 0.7, "max_tokens": 64}}
        self.assertIsNone(first_difference(recorded, json.loads(json.dumps(recorded))))

        live = json.loads(json.dumps(recorded))
        live["messages"][1]["content"] = "hello there"
        field, detail = first_difference(recorded, live)
        self.assertEqual(field, "messages[1].content")
        self.assertIn("character 6", detail)

        live = json.loads(json.dumps(recorded))
        live["params"]["temperature"] = 0.75
        self.assertEqual(first_difference(recorded, live)[0], "params.temperature")

        live = json.loads(json.dumps(recorded))
        live["model"] = "other"
        self.assertEqual(first_difference(recorded, live)[0], "model")

        live = json.loads(json.dumps(recorded))
        live["messages"].append({"role": "user", "content": "more"})
        self.assertEqual(first_difference(recorded, live), ("messages", "recorded 2 items, live 3 items"))

        live = json.loads(json.dumps(recorded))
        live["params"]["top_p"] = 1
        self.assertEqual(first_difference(recorded, live)[0], "params.top_p")

    def test_headers_redacted_and_secrets_found(self):
        cleaned = redact_sensitive_keys({"extra_headers": {"Authorization": "Bearer abc", "X-Title": "Realitas"},
                                         "nested": [{"api_key": "k"}]})
        self.assertEqual(cleaned["extra_headers"]["Authorization"], REDACTED)
        self.assertEqual(cleaned["extra_headers"]["X-Title"], "Realitas")
        self.assertEqual(cleaned["nested"][0]["api_key"], REDACTED)

        or_key = "sk-or-v1-" + "f4k3" * 12
        scanner = SecretScanner(["my-very-own-secret-value"])
        self.assertIsNotNone(scanner.find("key sk-ant-api03-abcdefgh123"))
        self.assertIsNotNone(scanner.find("key " + or_key))
        self.assertIsNotNone(scanner.find("x my-very-own-secret-value y"))
        self.assertIsNotNone(scanner.find("Authorization: Bearer abcdefghij0123456789xyz"))
        self.assertNotIn(or_key, scanner.find("key " + or_key))
        self.assertIsNone(scanner.find("It should contain: OPENROUTER_API_KEY=sk-or-v1-..."))
        self.assertIsNone(scanner.find(f"It should contain: {KEY_ENV}=<your key>"))
        self.assertIsNone(scanner.find("The bearer of the parcel waits by the vendor's stall."))
        self.assertEqual(scanner.mask("k=" + or_key), "k=" + REDACTED)

        # The AI key is found by the name of its variable, whatever its format.
        from_env = SecretScanner.from_environ({KEY_ENV: FAKE_KEY})
        self.assertIsNone(SecretScanner().find("key " + FAKE_KEY))
        self.assertIsNotNone(from_env.find("key " + FAKE_KEY))
        self.assertNotIn(FAKE_KEY, from_env.find("key " + FAKE_KEY))
        self.assertEqual(from_env.mask("k=" + FAKE_KEY), "k=" + REDACTED)

    def test_recording_with_failed_call_is_rejected(self):
        good = self.scratch / "good"
        write_recording(good, [tiny_call(1), tiny_call(2)])
        self.assertEqual(len(store.load_recording(good).calls), 2)

        bad = self.scratch / "bad"
        write_recording(bad, [tiny_call(1), tiny_call(2, ok=False), tiny_call(3)])
        with self.assertRaises(store.RecordingRejected) as caught:
            store.load_recording(bad)
        self.assertIn("#2", str(caught.exception))

    def test_edited_or_unfinished_recording_is_rejected(self):
        edited = self.scratch / "edited"
        write_recording(edited, [tiny_call(1)])
        with open(edited / store.CALLS_FILE, "a", encoding="utf-8") as handle:
            handle.write(store.dumps_line(tiny_call(2)) + "\n")
        with self.assertRaises(store.RecordingRejected):
            store.load_recording(edited)

        rejected = self.scratch / "rejected"
        write_recording(rejected, [tiny_call(1)], status="rejected")
        with self.assertRaises(store.RecordingRejected):
            store.load_recording(rejected)

        with self.assertRaises(store.RecordingRejected):
            store.load_recording(self.scratch / "missing")

    def test_ok_call_needs_exactly_one_of_response_or_raised(self):
        raised = tiny_call(2)
        del raised["response"]
        raised["raised"] = {"type": "builtins.TypeError", "message": "Missing required arguments"}
        accepted = self.scratch / "raised"
        write_recording(accepted, [tiny_call(1), raised])
        self.assertIn("raised", store.load_recording(accepted).calls[1])

        both = tiny_call(2)
        both["raised"] = {"type": "builtins.TypeError", "message": "x"}
        neither = tiny_call(2)
        del neither["response"]
        for label, bad in (("both", both), ("neither", neither)):
            folder = self.scratch / label
            write_recording(folder, [tiny_call(1), bad])
            with self.assertRaises(store.RecordingRejected) as caught:
                store.load_recording(folder)
            self.assertIn("exactly one of 'response' or 'raised'", str(caught.exception))

    def test_large_calls_file_is_gzipped(self):
        self.assertEqual(store.GZIP_THRESHOLD_BYTES, 10 * 1024 * 1024)
        folder = self.scratch / "big"
        write_recording(folder, [tiny_call(n) for n in range(1, 6)])
        before = store.read_calls(folder, store.CALLS_FILE)
        name = store.finalize_calls_file(folder, threshold=100)
        self.assertEqual(name, store.CALLS_GZ)
        self.assertFalse((folder / store.CALLS_FILE).exists())
        self.assertEqual(store.read_calls(folder, name), before)

        small = self.scratch / "small"
        write_recording(small, [tiny_call(1)])
        self.assertEqual(store.finalize_calls_file(small), store.CALLS_FILE)

    def test_normalizer_removes_paths_addresses_and_raw_ids(self):
        normalizer = store.Normalizer([("/tmp/sandbox-1", "<SANDBOX>"), ("/tmp", "<TMP>")])
        self.assertEqual(normalizer.text("at /tmp/sandbox-1/x and /tmp/y <object at 0x7f12ab34cd56>"),
                         "at <SANDBOX>/x and <TMP>/y <object at 0x?>")
        self.assertEqual(normalizer.text("mac id 4478510272, linux id 14023456789012, hash -8765432109876543210, "
                                         "year 2026, n 123456789"),
                         "mac id <BIGINT>, linux id <BIGINT>, hash -<BIGINT>, year 2026, n 123456789")

    def test_lore_snapshot_is_not_under_simulation_data(self):
        # The repository's .gitignore drops every folder named simulation_data.
        self.assertTrue(store.LORE_SNAPSHOT.startswith("seed/lore/"))
        self.assertNotIn("simulation_data", store.LORE_SNAPSHOT)

    def test_realitas_side_files_point_into_the_sandbox(self):
        try:
            import numpy  # noqa: F401  (worldbuilding_helpers needs it)
        except ImportError:
            self.skipTest("numpy is not installed")
        from replay import pins
        import worldbuilding_helpers

        pins.pin_realitas_paths(self.scratch)
        self.assertTrue(str(worldbuilding_helpers._generated_cities_registry_path()).startswith(str(self.scratch)))
        self.assertTrue(str(worldbuilding_helpers._common_place_types_registry_path()).startswith(str(self.scratch)))


@unittest.skipIf(not HAVE_OPENAI and ALLOW_SKIP, "openai is missing and REPLAY_ALLOW_SKIP=1")
class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAVE_OPENAI:
            raise AssertionError(f"the openai package is missing in {PYTHON}: run the tests with the project "
                                 "virtualenv (.venv/bin/python), or set REPLAY_ALLOW_SKIP=1 to skip them")
        cls.scratch = make_scratch()
        cls.recorded = record(cls.scratch, "walk")
        cls.rec_dir = cls.scratch / "recordings" / "walk"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.scratch, ignore_errors=True)

    def setUp(self):
        self.assertEqual(self.recorded.returncode, EXIT_OK, self.recorded.stderr)

    def calls(self):
        manifest = json.loads((self.rec_dir / store.MANIFEST).read_text(encoding="utf-8"))
        return manifest, store.read_calls(self.rec_dir, manifest["calls_file"])

    def out(self, label):
        return self.scratch / "replays" / label

    # -- RECORD -----------------------------------------------------------------------

    def test_record_saves_every_field_in_full(self):
        manifest, calls = self.calls()
        self.assertEqual(manifest["status"], "ok")
        self.assertEqual(manifest["calls"], 3)
        self.assertEqual(manifest["calls_file"], store.CALLS_FILE)
        self.assertEqual(manifest["pins"]["seed"], 1234)
        self.assertEqual(manifest["pins"]["pythonhashseed"], "0")
        self.assertIn("start", manifest["pins"]["clock"])
        self.assertEqual(manifest["inputs_consumed"], 3)
        self.assertEqual(manifest["outcome"], "returned")
        self.assertEqual((self.rec_dir / store.INPUTS).read_text(encoding="utf-8"), INPUTS.read_text(encoding="utf-8"))

        self.assertEqual([call["seq"] for call in calls], [1, 2, 3])
        for call, temperature in zip(calls, (0.7, 0.5, 0.2)):
            self.assertTrue(call["ok"])
            self.assertEqual(call["caller"], {"file": "tests/fixtures/replay/fake_sim.py", "line": CREATE_LINE,
                                              "function": "robust_call"})
            self.assertEqual(call["request"]["model"], "fake/model-1")
            self.assertEqual(call["request"]["messages"][0], {"role": "system", "content": "You narrate a small test world."})
            self.assertEqual(call["request"]["params"], {"max_tokens": 64, "temperature": temperature})
            self.assertEqual(call["transport"], {"timeout": 30})
            self.assertEqual(call["answer_text"], call["response"]["choices"][0]["message"]["content"])
            self.assertIn(f"answer {call['seq']} to:", call["answer_text"])
            self.assertEqual(call["usage"], call["response"]["usage"])
            self.assertIn("total_tokens", call["usage"])
            self.assertEqual(set(call["pins"]), {"clock_reads", "slept_ns", "uuids", "derived_seeds",
                                                 "urandom_bytes", "random_state"})

        first_prompt = calls[0]["request"]["messages"][1]["content"]
        self.assertTrue(first_prompt.startswith("Describe the market for Mira. Chance: {"))
        self.assertIn('"where": "<SANDBOX>"', first_prompt)
        self.assertIn('"temp": "<SANDBOX>/tmp/tmp', first_prompt)
        self.assertIn("0x?", first_prompt)
        self.assertRegex(first_prompt, r'"hash": -?<BIGINT>')
        # id() is a real memory address; the normalizer hides it.
        self.assertIn('"ident": <BIGINT>', first_prompt)
        # Full answers, never truncated: call 3 quotes answers 1 and 2 verbatim. Saved requests are
        # normalized (addresses, 10+ digit integers), so normalize the expected text the same way.
        normalizer = store.Normalizer([])
        self.assertEqual(calls[2]["request"]["messages"][1]["content"],
                         normalizer.text(f"Summarise: {calls[0]['answer_text']} / {calls[1]['answer_text']}"))
        self.assertIn("Hello Mira.", (self.rec_dir / store.TRANSCRIPT).read_text(encoding="utf-8"))

    def test_no_secret_in_recording(self):
        for needle in (FAKE_KEY, "f4k3f4k3", "Bearer "):
            self.assertEqual(files_containing(self.rec_dir, needle), [], needle)

    def test_secret_in_a_request_is_refused(self):
        entry = variant(self.scratch, LEAK_KEY_IN_PROMPT=True)
        result = record(self.scratch, "leak", entry)
        self.assertEqual(result.returncode, EXIT_SECRET, result.stderr)
        self.assertIn("refusing to save", result.stderr)
        self.assertNotIn(FAKE_KEY, result.stderr)
        self.assertFalse((self.scratch / "recordings" / "leak").exists())
        self.assertEqual(files_containing(self.scratch / "recordings", FAKE_KEY), [])

    def test_failed_call_rejects_the_recording(self):
        entry = variant(self.scratch, SERVER_ERROR_ON_CALL=2)
        result = record(self.scratch, "flaky", entry)
        self.assertEqual(result.returncode, EXIT_REJECTED, result.stderr)
        self.assertIn("#2", result.stderr)
        self.assertFalse((self.scratch / "recordings" / "flaky").exists())
        rejected = self.scratch / "recordings" / "flaky.rejected"
        self.assertTrue(rejected.is_dir())
        failed = store.read_calls(rejected, store.CALLS_FILE)[1]
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["error"]["type"].startswith("openai."), failed["error"]["type"])
        self.assertEqual(failed["error"]["status_code"], 500)
        with self.assertRaises(store.RecordingRejected):
            store.load_recording(rejected)
        again = replay(self.scratch, str(rejected), self.out("flaky"))
        self.assertEqual(again.returncode, EXIT_REJECTED, again.stderr)

    def test_connection_error_rejects_the_recording(self):
        entry = variant(self.scratch, CONNECTION_ERROR_ON_CALL=2)
        result = record(self.scratch, "no-connection", entry)
        self.assertEqual(result.returncode, EXIT_REJECTED, result.stderr)
        self.assertIn("#2", result.stderr)
        self.assertFalse((self.scratch / "recordings" / "no-connection").exists())
        failed = store.read_calls(self.scratch / "recordings" / "no-connection.rejected", store.CALLS_FILE)[1]
        self.assertFalse(failed["ok"])
        self.assertIn("APIConnectionError", failed["error"]["type"])

    def test_call_rejected_by_the_callers_own_code_is_recorded_and_replayed(self):
        # The old build calls create() without model=; openai raises TypeError before any HTTP
        # request and the caller falls back. That is today's behaviour, so it is recorded as is.
        entry = variant(self.scratch, CALL_WITHOUT_MODEL=True)
        result = record(self.scratch, "no-model", entry)
        self.assertEqual(result.returncode, EXIT_OK, result.stderr)
        folder = self.scratch / "recordings" / "no-model"
        calls = store.read_calls(folder, json.loads((folder / store.MANIFEST).read_text(encoding="utf-8"))["calls_file"])
        self.assertEqual(len(calls), 4)
        bug = calls[3]
        self.assertTrue(bug["ok"])
        self.assertEqual(bug["http_attempts"], 0)
        self.assertEqual(bug["raised"]["type"], "builtins.TypeError")
        self.assertIn("Missing required arguments", bug["raised"]["message"])
        self.assertIsNone(bug["request"]["model"])
        for field in ("response", "answer_text", "usage", "error"):
            self.assertNotIn(field, bug)
        expected_line = "energy fallback: " + bug["raised"]["message"]
        self.assertIn(expected_line, (folder / store.TRANSCRIPT).read_text(encoding="utf-8"))

        one, two = self.out("no-model-1"), self.out("no-model-2")
        first = replay(self.scratch, "no-model", one)
        second = replay(self.scratch, "no-model", two)
        self.assertEqual(first.returncode, EXIT_OK, first.stderr)
        self.assertEqual(second.returncode, EXIT_OK, second.stderr)
        for name in (store.TRANSCRIPT, store.FINAL_STATE):
            self.assertEqual((one / name).read_bytes(), (two / name).read_bytes(), name)
        self.assertIn(expected_line, (one / store.TRANSCRIPT).read_text(encoding="utf-8"))
        report = json.loads((one / store.REPORT).read_text(encoding="utf-8"))
        self.assertEqual(report["calls_served"], 4)
        self.assertTrue(report["transcript_matches_recording"])

    def test_error_body_rejects_the_recording(self):
        entry = variant(self.scratch, ERROR_BODY_ON_CALL=1)
        result = record(self.scratch, "error-body", entry)
        self.assertEqual(result.returncode, EXIT_REJECTED, result.stderr)
        self.assertIn("#1", result.stderr)
        self.assertFalse((self.scratch / "recordings" / "error-body").exists())
        failed = store.read_calls(self.scratch / "recordings" / "error-body.rejected", store.CALLS_FILE)[0]
        self.assertFalse(failed["ok"])
        kind = failed["error"]["type"]
        self.assertTrue(kind in ("error_in_response", "no_choices", "unreadable_response", "invalid_response")
                        or kind.startswith("openai."), kind)

    def test_internal_openai_retry_rejects_the_recording(self):
        # First HTTP answer is a 500, openai retries by itself and the second answer succeeds:
        # the simulation never notices, but the recording must not pass.
        entry = variant(self.scratch, SERVER_ERROR_ON_CALL=1, MAX_RETRIES=2)
        result = record(self.scratch, "retried", entry)
        self.assertEqual(result.returncode, EXIT_REJECTED, result.stderr)
        self.assertIn("#1", result.stderr)
        self.assertFalse((self.scratch / "recordings" / "retried").exists())
        failed = store.read_calls(self.scratch / "recordings" / "retried.rejected", store.CALLS_FILE)[0]
        self.assertEqual(failed["error"]["type"], "internal_retry")
        self.assertIn("answer", failed["response"]["choices"][0]["message"]["content"])

    def test_network_outside_a_model_call_rejects_the_recording(self):
        entry = variant(self.scratch, TRY_NETWORK=True)
        result = record(self.scratch, "netrecord", entry)
        self.assertEqual(result.returncode, EXIT_NETWORK, result.stderr)
        self.assertIn("used the network outside a model call", result.stderr)
        self.assertIn("fake_sim_TRY_NETWORK.py:", result.stderr)
        self.assertFalse((self.scratch / "recordings" / "netrecord").exists())
        self.assertTrue((self.scratch / "recordings" / "netrecord.rejected").is_dir())

    def test_lore_snapshot_is_saved_and_restored(self):
        lore = self.scratch / "lore-source" / "worldbuilding" / "worldbuilding_database.json"
        lore.parent.mkdir(parents=True)
        lore.write_text('{"documents": []}\n', encoding="utf-8")
        result = record(self.scratch, "with-lore", lore=str(lore.parent.parent))
        self.assertEqual(result.returncode, EXIT_OK, result.stderr)
        folder = self.scratch / "recordings" / "with-lore"
        manifest = json.loads((folder / store.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["lore"]["file"], "seed/lore/worldbuilding_database.json")
        self.assertEqual((folder / manifest["lore"]["file"]).read_bytes(), lore.read_bytes())
        out = self.out("with-lore")
        replayed = replay(self.scratch, "with-lore", out)
        self.assertEqual(replayed.returncode, EXIT_OK, replayed.stderr)
        self.assertEqual((out / "sandbox" / store.LORE_RELPATH).read_bytes(), lore.read_bytes())

    # -- REPLAY -----------------------------------------------------------------------

    def test_pin_drift_is_warned_about(self):
        drifted = self.scratch / "recordings" / "drifted"
        shutil.copytree(self.rec_dir, drifted)
        manifest = json.loads((drifted / store.MANIFEST).read_text(encoding="utf-8"))
        calls = store.read_calls(drifted, manifest["calls_file"])
        calls[1]["pins"]["clock_reads"] += 1
        with open(drifted / store.CALLS_FILE, "w", encoding="utf-8") as handle:
            for call in calls:
                handle.write(store.dumps_line(call) + "\n")
        manifest["calls_sha256"] = store.sha256_file(drifted / store.CALLS_FILE)
        (drifted / store.MANIFEST).write_text(store.dumps_pretty(manifest), encoding="utf-8")

        out = self.out("drifted")
        result = replay(self.scratch, "drifted", out)
        self.assertEqual(result.returncode, EXIT_OK, result.stderr)
        self.assertIn("warning: pinned values drifted from the recording before call #2", result.stderr)
        self.assertIn("clock_reads", result.stderr)
        report = json.loads((out / store.REPORT).read_text(encoding="utf-8"))
        self.assertEqual(report["first_pin_drift"]["call"], 2)

    def test_two_replays_are_byte_identical(self):
        one, two = self.out("one"), self.out("two")
        first = replay(self.scratch, "walk", one)
        second = replay(self.scratch, "walk", two)
        self.assertEqual(first.returncode, EXIT_OK, first.stderr)
        self.assertEqual(second.returncode, EXIT_OK, second.stderr)
        for name in (store.TRANSCRIPT, store.FINAL_STATE):
            self.assertEqual((one / name).read_bytes(), (two / name).read_bytes(), name)
        compared = run_cli("compare", str(one), str(two))
        self.assertEqual(compared.returncode, 0, compared.stdout)

        report = json.loads((one / store.REPORT).read_text(encoding="utf-8"))
        self.assertEqual(report["calls_served"], 3)
        self.assertIsNone(report["first_pin_drift"])
        transcript = (one / store.TRANSCRIPT).read_text(encoding="utf-8")
        # The transcript is normalized (addresses, 10+ digit integers); normalize the answers the same way.
        normalizer = store.Normalizer([])
        for call in self.calls()[1]:
            self.assertIn(normalizer.text(call["answer_text"]), transcript)
        final_state = json.loads((one / store.FINAL_STATE).read_text(encoding="utf-8"))
        self.assertEqual(final_state["files"]["state.db"]["kind"], "sqlite")
        self.assertIn("final.json", final_state["files"])

    def test_replay_answers_from_the_recording_not_the_transport(self):
        entry = variant(self.scratch, TRANSPORT_EXPLODES=True)
        out = self.out("exploding-transport")
        result = replay(self.scratch, "walk", out, entry=entry)
        self.assertEqual(result.returncode, EXIT_OK, result.stderr)
        report = json.loads((out / store.REPORT).read_text(encoding="utf-8"))
        self.assertTrue(report["transcript_matches_recording"])
        self.assertTrue(report["final_state_matches_recording"])

    def test_replay_makes_zero_network_calls(self):
        out = self.out("socket-trap")
        result = replay(self.scratch, "walk", out, extra_env={"REPLAY_CHILD_PYTHONPATH": str(TRAP_DIR)})
        self.assertEqual(result.returncode, EXIT_OK, result.stderr)
        self.assertFalse((out / "sandbox" / "SOCKET_ATTEMPTS.log").exists())

        # Control: the trap really does see a connection attempt when one is made.
        probe = self.scratch / "probe"
        probe.mkdir()
        env = dict(os.environ, PYTHONPATH=str(TRAP_DIR))
        code = "import socket\ntry:\n    socket.getaddrinfo('localhost', 80)\nexcept OSError:\n    pass\n"
        subprocess.run([PYTHON, "-c", code], cwd=str(probe), env=env, check=True, timeout=60)
        self.assertTrue((probe / "SOCKET_ATTEMPTS.log").exists())

    def test_network_attempt_stops_replay(self):
        entry = variant(self.scratch, TRY_NETWORK=True)
        result = replay(self.scratch, "walk", self.out("network"), entry=entry)
        self.assertEqual(result.returncode, EXIT_NETWORK, result.stderr)
        self.assertIn("tried to use the network", result.stderr)
        self.assertIn("fake_sim_TRY_NETWORK.py:", result.stderr)

    def test_changed_request_hard_stops_despite_retries(self):
        entry = variant(self.scratch, PROMPT_PREFIX="Sketch")
        out = self.out("changed")
        result = replay(self.scratch, "walk", out, entry=entry)
        self.assertEqual(result.returncode, EXIT_MISMATCH, result.stderr)
        self.assertIn("REPLAY STOPPED at call #1", result.stderr)
        self.assertIn("first differing field: messages[1].content", result.stderr)
        self.assertIn(f"fake_sim_PROMPT_PREFIX.py:{CREATE_LINE} in robust_call", result.stderr)
        self.assertIn(f"tests/fixtures/replay/fake_sim.py:{CREATE_LINE} in robust_call", result.stderr)
        self.assertIn("call #1", (out / store.ERROR_FILE).read_text(encoding="utf-8"))
        # The simulation's retry loop never got the chance to swallow the stop.
        self.assertNotIn("attempt 1 failed", (out / store.TRANSCRIPT).read_text(encoding="utf-8"))

    def test_extra_call_hard_stops(self):
        entry = variant(self.scratch, EXTRA_CALL=True)
        result = replay(self.scratch, "walk", self.out("extra"), entry=entry)
        self.assertEqual(result.returncode, EXIT_EXTRA_CALL, result.stderr)
        self.assertIn("REPLAY STOPPED at call #4", result.stderr)
        self.assertIn("first differing field: call count", result.stderr)

    def test_missing_call_is_reported(self):
        entry = variant(self.scratch, SKIP_LAST_CALL=True)
        result = replay(self.scratch, "walk", self.out("missing"), entry=entry)
        self.assertEqual(result.returncode, EXIT_MISSING_CALL, result.stderr)
        self.assertIn("call #3 was never made", result.stderr)


if __name__ == "__main__":
    unittest.main()

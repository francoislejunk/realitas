"""Tests for the live timing tool (python3 -m replay live, replay/live.py).

No network, no key and no real model: the unit tests drive the live log with a
pinned clock, and the end-to-end tests run a small stand-in program that uses
the real openai client over a fake HTTP transport. The provider price list is
served by a fake transport as well.

    python3 -m pytest -p no:cacheprovider -q tests/test_live_timing*.py
"""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from replay import EXIT_INTERRUPTED, EXIT_OK, EXIT_TIMEOUT, cli, live  # noqa: E402
from replay.redact import SecretScanner  # noqa: E402

try:
    import openai  # noqa: F401
    HAVE_OPENAI = True
except ImportError:
    HAVE_OPENAI = False
# Like tests/test_replay.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
PYTHON = sys.executable
SCRATCH_ROOT = REPO / "replay" / "runs" / "_tests"
RECORDINGS = REPO / "replay" / "recordings"
FAKE_KEY = "rfl-" + "f4k3" * 12
try:
    KEY_ENV = cli.key_env_name()
except ImportError:
    KEY_ENV = "REALITAS_AI_API_KEY"

BASE = "https://openrouter.invalid/api/v1"
MODEL = "fake/model-1"
TABLE_RATES = {"currency": "USD", "input_per_m": 1.0, "output_per_m": 2.0}
WALK = "1\nI walk to the market.\npeople\nI haggle with the vendor.\nquit\n"

# Stand-in program (not the Realitas simulation). PLAN says what the fake model does
# for each HTTP request, numbered from 1; the tests replace the PLAN and MAX_RETRIES lines.
LIVE_SIM = '''"""Stand-in program for the live timing tests."""
import json
import os
import time

try:
    import httpx2
except ImportError:  # plain openai releases use httpx
    import httpx as httpx2
import openai
from openrouter_config import AI_API_KEY_ENV

PLAN = {}
MAX_RETRIES = 0
_served = {"count": 0}


def _fake_model(request):
    _served["count"] += 1
    step = PLAN.get(_served["count"], {})
    if step.get("sleep"):
        time.sleep(step["sleep"])
    if step.get("timeout"):
        raise httpx2.ReadTimeout("fake read timeout", request=request)
    if step.get("status"):
        return httpx2.Response(step["status"], json={"error": {"message": "fake failure"}},
                               headers={"retry-after-ms": "1"})
    body = json.loads(request.content)
    usage = {"prompt_tokens": step.get("prompt", 100), "completion_tokens": step.get("completion", 10)}
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    if "cached" in step:
        usage["prompt_tokens_details"] = {"cached_tokens": step["cached"]}
    if "cost" in step:
        usage["cost"] = step["cost"]
    return httpx2.Response(200, json={
        "id": "gen-%d" % _served["count"], "object": "chat.completion", "created": 1700000000,
        "model": step.get("served", body["model"]),
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "answer %d" % _served["count"]}}],
        "usage": usage,
    })


def ask(client, text):
    for attempt in range(2):
        try:
            answer = client.chat.completions.create(model="fake/model-1", max_tokens=16, timeout=5,
                                                    messages=[{"role": "user", "content": text}])
            return answer.choices[0].message.content
        except Exception as exc:
            print("attempt failed:", type(exc).__name__)
    return None


def main():
    client = openai.OpenAI(api_key=os.environ[AI_API_KEY_ENV], base_url="https://openrouter.invalid/api/v1",
                           http_client=httpx2.Client(transport=httpx2.MockTransport(_fake_model)),
                           max_retries=MAX_RETRIES)
    vessel = input("Vessel: ")
    print(ask(client, "create " + vessel))
    while True:
        action = input("(What do you want to do?): ")
        if action == "quit":
            print("Session ended.")
            break
        if action == "people":
            print("No one else is currently nearby.")
            continue
        print(ask(client, "act: " + action))
        print(ask(client, "narrate: " + action))


if __name__ == "__main__":
    main()
'''


def make_scratch() -> Path:
    SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="live-", dir=str(SCRATCH_ROOT)))


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def write_prices(path: Path, entries) -> Path:
    path.write_text(json.dumps({"prices": entries}), encoding="utf-8")
    return path


class FakeClock:
    """Pinned clock: returns whatever the test set last."""

    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def call_entry(seq, *, ok=True, usage=None, model=MODEL, served=None):
    """A model-call entry shaped like the one replay/calls.py hands to the live log."""
    entry = {"seq": seq, "ok": ok, "caller": {"file": "sim.py", "line": 7, "function": "ask"},
             "request": {"model": model, "messages": [], "params": {}}}
    if ok:
        entry["response"] = {"model": served or model, "usage": usage}
        entry["usage"] = usage
    else:
        entry["error"] = {"type": "openai.APITimeoutError", "status_code": None, "message": "Request timed out."}
    return entry


def log_call(log, clock, seq, start, end, *, api=None, attempts=1, base=BASE, **kwargs):
    """Like replay/calls.py: call_start before sending, the call itself when it ends."""
    log.call_start(seq=seq, started=start, model=MODEL, base_url=base,
                   caller={"file": "sim.py", "line": 7, "function": "ask"})
    clock.now = end
    log.call(call_entry(seq, **kwargs), started=start, finished=end, api_seconds=api,
             http_attempts=attempts, retries=max(0, attempts - 1), base_url=base, seq=seq)


def write_meta(detail: Path, inputs, *, price_list=None, exit_info=None, target=10.0):
    meta = {"format": live.FORMAT, "started_at": "2026-12-02T12:00:00+00:00", "walk": "walk.txt",
            "entry": "sim.py", "inputs": inputs, "setup_inputs": 1, "target_seconds": target,
            "max_seconds": 30.0, "ai": {"base_url": BASE, "model": MODEL, "key_env": KEY_ENV},
            "price_list": price_list or {"status": "skipped"}}
    if exit_info is not False:
        meta["exit"] = exit_info or {"code": 0, "timed_out": False, "finished_at": "2026-12-02T12:01:00+00:00"}
    live.write_meta(detail, meta)


class PinnedClockTests(unittest.TestCase):
    def setUp(self):
        self.scratch = make_scratch()
        self.run_dir = self.scratch / "run"
        self.detail = self.run_dir / live.DETAIL
        self.detail.mkdir(parents=True)
        self.prices = write_prices(self.scratch / "prices.json",
                                   [dict(TABLE_RATES, base_url=BASE, model=MODEL, cached_input_per_m=0.5,
                                         source="test table")])

    def tearDown(self):
        shutil.rmtree(self.scratch, ignore_errors=True)

    def test_time_calls_tokens_and_cost_are_attributed_to_each_turn(self):
        clock = FakeClock(100.0)
        log = live.LiveLog(self.detail / live.EVENTS, clock)
        log.start()
        clock.now = 102.0
        log.ask(1)
        log.give(1, "1")
        log_call(log, clock, 1, 102.5, 104.0, api=1.25, usage={"prompt_tokens": 1000, "completion_tokens": 100})
        clock.now = 105.0
        log.ask(2)
        log.give(2, "I walk to the market.")
        log_call(log, clock, 2, 105.0, 111.0, api=5.5, usage={
            "prompt_tokens": 2000, "completion_tokens": 200, "prompt_tokens_details": {"cached_tokens": 1000}})
        log_call(log, clock, 3, 111.0, 112.5, api=1.5, attempts=2, ok=False)
        clock.now = 117.5
        log.ask(3)
        log.give(3, "people")
        clock.now = 117.6
        log.ask(4)
        log.give(4, "quit")
        clock.now = 118.0
        log.end(outcome="returned", inputs_consumed=4, inputs_total=4)
        write_meta(self.detail, ["1", "I walk to the market.", "people", "quit"])

        result = live.build_result(self.run_dir, prices_path=self.prices)
        self.assertEqual(result["status"], "complete", result["status_reasons"])
        steps = result["steps"]
        self.assertEqual([s["label"] for s in steps], ["startup", "setup", "turn 1", "turn 2", "shutdown"])
        self.assertEqual([s["seconds"] for s in steps], [2.0, 3.0, 12.5, 0.1, 0.4])
        self.assertEqual([s["calls"] for s in steps], [0, 1, 2, 0, 0])

        setup, turn1, turn2 = steps[1], steps[2], steps[3]
        self.assertEqual(setup["prompt_tokens"], 1000)
        self.assertEqual(setup["completion_tokens"], 100)
        self.assertAlmostEqual(setup["cost_usd"], (1000 * 1.0 + 100 * 2.0) / 1e6)
        self.assertEqual(setup["api_seconds"], 1.25)
        self.assertEqual(setup["tool_seconds"], 0.25)

        self.assertTrue(turn1["over_target"])
        self.assertFalse(turn2["over_target"])
        self.assertEqual((turn1["failed_calls"], turn1["retried_calls"], turn1["http_attempts"]), (1, 1, 3))
        self.assertEqual((turn1["prompt_tokens"], turn1["cached_tokens"], turn1["completion_tokens"]), (2000, 1000, 200))
        # The failed call makes the turn's cost unknown; the known part is kept separately.
        self.assertIsNone(turn1["cost_usd"])
        self.assertEqual(turn1["unknown_cost_calls"], 1)
        self.assertAlmostEqual(turn1["cost_usd_known"], (1000 * 1.0 + 1000 * 0.5 + 200 * 2.0) / 1e6)

        totals, turns = result["totals"], result["turns"]
        self.assertEqual(totals["seconds"], 18.0)
        self.assertEqual(totals["calls"], 3)
        self.assertIsNone(totals["cost_usd"])
        self.assertAlmostEqual(totals["cost_usd_known"], 0.0012 + 0.0019)
        self.assertEqual((turns["count"], turns["expected"], turns["slowest_turn"]), (2, 2, 1))
        self.assertEqual(turns["over_target"], [1])
        self.assertEqual(turns["seconds_total"], 12.6)
        self.assertEqual(result["slowest_calls"][0]["seq"], 2)
        self.assertEqual(result["slowest_calls"][0]["seconds"], 6.0)
        self.assertEqual(result["ai"]["base_urls_used"], {BASE: 3})
        self.assertEqual(result["pricing"]["calls_by_source"], {live.SOURCE_TABLE: 2, live.UNKNOWN: 1})

        text = live.format_summary(result)
        self.assertIn("turn 1", text)
        self.assertIn("TOTAL", text)
        self.assertIn(f"Provider: {BASE} (3)", text)
        self.assertIn("price table (prices.json: test table)", text)
        self.assertIn("0.001900+?", text)
        self.assertIn("1 over the 10 s target (turn 1)", text)
        self.assertNotIn("game", text.lower())

    def test_stopped_run_keeps_what_was_measured(self):
        clock = FakeClock(0.0)
        log = live.LiveLog(self.detail / live.EVENTS, clock)
        log.start()
        clock.now = 1.0
        log.ask(1)
        log.give(1, "1")
        clock.now = 2.0
        log.ask(2)
        log.give(2, "I walk to the market.")
        log_call(log, clock, 1, 2.0, 9.0, api=6.9, usage={"prompt_tokens": 10, "completion_tokens": 5})
        # Call 2 was sent and was still waiting for the model when the run was killed.
        log.call_start(seq=2, started=9.5, model=MODEL, base_url=BASE, caller=None)
        with open(self.detail / live.EVENTS, "a", encoding="utf-8") as handle:
            handle.write('{"event": "ca')  # the line being written when the run was killed
        write_meta(self.detail, ["1", "I walk to the market.", "quit"],
                   exit_info={"code": EXIT_TIMEOUT, "timed_out": True, "finished_at": "x"})

        result = live.build_result(self.run_dir, prices_path=self.prices)
        self.assertEqual(result["status"], "incomplete")
        self.assertTrue(any("--max-seconds" in reason for reason in result["status_reasons"]))
        self.assertIn("the run did not reach its end", result["status_reasons"])
        self.assertEqual(result["events_damaged"], 1)
        last = result["steps"][-1]
        self.assertEqual(last["label"], "turn 1")
        self.assertFalse(last["finished"])
        self.assertEqual(last["seconds"], 7.5)  # at least this long: up to the last thing measured
        # The waiting call does not vanish: it is a sent call with unknown cost.
        self.assertEqual((last["calls"], last["unfinished_calls"], last["failed_calls"]), (2, 1, 0))
        self.assertIsNone(last["cost_usd"])
        self.assertEqual(last["unknown_cost_calls"], 1)
        self.assertAlmostEqual(last["cost_usd_known"], (10 * 1.0 + 5 * 2.0) / 1e6)
        self.assertEqual(result["totals"]["unfinished_calls"], 1)
        self.assertIsNone(result["totals"]["cost_usd"])
        self.assertEqual(result["pricing"]["calls_by_source"], {live.SOURCE_TABLE: 1, live.UNKNOWN: 1})
        text = live.format_summary(result)
        self.assertIn("~", text)
        self.assertIn("0.000020+?", text)
        self.assertIn("STILL WAITING", text)
        self.assertIn("Calls still waiting for the model when the run stopped: 1", text)

        # Rebuilding offline gives the same result, from the same saved files.
        live.write_result(self.run_dir, result)
        self.assertEqual(json.loads((self.run_dir / live.RESULT).read_text(encoding="utf-8")),
                         json.loads(json.dumps(live.build_result(self.run_dir, prices_path=self.prices))))
        self.assertTrue((self.run_dir / live.SUMMARY).is_file())

    def quick_run(self, calls=(), outcome="returned"):
        """A three-input walk ('1', one turn, 'quit'); ``calls`` are log_call options for turn 1."""
        clock = FakeClock(0.0)
        log = live.LiveLog(self.detail / live.EVENTS, clock)
        log.start()
        clock.now = 1.0
        log.ask(1)
        log.give(1, "1")
        clock.now = 2.0
        log.ask(2)
        log.give(2, "I walk to the market.")
        moment = 2.0
        for seq, options in enumerate(calls, 1):
            log_call(log, clock, seq, moment, moment + 1.0, **options)
            moment += 1.0
        clock.now = moment + 0.5
        log.ask(3)
        log.give(3, "quit")
        clock.now = moment + 1.0
        log.end(outcome=outcome, inputs_consumed=3, inputs_total=3)
        write_meta(self.detail, ["1", "I walk to the market.", "quit"])
        return live.build_result(self.run_dir, prices_path=self.prices)

    def test_answer_after_more_than_one_attempt_is_known_plus_unknown(self):
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        result = self.quick_run([dict(usage=usage, attempts=2)])
        turn = result["steps"][2]
        self.assertEqual((turn["calls"], turn["failed_calls"], turn["retried_calls"]), (1, 0, 1))
        # The answer's tokens are priced; the earlier attempt may have been billed too.
        self.assertIsNone(turn["cost_usd"])
        self.assertAlmostEqual(turn["cost_usd_known"], (1000 * 1.0 + 100 * 2.0) / 1e6)
        self.assertEqual(turn["unknown_cost_calls"], 1)
        self.assertEqual(result["pricing"]["retried_calls_not_fully_priced"], 1)
        self.assertIn("earlier attempts are not priced", result["pricing"]["headline"])
        self.assertIn("0.001200+?", live.format_summary(result))
        # One attempt only: fully known.
        single = self.quick_run([dict(usage=usage)])["steps"][2]
        self.assertAlmostEqual(single["cost_usd"], (1000 * 1.0 + 100 * 2.0) / 1e6)

    def test_failed_never_exceeds_calls(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 10}
        # Call 1 is refused by the calling code before anything is sent; call 2 is sent and fails.
        result = self.quick_run([dict(ok=False, attempts=0), dict(ok=False), dict(usage=usage)])
        turn = result["steps"][2]
        self.assertEqual((turn["calls"], turn["failed_calls"], turn["not_sent"]), (2, 1, 1))
        only_unsent = self.quick_run([dict(ok=False, attempts=0)])
        for step in only_unsent["steps"] + [only_unsent["totals"]]:
            self.assertLessEqual(step["failed_calls"], step["calls"])
        self.assertEqual(only_unsent["totals"]["not_sent"], 1)
        self.assertIn("refused by the calling code before anything was sent: 1", live.format_summary(only_unsent))

    def test_complete_only_when_the_simulation_ended_normally(self):
        for outcome in ("returned", "SystemExit(None)", "SystemExit(0)"):
            result = self.quick_run(outcome=outcome)
            self.assertEqual(result["status"], "complete", (outcome, result["status_reasons"]))
        for outcome in ("SystemExit(1)", "SystemExit('bye')", "RuntimeError: boom"):
            result = self.quick_run(outcome=outcome)
            self.assertEqual(result["status"], "incomplete", outcome)
            self.assertIn(f"the simulation ended with: {outcome}", result["status_reasons"])

    def test_run_folder_is_never_reused(self):
        import datetime
        moment = datetime.datetime(2026, 12, 2, 12, 0, 0, tzinfo=datetime.timezone.utc)
        first = live.new_run_dir(self.scratch / "timings", moment, "deepseek/v4.1 flash")
        (first / "timings.json").write_text("{}", encoding="utf-8")
        second = live.new_run_dir(self.scratch / "timings", moment, "deepseek/v4.1 flash")
        self.assertEqual(first.name, "20261202T120000Z_deepseek-v4.1-flash")
        self.assertEqual(second.name, "20261202T120000Z_deepseek-v4.1-flash-2")
        self.assertEqual((first / "timings.json").read_text(encoding="utf-8"), "{}")


class CostSourceTests(unittest.TestCase):
    USAGE = {"prompt_tokens": 1000, "completion_tokens": 100}

    def call(self, **overrides):
        call = {"sent": True, "ok": True, "base_url": BASE, "model": MODEL, "usage": dict(self.USAGE)}
        call.update(overrides)
        return call

    def table(self, **rates):
        return {"entries": [dict(rates or TABLE_RATES, base_url=BASE + "/", model=MODEL, source="t")]}

    def price_list(self, status="ok"):
        return {"status": status, "base_url": BASE, "model": MODEL,
                "rates": {"input_per_m": 3.0, "cached_input_per_m": None, "output_per_m": 6.0}}

    def test_a_provider_reported_cost_comes_first(self):
        pricing = live.Pricing(self.price_list(), self.table())
        usage = dict(self.USAGE, cost=0.25)
        self.assertEqual(live.call_cost(self.call(usage=usage), pricing), (0.25, live.SOURCE_PROVIDER))

    def test_b_provider_price_list_before_the_table(self):
        pricing = live.Pricing(self.price_list(), self.table())
        cost, source = live.call_cost(self.call(), pricing)
        self.assertEqual(source, live.SOURCE_PRICE_LIST)
        self.assertAlmostEqual(cost, (1000 * 3.0 + 100 * 6.0) / 1e6)

    def test_c_price_table_when_the_price_list_is_missing(self):
        for price_list in (None, self.price_list("failed"), self.price_list("no_pricing"), {"status": "skipped"}):
            cost, source = live.call_cost(self.call(), live.Pricing(price_list, self.table()))
            self.assertEqual(source, live.SOURCE_TABLE)
            self.assertAlmostEqual(cost, (1000 * 1.0 + 100 * 2.0) / 1e6)
        # The price list only prices the model it was read for.
        cost, source = live.call_cost(self.call(model="other/model"), live.Pricing(self.price_list(), self.table()))
        self.assertEqual((cost, source), (None, live.UNKNOWN))

    def test_d_unknown_is_never_zero(self):
        empty = live.Pricing(None, {"entries": []})
        self.assertEqual(live.call_cost(self.call(), empty), (None, live.UNKNOWN))
        pricing = live.Pricing(self.price_list(), self.table())
        self.assertEqual(live.call_cost(self.call(ok=False, usage=None), pricing), (None, live.UNKNOWN))
        self.assertEqual(live.call_cost(self.call(usage={}), pricing), (None, live.UNKNOWN))
        not_usd = live.Pricing(None, self.table(currency="EUR", input_per_m=1, output_per_m=1))
        self.assertEqual(live.call_cost(self.call(), not_usd), (None, live.UNKNOWN))
        # A call refused before any request was sent really is free.
        self.assertEqual(live.call_cost(self.call(sent=False, ok=True, usage=None), pricing), (0.0, live.SOURCE_NOT_SENT))

    def test_cached_tokens_use_the_cached_price_or_else_the_input_price(self):
        usage = {"prompt_tokens": 1000, "completion_tokens": 0, "prompt_tokens_details": {"cached_tokens": 400}}
        with_cached = live.Pricing(None, self.table(input_per_m=1.0, cached_input_per_m=0.1, output_per_m=2.0))
        self.assertAlmostEqual(live.call_cost(self.call(usage=usage), with_cached)[0], (600 * 1.0 + 400 * 0.1) / 1e6)
        without = live.Pricing(None, self.table(input_per_m=1.0, output_per_m=2.0))
        self.assertAlmostEqual(live.call_cost(self.call(usage=usage), without)[0], 1000 * 1.0 / 1e6)

    def test_market_walk_cost_formula(self):
        # The worked example in docs/live-timing.md: Carmack's count of the recorded market walk
        # (124 calls) at the rates seen on 2026-12-02. The rates are constants here, not read from
        # replay/prices.json, so confirming or changing a price there never breaks this test.
        rates = {"input_per_m": 0.12, "cached_input_per_m": 0.025, "output_per_m": 0.45}
        call = {"sent": True, "ok": True, "base_url": BASE, "model": MODEL,
                "usage": {"prompt_tokens": 260361, "completion_tokens": 65258,
                          "prompt_tokens_details": {"cached_tokens": 74368}}}
        cost, source = live.call_cost(call, live.Pricing(None, {"entries": [dict(rates, base_url=BASE, model=MODEL)]}))
        self.assertEqual(source, live.SOURCE_TABLE)
        self.assertAlmostEqual(cost, (185993 * 0.12 + 74368 * 0.025 + 65258 * 0.45) / 1e6)
        self.assertEqual(round(cost, 3), 0.054)

    def test_shipped_price_table_is_readable(self):
        table = live.load_price_table(live.PRICES_FILE)
        self.assertIsNone(table["error"])
        self.assertTrue(table["entries"])
        for entry in table["entries"]:
            self.assertTrue(entry.get("base_url") and entry.get("model"), entry)
            self.assertIsNotNone(live.parse_rates(entry), entry)
            self.assertTrue(entry.get("source"), entry)

    def test_prices_live_only_in_the_price_table(self):
        # No code file sets a rate to a number: the rates are read from prices.json or the provider.
        literal = re.compile(r"""\b(input_per_m|cached_input_per_m|output_per_m|input_cache_read|prompt|completion)\b"""
                             r"""["']?\s*[:=]\s*["']?\d""")
        for path in sorted((REPO / "replay").glob("*.py")):
            found = literal.search(path.read_text(encoding="utf-8"))
            self.assertIsNone(found, f"{path.name} holds a price ({found and found.group(0)}); "
                                     "prices belong in replay/prices.json")

    def test_both_price_formats_are_read(self):
        per_million = live.parse_rates({"currency": "USD", "input_per_m": "0.2", "cached_input_per_m": 0.05,
                                        "output_per_m": 0.8})
        self.assertEqual(per_million, {"input_per_m": 0.2, "cached_input_per_m": 0.05, "output_per_m": 0.8,
                                       "format": live.FORMAT_PER_MILLION})
        # OpenRouter style: US dollars per token, as strings.
        per_token = live.parse_rates({"prompt": "0.0000002", "completion": "0.0000008",
                                      "input_cache_read": "0.00000005", "request": "0", "image": "0"})
        self.assertEqual(per_token["format"], live.FORMAT_PER_TOKEN)
        self.assertAlmostEqual(per_token["input_per_m"], 0.2)
        self.assertAlmostEqual(per_token["cached_input_per_m"], 0.05)
        self.assertAlmostEqual(per_token["output_per_m"], 0.8)
        no_cache = live.parse_rates({"prompt": "0.0000002", "completion": "0.0000008"})
        self.assertIsNone(no_cache["cached_input_per_m"])
        # Both formats give the same dollars for the same call.
        for rates in (per_million, per_token):
            table = {"entries": [dict(rates, base_url=BASE, model=MODEL)]}
            self.assertAlmostEqual(live.call_cost(self.call(), live.Pricing(None, table))[0],
                                   (1000 * 0.2 + 100 * 0.8) / 1e6)
        for unusable in ({"prompt": "-1", "completion": "-1"}, {"prompt": "0.0000002"}, {}, None):
            self.assertIsNone(live.parse_rates(unusable), unusable)


class PriceListTests(unittest.TestCase):
    """The provider's price list, read through a fake HTTP transport."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.httpx = live._httpx()
        except ImportError:
            if ALLOW_SKIP:
                raise unittest.SkipTest("httpx is missing")
            raise AssertionError("httpx (installed with openai) is missing; run with the project virtualenv")

    def fetch(self, handler, model=MODEL):
        return live.fetch_price_list(BASE + "/", FAKE_KEY, model, transport=self.httpx.MockTransport(handler),
                                     mask=SecretScanner([FAKE_KEY]).mask)

    def test_price_list_is_read_for_the_configured_model(self):
        seen = []

        def handler(request):
            seen.append((str(request.url), request.headers.get("authorization")))
            return self.httpx.Response(200, json={"data": [
                {"id": "other/model", "pricing": {"currency": "USD", "input_per_m": 9, "output_per_m": 9}},
                {"id": MODEL, "pricing": {"currency": "USD", "input_per_m": "0.2", "cached_input_per_m": 0.05,
                                          "output_per_m": 0.8}},
            ]})

        result = self.fetch(handler)
        self.assertEqual(seen, [(BASE + "/models", "Bearer " + FAKE_KEY)])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["rates"], {"input_per_m": 0.2, "cached_input_per_m": 0.05, "output_per_m": 0.8,
                                           "format": live.FORMAT_PER_MILLION})
        self.assertTrue(result["fetched_at"])
        self.assertNotIn(FAKE_KEY, json.dumps(result))

    def test_openrouter_style_price_list_is_read(self):
        result = self.fetch(lambda request: self.httpx.Response(200, json={"data": [
            {"id": MODEL, "pricing": {"prompt": "0.000003", "completion": "0.000006", "input_cache_read": "0.0000015"}},
        ]}))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["rates"]["format"], live.FORMAT_PER_TOKEN)
        self.assertAlmostEqual(result["rates"]["input_per_m"], 3.0)
        self.assertAlmostEqual(result["rates"]["cached_input_per_m"], 1.5)
        self.assertAlmostEqual(result["rates"]["output_per_m"], 6.0)
        self.assertEqual(result["pricing"]["prompt"], "0.000003")  # saved as the provider sent it

    def test_models_response_without_pricing_falls_back(self):
        result = self.fetch(lambda request: self.httpx.Response(200, json={"data": [{"id": MODEL}]}))
        self.assertEqual(result["status"], "no_pricing")
        self.assertIsNone(result["rates"])
        call = {"sent": True, "ok": True, "base_url": BASE, "model": MODEL,
                "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
        table = {"entries": [dict(TABLE_RATES, base_url=BASE, model=MODEL)]}
        self.assertEqual(live.call_cost(call, live.Pricing(result, table))[1], live.SOURCE_TABLE)
        self.assertEqual(live.call_cost(call, live.Pricing(result, {"entries": []})), (None, live.UNKNOWN))

    def test_a_failed_price_list_never_raises(self):
        def refuse(request):
            raise self.httpx.ConnectError(f"cannot connect with {FAKE_KEY}", request=request)

        cases = {
            "HTTP 401": lambda request: self.httpx.Response(401, json={"error": "no"}),
            "ConnectError": refuse,
            "JSONDecodeError": lambda request: self.httpx.Response(200, text="<html>"),
        }
        for expected, handler in cases.items():
            result = self.fetch(handler)
            self.assertEqual(result["status"], "failed", expected)
            self.assertIn(expected, result["error"])
            self.assertNotIn(FAKE_KEY, result["error"])
        listed_elsewhere = self.fetch(lambda request: self.httpx.Response(200, json={"data": [{"id": "x"}]}))
        self.assertEqual(listed_elsewhere["status"], "model_not_listed")
        euros = self.fetch(lambda request: self.httpx.Response(200, json={"data": [
            {"id": MODEL, "pricing": {"currency": "EUR", "input_per_m": 1, "output_per_m": 1}}]}))
        self.assertEqual(euros["status"], "unusable_pricing")


class LiveRunTests(unittest.TestCase):
    """Whole live runs of the stand-in program: real openai client, fake transport."""

    @classmethod
    def setUpClass(cls):
        if not HAVE_OPENAI:
            if ALLOW_SKIP:
                raise unittest.SkipTest("openai is missing")
            raise AssertionError(f"the openai package is missing in {PYTHON}: run the tests with the project "
                                 "virtualenv (.venv/bin/python), or set REPLAY_ALLOW_SKIP=1 to skip them")
        cls.recordings_before = tree_digest(RECORDINGS)

    def setUp(self):
        self.scratch = make_scratch()
        self.walk = self.scratch / "walk.txt"
        self.walk.write_text(WALK, encoding="utf-8")
        self.prices = write_prices(self.scratch / "prices.json",
                                   [dict(TABLE_RATES, base_url=BASE, model=MODEL, source="test table")])
        self.timings = self.scratch / "timings"

    def tearDown(self):
        shutil.rmtree(self.scratch, ignore_errors=True)
        self.assertEqual(tree_digest(RECORDINGS), self.recordings_before, "replay/recordings changed")

    def sim(self, plan=None, max_retries=0) -> Path:
        text = LIVE_SIM.replace("PLAN = {}", f"PLAN = {plan or {}!r}")
        text = text.replace("MAX_RETRIES = 0", f"MAX_RETRIES = {max_retries}")
        path = self.scratch / "live_sim.py"
        path.write_text(text, encoding="utf-8")
        return path

    def args(self, sim, *extra, prices=None):
        return ["live", "--entry", str(sim), "--inputs", str(self.walk), "--lore", "none",
                "--timings-dir", str(self.timings), "--prices", str(prices or self.prices), "--quiet", *extra]

    def run_cli(self, *args):
        env = {k: v for k, v in os.environ.items()
               if k not in ("OPENROUTER_API_KEY", KEY_ENV, "REPLAY_CHILD_PYTHONPATH")}
        env[KEY_ENV] = FAKE_KEY
        env["PYTHONPATH"] = str(REPO)
        return subprocess.run([PYTHON, "-m", "replay", *args], cwd=str(REPO), env=env,
                              capture_output=True, text=True, timeout=120)

    def run_in_process(self, *args, settings=None, transport=None):
        """cli.main in this process, with the price list served by a fake transport and the
        network closed: any real connection attempt from the parent fails the test."""
        def no_network(*a, **k):
            raise AssertionError("the live tool tried to use the real network")

        out = io.StringIO()
        env = {KEY_ENV: FAKE_KEY}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(cli, "ai_settings", return_value=settings or {"base_url": BASE, "model": MODEL}), \
                mock.patch.object(live, "PRICE_LIST_TRANSPORT", transport), \
                mock.patch.object(socket, "getaddrinfo", no_network), \
                mock.patch.object(socket, "create_connection", no_network), \
                mock.patch.object(socket.socket, "connect", no_network), \
                contextlib.redirect_stdout(out):
            os.environ.pop("REPLAY_CHILD_PYTHONPATH", None)
            code = cli.main(list(args))
        return code, out.getvalue()

    def only_run(self) -> Path:
        runs = [p for p in self.timings.iterdir() if p.is_dir()]
        self.assertEqual(len(runs), 1, runs)
        return runs[0]

    def result(self, run_dir: Path) -> dict:
        return json.loads((run_dir / live.RESULT).read_text(encoding="utf-8"))

    def assert_no_key(self, root: Path):
        for path in root.rglob("*"):
            if path.is_file():
                self.assertNotIn(FAKE_KEY.encode("utf-8"), path.read_bytes(), str(path))

    def test_live_run_times_every_turn_and_saves_its_results(self):
        sim = self.sim({1: {"prompt": 1000, "completion": 100}, 2: {"sleep": 0.3}})
        done = self.run_cli(*self.args(sim, "--price-list", "skip"))
        self.assertEqual(done.returncode, EXIT_OK, done.stderr)
        run_dir = self.only_run()
        for name in (live.RESULT, live.SUMMARY, f"{live.DETAIL}/{live.EVENTS}", f"{live.DETAIL}/calls.jsonl",
                     f"{live.DETAIL}/transcript.txt", f"{live.DETAIL}/{live.META}"):
            self.assertTrue((run_dir / name).is_file(), name)
        self.assertRegex(run_dir.name, r"^\d{8}T\d{6}Z_[A-Za-z0-9._-]+$")

        result = self.result(run_dir)
        self.assertEqual(result["status"], "complete", result["status_reasons"])
        steps = result["steps"]
        self.assertEqual([s["label"] for s in steps], ["startup", "setup", "turn 1", "turn 2", "turn 3", "shutdown"])
        self.assertEqual([s["calls"] for s in steps], [0, 1, 2, 0, 2, 0])
        self.assertEqual(steps[3]["input"], "people")
        self.assertGreaterEqual(steps[2]["seconds"], 0.3)
        self.assertGreaterEqual(result["slowest_calls"][0]["api_seconds"], 0.3)
        self.assertEqual(result["slowest_calls"][0]["seq"], 2)
        self.assertIn("live_sim.py", result["slowest_calls"][0]["caller"])
        self.assertEqual(steps[1]["prompt_tokens"], 1000)
        self.assertAlmostEqual(steps[1]["cost_usd"], (1000 * 1.0 + 100 * 2.0) / 1e6)
        self.assertAlmostEqual(result["totals"]["cost_usd"], (1000 + 200 + 4 * (100 + 20)) / 1e6)
        self.assertEqual(result["totals"]["calls"], 5)
        self.assertEqual(result["ai"]["base_urls_used"], {BASE: 5})
        self.assertEqual(result["ai"]["models_requested"], {MODEL: 5})
        self.assertEqual(result["ai"]["models_served"], {MODEL: 5})
        self.assertEqual(result["pricing"]["calls_by_source"], {live.SOURCE_TABLE: 5})
        self.assertEqual(result["pricing"]["price_list"]["status"], "skipped")
        self.assertEqual(result["turns"]["count"], 3)

        self.assertIn("turn 3", done.stdout)
        self.assertIn("TOTAL", done.stdout)
        self.assertIn(f"Provider: {BASE} (5)", done.stdout)
        self.assertEqual(done.stdout, (run_dir / live.SUMMARY).read_text(encoding="utf-8"))
        self.assert_no_key(run_dir)

        # Offline rebuild with another price table re-prices from the saved tokens.
        cheaper = write_prices(self.scratch / "cheaper.json",
                               [dict(TABLE_RATES, base_url=BASE, model=MODEL, input_per_m=0.5, output_per_m=1.0)])
        again = self.run_cli("timings", str(run_dir), "--prices", str(cheaper))
        self.assertEqual(again.returncode, EXIT_OK, again.stderr)
        self.assertAlmostEqual(self.result(run_dir)["totals"]["cost_usd"], (1000 + 200 + 4 * (100 + 20)) / 2e6)

    def test_failed_timed_out_and_retried_calls_are_measured_not_rejected(self):
        # HTTP requests 2 and 3 time out (openai retries once, then gives up: one failed call);
        # request 5 is a server error that openai retries once with success.
        sim = self.sim({2: {"timeout": True}, 3: {"timeout": True}, 5: {"status": 500}}, max_retries=1)
        done = self.run_cli(*self.args(sim, "--price-list", "skip"))
        self.assertEqual(done.returncode, EXIT_OK, done.stderr)
        run_dir = self.only_run()
        result = self.result(run_dir)
        self.assertEqual(result["status"], "complete", result["status_reasons"])
        turn1 = result["steps"][2]
        self.assertEqual(turn1["label"], "turn 1")
        self.assertEqual((turn1["calls"], turn1["failed_calls"], turn1["retried_calls"], turn1["http_attempts"]),
                         (3, 1, 2, 5))
        self.assertIsNone(turn1["cost_usd"])
        # Unknown: the failed call, and the earlier attempt of the call that was retried and answered.
        self.assertEqual(turn1["unknown_cost_calls"], 2)
        self.assertAlmostEqual(turn1["cost_usd_known"], 2 * (100 + 20) / 1e6)
        self.assertEqual(result["pricing"]["retried_calls_not_fully_priced"], 1)
        self.assertIsNone(result["totals"]["cost_usd"])
        self.assertIn("+?", done.stdout)
        events, _ = live.read_events(run_dir / live.DETAIL / live.EVENTS)
        failed = [e for e in events if e.get("event") == "call" and not e["ok"]]
        self.assertEqual(len(failed), 1)
        self.assertIn("APITimeoutError", failed[0]["error"]["type"])

    def test_stopped_run_still_saves_partial_results(self):
        # HTTP request 3 (the second call of turn 1) never answers in time: --max-seconds kills the run
        # while that call is still waiting.
        sim = self.sim({3: {"sleep": 120}})
        done = self.run_cli(*self.args(sim, "--price-list", "skip", "--max-seconds", "8"))
        self.assertEqual(done.returncode, EXIT_TIMEOUT, done.stderr)
        run_dir = self.only_run()
        result = self.result(run_dir)
        self.assertEqual(result["status"], "incomplete")
        self.assertTrue(any("--max-seconds 8.0" in reason for reason in result["status_reasons"]),
                        result["status_reasons"])
        last = result["steps"][-1]
        self.assertFalse(last["finished"])
        self.assertTrue((run_dir / live.SUMMARY).is_file())
        self.assertIn("incomplete", done.stdout)
        # The call in flight does not vanish: it counts as sent, with unknown cost.
        self.assertEqual(last["label"], "turn 1")
        self.assertEqual((last["calls"], last["unfinished_calls"], last["failed_calls"]), (2, 1, 0))
        self.assertIsNone(last["cost_usd"])
        self.assertAlmostEqual(last["cost_usd_known"], (100 + 20) / 1e6)
        self.assertEqual(result["totals"]["unfinished_calls"], 1)
        self.assertIsNone(result["totals"]["cost_usd"])
        self.assertIn("+?", done.stdout)
        self.assertIn("STILL WAITING", done.stdout)

    def test_interrupted_run_still_saves_results_and_can_be_rebuilt(self):
        def interrupted_spawn(**kwargs):
            # The child had logged the setup step and one call that was still waiting; then Ctrl-C.
            clock = FakeClock(0.0)
            log = live.LiveLog(kwargs["out"] / live.EVENTS, clock)
            log.start()
            clock.now = 1.0
            log.ask(1)
            log.give(1, "1")
            log.call_start(seq=1, started=1.5, model=MODEL, base_url=BASE, caller=None)
            raise KeyboardInterrupt

        with mock.patch.object(cli, "_spawn", side_effect=interrupted_spawn):
            code, out = self.run_in_process(*self.args(self.sim(), "--price-list", "skip"))
        self.assertEqual(code, EXIT_INTERRUPTED, out)
        run_dir = self.only_run()
        result = self.result(run_dir)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("interrupted (Ctrl-C)", result["status_reasons"])
        meta = json.loads((run_dir / live.DETAIL / live.META).read_text(encoding="utf-8"))
        self.assertEqual(meta["exit"]["code"], EXIT_INTERRUPTED)
        self.assertTrue(meta["exit"]["interrupted"])
        self.assertEqual(result["totals"]["unfinished_calls"], 1)
        self.assertIsNone(result["totals"]["cost_usd"])
        self.assertTrue((run_dir / live.SUMMARY).is_file())
        self.assertIn("interrupted", out)

        # The recovery path: rebuild both files from detail/, offline.
        (run_dir / live.RESULT).unlink()
        (run_dir / live.SUMMARY).unlink()
        code, again = self.run_in_process("timings", str(run_dir), "--prices", str(self.prices))
        self.assertEqual(code, EXIT_OK, again)
        self.assertEqual(self.result(run_dir), result)
        self.assertEqual((run_dir / live.SUMMARY).read_text(encoding="utf-8"), again)

    def test_provider_cost_and_provider_price_list_are_used_and_saved(self):
        seen = []
        httpx = live._httpx()

        def models(request):
            seen.append((str(request.url), request.headers.get("authorization")))
            return httpx.Response(200, json={"data": [{"id": MODEL, "pricing": {
                "currency": "USD", "input_per_m": 3.0, "cached_input_per_m": 1.5, "output_per_m": 6.0}}]})

        sim = self.sim({1: {"prompt": 1000, "completion": 100, "cost": 0.25}, 2: {"cached": 40}})
        code, out = self.run_in_process(*self.args(sim), transport=httpx.MockTransport(models))
        self.assertEqual(code, EXIT_OK, out)
        self.assertEqual(seen, [(BASE + "/models", "Bearer " + FAKE_KEY)])
        run_dir = self.only_run()
        result = self.result(run_dir)
        listed = result["pricing"]["price_list"]
        self.assertEqual(listed["status"], "ok")
        self.assertTrue(listed["fetched_at"])
        self.assertEqual(listed["pricing"]["input_per_m"], 3.0)
        self.assertEqual(result["pricing"]["calls_by_source"], {live.SOURCE_PROVIDER: 1, live.SOURCE_PRICE_LIST: 4})
        self.assertEqual(result["steps"][1]["cost_usd"], 0.25)
        self.assertAlmostEqual(result["steps"][2]["cost_usd"],
                               ((60 * 3.0 + 40 * 1.5 + 10 * 6.0) + (100 * 3.0 + 10 * 6.0)) / 1e6)
        self.assertIn("provider price list (" + BASE + "/models", out)
        self.assert_no_key(run_dir)

    def test_failed_price_list_never_stops_the_run_and_unknown_stays_unknown(self):
        httpx = live._httpx()

        def refuse(request):
            raise httpx.ConnectError("fake: provider unreachable", request=request)

        empty = write_prices(self.scratch / "empty.json", [])
        code, out = self.run_in_process(*self.args(self.sim(), prices=empty), transport=httpx.MockTransport(refuse))
        self.assertEqual(code, EXIT_OK, out)
        result = self.result(self.only_run())
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["pricing"]["price_list"]["status"], "failed")
        self.assertIn("ConnectError", result["pricing"]["price_list"]["error"])
        self.assertEqual(result["pricing"]["calls_by_source"], {live.UNKNOWN: 5})
        self.assertIsNone(result["totals"]["cost_usd"])
        self.assertEqual(result["totals"]["cost_usd_known"], 0.0)
        total_line = next(line for line in out.splitlines() if line.startswith("TOTAL"))
        self.assertIn("unknown", total_line)


if __name__ == "__main__":
    unittest.main()

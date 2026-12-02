"""Small stand-in program used by the replay tests (it is not the Realitas simulation).

It reads the same kinds of chance the simulation reads (random, random.Random(),
SystemRandom, numpy, os.urandom, secrets, tempfile names, uuid, real id() values, clocks,
datetime, sleep, hash order, SQLite's own clock, directory order, object
addresses, the working directory) and
puts all of them into its model requests. Any source the replay tool fails to
pin therefore shows up as a request mismatch.

Model calls go through the real openai client; the HTTP layer is a fake
transport, so no network and no real model are involved. Like
openrouter_config.robust_llm_call, every call is wrapped in a retry loop that
swallows exceptions.

The tests copy this file and flip the flags below to make "changed code" variants.
"""
import datetime
import json
import os
import random
import secrets
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

try:
    import httpx2
except ImportError:  # plain openai releases use httpx
    import httpx as httpx2
import openai
from openrouter_config import AI_API_KEY_ENV

PROMPT_PREFIX = "Describe"
EXTRA_CALL = False
SKIP_LAST_CALL = False
TRY_NETWORK = False
LEAK_KEY_IN_PROMPT = False
SERVER_ERROR_ON_CALL = 0
ERROR_BODY_ON_CALL = 0
CONNECTION_ERROR_ON_CALL = 0
MAX_RETRIES = 0
TRANSPORT_EXPLODES = False
CALL_WITHOUT_MODEL = False

_served = {"count": 0}


def _fake_model(request):
    if TRANSPORT_EXPLODES:
        raise AssertionError("the fake transport was reached during replay")
    _served["count"] += 1
    assert request.headers.get("authorization", "").startswith("Bearer ")
    if _served["count"] == CONNECTION_ERROR_ON_CALL:
        raise httpx2.ConnectError("fake connection failure", request=request)
    body = json.loads(request.content)
    if _served["count"] == SERVER_ERROR_ON_CALL:
        return httpx2.Response(500, json={"error": {"message": "fake upstream failure", "type": "server_error"}})
    if _served["count"] == ERROR_BODY_ON_CALL:
        # OpenRouter can answer 200 with an error body instead of a completion.
        return httpx2.Response(200, json={"error": {"message": "fake provider error", "code": 502}})
    last = body["messages"][-1]["content"]
    # A real model never answers the same way twice; neither does this one.
    token = os.urandom(6).hex()
    return httpx2.Response(200, json={
        "id": f"gen-{token}",
        "object": "chat.completion",
        "created": 1700000000 + _served["count"],
        "model": body["model"],
        "choices": [{
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": f"[{token}] answer {_served['count']} to: {last[:60]}"},
        }],
        "usage": {"prompt_tokens": len(last), "completion_tokens": 9, "total_tokens": len(last) + 9},
    })


def make_client():
    return openai.OpenAI(
        api_key=os.environ[AI_API_KEY_ENV],
        base_url="https://openrouter.invalid/api/v1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(_fake_model)),
        max_retries=MAX_RETRIES,
    )


def robust_call(client, messages, temperature):
    for attempt in range(3):
        try:
            response = client.chat.completions.create(model="fake/model-1", messages=messages, temperature=temperature + attempt * 0.05, max_tokens=64, timeout=30)
            return response.choices[0].message.content
        except Exception as exc:
            print(f"attempt {attempt + 1} failed: {exc}")
    return None


def chance_summary():
    connection = sqlite3.connect("state.db")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, note TEXT, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    connection.execute("INSERT INTO events (note) VALUES (?)", ("tick",))
    connection.commit()
    sqlite_now = connection.execute("SELECT created_at FROM events ORDER BY id DESC LIMIT 1").fetchone()[0]
    sqlite_more = list(connection.execute(
        "SELECT CURRENT_TIMESTAMP, CURRENT_DATE, date('now'), julianday('now'), strftime('%s', 'now'), time()"
    ).fetchone())
    connection.close()
    with tempfile.NamedTemporaryFile() as handle:
        temp_name = handle.name

    notes = Path("notes")
    notes.mkdir(exist_ok=True)
    for name in ("zeta.txt", "alpha.txt", "mid.txt"):
        (notes / name).write_text(name)

    parts = {
        "random": random.random(),
        "own_rng": random.Random().randint(0, 10**9),
        "system_rng": random.SystemRandom().randint(0, 10**9),
        "uuid": str(uuid.uuid4()),
        "now": datetime.datetime.now().isoformat(),
        "utc": datetime.datetime.utcnow().isoformat(),
        "today": datetime.date.today().isoformat(),
        "time": time.time(),
        "perf": time.perf_counter(),
        "strftime": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hash_order": ",".join({"amber", "birch", "cobalt", "dune", "ember", "fjord"}),
        "hash": hash("realitas"),
        "sqlite_now": sqlite_now,
        "sqlite_more": sqlite_more,
        "urandom": os.urandom(8).hex(),
        "secret": secrets.token_hex(8),
        "secret_pick": secrets.choice(["salt", "silk", "spice", "tea"]),
        "temp": temp_name,
        "listing": os.listdir("notes"),
        "object": repr(object()),
        "ident": id(object()),
        "where": os.getcwd(),
    }
    try:
        import numpy
        parts["numpy"] = float(numpy.random.random())
        parts["numpy_rng"] = int(numpy.random.default_rng().integers(0, 10**9))
    except ImportError:
        pass
    return json.dumps(parts, sort_keys=True)


def main():
    client = make_client()
    name = input("Name your traveller: ")
    print(f"Hello {name}.")
    system = {"role": "system", "content": "You narrate a small test world."}

    first = robust_call(client, [system, {"role": "user", "content": f"{PROMPT_PREFIX} the market for {name}. Chance: {chance_summary()}"}], 0.7)
    print("1:", first)
    time.sleep(0.2)

    action = input("What do you do? ")
    second = robust_call(client, [system, {"role": "user", "content": f"{name} does: {action}. Chance: {chance_summary()}"}], 0.5)
    print("2:", second)

    if not SKIP_LAST_CALL:
        third = robust_call(client, [system, {"role": "user", "content": f"Summarise: {first} / {second}"}], 0.2)
        print("3:", third)
    if CALL_WITHOUT_MODEL:
        # Like llm_agents/diegetic_momentum_tracker.py in the old build: create() without model=,
        # which openai refuses locally; the caller falls back.
        try:
            client.chat.completions.create(messages=[system, {"role": "user", "content": "How tense is it?"}], temperature=0.3)
        except TypeError as exc:
            print("energy fallback:", exc)
    if EXTRA_CALL:
        print("4:", robust_call(client, [system, {"role": "user", "content": "One more thing."}], 0.2))
    if LEAK_KEY_IN_PROMPT:
        robust_call(client, [system, {"role": "user", "content": "key=" + os.environ[AI_API_KEY_ENV]}], 0.1)
    if TRY_NETWORK:
        import urllib.request
        try:
            urllib.request.urlopen("http://203.0.113.9/", timeout=1)
        except Exception as exc:
            print("network failed:", exc)

    Path("final.json").write_text(json.dumps({"name": name, "answers": [first, second]}, sort_keys=True))
    print("bye")
    input("> ")


if __name__ == "__main__":
    main()

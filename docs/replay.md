# Record and replay a Realitas run

Realitas asks a language model for almost everything it says, and the model
answers a little differently every time. So when the output changes after a
code change, you cannot tell whether the code broke or the model simply said
something else.

The replay tool fixes that. You **record** one run for real: every model call
is saved with its full answer, and everything else that is left to chance
(random numbers, the clock, ids, file order) is pinned to fixed values. After
that you can **replay** the run as often as you like, with no network and no
API key. Every model call is answered from the recording, so two replays give
byte-identical output. If changed code asks the model something different,
replay stops at that call and tells you exactly where and what changed.

## Record (needs a real key; makes paid model calls)

From the repository root, with the project's Python environment:

```bash
export REALITAS_AI_API_KEY=...       # or put it in .env
python3 -m replay record market-walk
```

This runs `MAIN/redesigned_main.py` with the scripted market walk in
`replay/walks/market_walk.txt`: `1` picks the first vessel offered at
character creation, then come the six market actions, then `quit`. The run
is shown in the terminal as it happens.

The recording is saved in `replay/recordings/market-walk/`:

| File | What is in it |
| --- | --- |
| `manifest.json` | the seed, the pinned clock start, the hash seed, the number of calls, checksums, versions |
| `calls.jsonl` | one line per model call, in order: call number, calling file:line, model, all messages, sampling settings, the complete answer and its token usage (gzipped to `calls.jsonl.gz` if over 10 MB) |
| `inputs.txt` | the scripted inputs that were typed |
| `transcript.txt` | everything the run printed |
| `final_state.json` | a fingerprint of every file the run left behind |
| `seed/lore/worldbuilding_database.json` | the lore database the run started from |

Before you record:

- **Lore database.** The simulation reads its lore from
  `simulation_data/worldbuilding_rag/`. Build it once with
  `python3 WORLD_BUILDER/realitas_lore.py`, or point to another copy with
  `--lore DIR`. A snapshot is stored in the recording.
- **Clean start.** The run starts in an empty scratch folder
  (`replay/runs/<name>-record/sandbox`), so saved sessions on your machine do
  not leak in.
- **A recording must be clean.** The recording is rejected and moved to
  `replay/recordings/<name>.rejected/` if any model call fails. A call counts
  as failed if:
  - it raises an error, such as a rate limit or a server error;
  - it answers with an error body or with no choices;
  - its answer cannot be read;
  - the openai library had to retry it behind the scenes.

  The recording is also rejected if the run uses the network outside a model
  call. Record it again.
- **No secrets.** The API key is never written anywhere. Header-like fields
  (Authorization, api_key) are replaced by `[REDACTED]`. If a secret-looking
  string (`sk-or-...`, `sk-ant-...`, a bearer token, or the value of
  `REALITAS_AI_API_KEY` or any other `*KEY*`/`*TOKEN*`/`*SECRET*` variable) shows up in
  anything that would be saved, the recorder refuses to write it and stops.

Use `--force` to replace an existing recording, `--inputs FILE` for a different
script, and `--seed N` for a different seed. The default seed is 1234.

### Calls the old code makes wrongly

Some calls fail before they ever reach the provider, because the calling code
itself is wrong. For example, a call to `create()` without `model=`. openai
then raises a `TypeError` locally, and the code falls back. That is what the build does, so it does not reject the recording. It is saved as an accepted call with a `raised` entry instead of a
`response`, and replay raises the same error with the same message.

This applies only when all three hold:
- the error is exactly a `TypeError` or `ValueError`, not an openai API error;
- no HTTP request was made for the call;
- the request otherwise matched the recording on replay.

Every provider failure still rejects the recording.

## Replay (offline; no key needed)

```bash
python3 -m replay replay market-walk
```

Each replay writes to a new folder, `replay/runs/market-walk/run-1`,
`run-2`, and so on. Each folder holds `transcript.txt`, `final_state.json` and
`report.json`. To check that two replays are identical:

```bash
python3 -m replay compare replay/runs/market-walk/run-1 replay/runs/market-walk/run-2
```

Replay never touches the network. Any attempt to open a connection stops the
run. When replay finds a problem it stops at once and says why. The exit code
tells you which problem it found:

| Exit code | Meaning |
| --- | --- |
| 0 | every call matched and was answered from the recording |
| 3 | a model request differs from the recording; the message names the call number, the calling file:line and the first differing field (for example `messages[1].content`, with the text around the first changed character) |
| 4 | the code asked for more model calls than the recording holds |
| 5 | the code asked for fewer model calls than the recording holds (the first call that was never made is named) |
| 6 | the code tried to use the network (during a recording: outside a model call) |
| 7 | the scripted inputs did not line up with the run |
| 8 | the recording is rejected (a failed call, or edited or damaged files) |
| 9 | a secret-looking string would have been written |
| 10 | the run ended differently from the recorded run |

Retry loops in the simulation (such as `robust_llm_call`) cannot hide a stop:
replay ends the process at once, before any retry can run.

## What is pinned, and how

The same pins are used when recording and when replaying, so the simulation
sends exactly the same requests both times.

- **Random numbers.** Python's `random` is seeded. Unseeded `random.Random()`,
  `random.SystemRandom()` and numpy generators get seeds derived from the run
  seed. So do `os.urandom`, the `secrets` module and the random part of
  `tempfile` names. Temporary files go to a `tmp` folder inside the run's own
  folder.
- **Hash order.** The run uses `PYTHONHASHSEED=0`, which fixes set order and
  `hash()`.
- **Clock.** `time.time`, `datetime.now`, `date.today`, `perf_counter` and the
  others start at 2026-01-01 09:00 UTC and move 1 ms per reading. `time.sleep`
  moves the pinned clock instead of the real one. SQLite's own clock uses the
  same pinned clock: `datetime`, `date`, `time`, `julianday` and `unixepoch`
  with `'now'`, `strftime(..., 'now')`, and `CURRENT_TIMESTAMP`, `CURRENT_DATE`
  and `CURRENT_TIME`.
- **Ids.** `uuid.uuid4` and `uuid.uuid1` come from a seeded generator.
- **Object addresses.** These are normalized, not pinned. `id()` still returns
  the real memory address, but in prompts and transcripts any number of 10 or
  more digits becomes `<BIGINT>` and any `0x...` address becomes `0x?` (see
  *Machine details* below).
- **Files.** Directory listings are sorted. The run starts in an empty folder.
  Two Realitas registries that normally live next to the code are moved into
  that folder.
- **Settings.** `.env` is not loaded inside the run; the tool sets a fixed
  environment, including the time zone (UTC) and the terminal size (120x40). The image, video and viewer features are switched off (they call
  FAL and start servers). The pygame windows stay closed.
- **Machine details.** Folder paths, memory addresses (`0x7f...`) and other
  numbers 10 digits or longer in prompts and transcripts are replaced by
  placeholders. That lets a recording made on one computer be replayed on
  another. Raw addresses from `id()` are that long: 10 digits on macOS and 14–15
  on Linux. Realitas prints them as "Context ID". The rule also hides 10-digit
  epoch seconds, such as readings of the pinned clock; those are deterministic
  anyway.

While a recording makes its real API calls, the HTTP library keeps the real
clock, real ids and its own random numbers for timeouts and retries. It is
also the only code allowed to use the network. Those reads never reach the
simulation, so they cannot shift what it sees.

If replay notices that the pinned values were read a different number of times
than during the recording, but the requests still match, it prints a warning
and notes the first call where this happened in `report.json`
(`first_pin_drift`).

## Replaying against changed code

Replay runs whatever code is in the working tree. Change the code, then run
`python3 -m replay replay market-walk` again. If the code still sends exactly
the recorded requests, the replay passes. If not, it stops at the first call
that changed. To try a different entry script, pass `--entry PATH`.

## Switching the AI

Distortia uses one AI, chosen in one place: the three lines at the top of
`openrouter_config.py`.

```python
AI_BASE_URL = "https://api.refuseless.com/v1"         # any OpenAI-compatible chat completions API
AI_MODEL = "deepseek-v4.1-flash-abliterated-fast"     # the model every call uses
AI_API_KEY_ENV = "REALITAS_AI_API_KEY"                # the environment variable holding the key
```

To switch:

1. Edit those three lines (usually only `AI_MODEL`, sometimes `AI_BASE_URL`).
2. Set the key in the variable named by `AI_API_KEY_ENV`:
   `export REALITAS_AI_API_KEY=...` (or put it in `.env`).
3. Re-record the market walk (real, paid model calls):

   ```bash
   python3 -m replay record market-walk --force
   ```

4. Replay it to confirm, with no network and no key:

   ```bash
   python3 -m replay replay market-walk
   ```

A model change makes replay of the old recording stop at call #1 with
`first differing field: model`. That is by design: the recording holds the
old model's answers. It passes again once the walk is re-recorded. The tests
never call a model and do not depend on which model is chosen.

## Thinking

The AI returns two parts for every request: its private thinking and the real
answer. Both share one `max_tokens` limit. One line right under `AI_MODEL` in
`openrouter_config.py` sets how hard it thinks:

```python
AI_THINKING = None    # None (send nothing: model default), "off", "low", "high" or "max"
```

Every client from `openrouter_config.py` adds room for thinking on top of each
call's own `max_tokens` (calls that set none keep none). It also sends
`reasoning_effort` only when `AI_THINKING` is set:

| `AI_THINKING` | `reasoning_effort` sent | extra tokens |
| --- | --- | --- |
| `None` | nothing (this model's default is `low`) | 4000 |
| `"off"` | `off` | 0 |
| `"low"` | `low` | 4000 |
| `"high"` | `high` | 8000 |
| `"max"` | `max` | 16000 |

The extra tokens are listed in `ai_thinking.py` (`THINKING_ROOM`). Billing is
per token used, so unused room costs nothing. The map-drawing call asks for
more answer room of its own (`LAYOUT_ANSWER_LIMIT` in `llm_layout_generator.py`,
card #27); any answer cut off by the limit prints an "Answer cut off" warning.

The thinking never reaches the user. It is removed from the reply before any
app code sees it, and an empty answer is retried, never filled with thinking.
It goes to a private log instead: `logs/ai_thinking/<YYYY-MM-DD>.jsonl`
(gitignored), one line per request in every run, normal, recorded, replayed or
live. Each line holds the time (the provider's own stamp), `run_mode` (`normal`
for an ordinary run; `record`, `replay` or `live` inside `python3 -m replay`), the
process id, the calling file:line, the model, `thinking_setting`, `reasoning_effort_sent`, the
caller's own limit (`answer_limit`), the limit sent (`limit_sent`), the thinking,
the answer, the finish reason, the token usage, and any error. It never holds the
prompt or the API key, and secret-looking strings are replaced by `[REDACTED]`.
Nothing is printed. To clear it, delete the folder.

Changing `AI_THINKING` or the extra tokens changes what is sent (`max_tokens`,
`reasoning_effort`), so replay of an older recording stops at the first changed
call, naming `params.max_tokens` or `params.reasoning_effort`. Re-record the
walk (real, paid calls): `python3 -m replay record market-walk --force`.

## Timing a live run

To measure the time and cost of every turn against the real model, without
touching the recording, use `python3 -m replay live`; see `docs/live-timing.md`.

## Tests

The tests use a small stand-in program (`tests/fixtures/replay/fake_sim.py`)
with the real openai client and a fake transport, so they need no key, no
network and no model:

```bash
.venv/bin/python -m pytest -p no:cacheprovider tests/test_replay*.py
```

Without the openai package, the end-to-end tests fail rather than skip, so a
wrong interpreter cannot pass silently. Set `REPLAY_ALLOW_SKIP=1` to skip them
on purpose.

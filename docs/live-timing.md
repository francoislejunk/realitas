# Live timing: time and cost of every turn

The live timing tool plays the scripted market walk once against the real model
and measures each turn. Distortia is a reality simulation, and this run is the
yardstick for the goal of under 10 seconds per turn. Each player turn gets:

- the wall-clock seconds for the whole turn
- the number of AI calls, including failed and retried ones
- the prompt and completion tokens
- the cost in US dollars

You also get totals for the run, the provider and model that actually answered,
and a saved result file. The tool only measures. It does not change the
simulation, the model or the recording.

## Run it (real, paid model calls)

From the repository root, with the project's Python environment:

```bash
export REALITAS_AI_API_KEY=...       # or put it in .env
python3 -m replay live
```

This runs `MAIN/redesigned_main.py` with the market walk in
`replay/walks/market_walk.txt`, the same walk the recording uses:

1. `1` picks the first vessel. This is the setup step.
2. The six market actions follow. These are the six turns, and `people` (a list
   command that makes no AI call) is one of them.
3. `quit` ends the run. This is the shutdown step.

The run uses the same fixed seed, clock and headless settings as
`python3 -m replay record`, so the simulation sees the same chance each time.
Only the model's answers vary. It needs the lore database, like a recording
does (see `docs/replay.md`).

It **never writes a recording**. `replay/recordings/market-walk` stays exactly as
it is, and a live run cannot be replayed.

Options: `--max-seconds N` stops the whole run after N seconds (default 1800).
`--target-seconds N` marks turns slower than N (default 10). `--inputs FILE`
runs another walk, and `--setup-inputs N` says how many of its first lines come
before the first turn (default 1). `--price-list skip` does not ask the provider
for prices. `--quiet` hides the simulation's own output.

## What it costs, roughly

**Dated estimate (2026-12-02), not a measurement: about five US cents per run.**
The first live run replaces it.

Carmack counted the tokens of the recorded market walk: 124 calls, 260,361
prompt tokens (74,368 of them cached) and 65,258 completion tokens. Priced with
the rates that were in `replay/prices.json` on 2026-12-02, that came to about
$0.054. The rates themselves live only in `replay/prices.json`; look there for
the current ones. The formula is:

```
cost = ((prompt - cached) x input + cached x cached_input + completion x output) / 1,000,000
```

`input`, `cached_input` and `output` are US dollars per 1M tokens.

A live run makes about as many calls as the recording, but the model answers
differently every time, so the real figure will move a little.

## What it prints

The simulation's output scrolls by first. Then the tool prints a summary like
this one (the numbers are made up):

```
Live timing of market_walk.txt, started 2026-12-03T10:00:00+00:00
Status: complete
Provider: https://api.refuseless.com/v1 (124)
Model asked: deepseek-v4.1-flash-abliterated-fast (124); model that answered: ...
Cost source: provider price list (https://api.refuseless.com/v1/models, read 2026-12-03T10:00:00+00:00)

Step        Seconds Calls Failed Retried Prompt tok   Cached Compl. tok     Cost USD   Input
startup       41.20    20      0       0     40,000   10,000     12,000     0.009000
setup         60.10    30      0       0     70,000   20,000     15,000     0.014000   1
turn 1        14.30    14      0       1     30,000    9,000      7,000     0.006000 * I leave the safehouse and walk to the busiest ...
turn 2         0.02     0      0       0          0        0          0     0.000000   people
...
shutdown       0.40     0      0       0          0        0          0     0.000000   quit
TOTAL        190.00   124      0       1    260,000   74,000     65,000     0.054000

Turns: 6 of 6, 80.00 s in all, mean 13.33 s, slowest turn 1 (14.30 s); 3 over the 10 s target (turn 1, 3, 5); ...
Slowest calls:
  #57   turn 3        6.10 s  agents/interpreter_agent.py:2700 in analyze
```

How to read it:

- **Steps.** `startup` runs from launch to the first prompt. `setup` is the
  vessel choice and the world being built. `turn 1`–`turn 6` are the six actions.
  `shutdown` runs from `quit` to the end.
- **Seconds.** A turn starts when its input is handed to the simulation and
  ends when the simulation asks for the next input. That is the time the
  player waits for the next prompt, including any retry pauses.
- **Calls.** Every AI call that reached the provider is counted in the step
  where it started.
  - A retry by the simulation's own retry loop is a separate call.
  - A retry inside the openai library stays one call and is counted under
    `Retried`.
  - `Failed` counts sent calls that raised an error or came back unusable, so
    it is never more than `Calls`.
  - A call that the calling code refused before anything was sent is not in
    `Calls`; a line under the table counts those.
  - A call still waiting for the model when the run stopped is in `Calls`. It
    is listed as `STILL WAITING`, and a line under the table counts those.
- **Cost USD.**
  - `unknown` means no price was known.
  - `0.001900+?` means part of the row's cost is unknown; only the known part
    is shown. These calls have an unknown part:
    - a failed call;
    - a call still waiting when the run stopped;
    - a call that was answered only after openai retried it, because the
      earlier attempts may have been billed but report no usage.
  - Cost is never shown as 0 just because it is unknown.
- **Marks.** `*` marks a turn over the target. `~` marks the step the run was
  in when it stopped early.
- **Slowest calls** names the five slowest calls with their calling file and
  line: the place to look first for the 10-second goal.
- **Time the measuring itself added** is the tool's own bookkeeping around the
  model calls. It is included in the seconds and is normally a few
  milliseconds per call.

## What it saves

Each run gets a new folder, `replay/timings/<UTC time>_<model>/`. An existing
folder is never reused.

| File | What is in it | Kept in git? |
| --- | --- | --- |
| `timings.json` | everything in the summary, machine-readable: each step, totals, turn totals, the provider and models, the price source and the prices read | yes, small enough to commit |
| `summary.txt` | the printed summary | yes |
| `detail/events.jsonl` | one line per input and per AI call, written as it happens | no (`replay/.gitignore`) |
| `detail/calls.jsonl` | every call in full (request, answer, usage) | no |
| `detail/meta.json`, `detail/transcript.txt`, `detail/sandbox/` | the settings, everything the run printed, its scratch folder | no |

To rebuild `timings.json` and `summary.txt` from `detail/`, offline and without
a key, run this:

```bash
python3 -m replay timings replay/timings/<run-folder>
```

Use it after correcting a price. It is also the **recovery path** when the
tool itself was stopped before it could write the two files, for example by a
second Ctrl-C or a closed terminal. `detail/` is written as the run goes, so
nothing measured is lost.

### The private thinking log

A live run also appends one line per AI call to the private thinking log,
`logs/ai_thinking/<YYYY-MM-DD>.jsonl` (gitignored, never printed). Each line holds
the AI's thinking, its answer, the finish reason, the token usage, the caller's
own limit and the limit sent. Its `run_mode` is `live` (a replay shows
`replay`, a normal run `normal`). To compare a run with thinking on and one with
thinking off, set `AI_THINKING` in `openrouter_config.py` before each run (see
`docs/replay.md`, "Thinking"). Then tell the runs apart by `thinking_setting` and
`pid` in the log. The thinking tokens count as completion tokens in the cost.

After a comparison run, put the line back to `AI_THINKING = None` before
committing: `tests/test_ai_room_and_thinking.py` checks that the setting is unset.

## Where the cost comes from

For each call, the first of these that is available is used:

1. **`usage.cost` in the answer** ("provider-reported"), if the provider
   sends it.
2. **The provider's price list** ("provider price list"). Before the
   simulation starts, the tool reads `<AI_BASE_URL>/models` once with the same
   key and takes `data[i].pricing` for `AI_MODEL`. The prices read, the format
   they were read in, and the time they were read are saved in `timings.json`.
   If this read fails, the run goes on. The read has a 15-second limit for each
   stage of the request (connecting, sending, each wait for data), not for the
   request as a whole.
3. **`replay/prices.json`** ("price table"). This is the one hand-kept price
   spot, keyed by base URL plus model. Each entry says where its price came
   from and when.
4. Otherwise the cost is **unknown**.

Two price formats are read, both in the provider's list and in the price table:

- **Per 1M tokens:** `input_per_m`, `cached_input_per_m` and `output_per_m`,
  with an optional `currency`. This is the format Refuseless shows in public
  listings, and the format of `replay/prices.json`.
- **Per token, OpenRouter style:** `prompt`, `input_cache_read` and
  `completion` (US dollars per token, usually as strings), multiplied by
  1,000,000.

If an entry has any `*_per_m` field, that format is used. A currency other than
USD, or a missing input or output price, makes the entry unusable. **Which
format Refuseless's `/models` really returns is unconfirmed until the first
live run.** `timings.json` shows what was received under
`pricing.price_list.pricing` and how it was read under
`pricing.price_list.rates.format`.

Cached prompt tokens are charged at the cached price. If no cached price is
given, they are charged at the full input price. A failed call, or one still
waiting when the run stopped, has unknown cost. A call that the caller's own
code refused before anything was sent costs 0.

**Changing the model or a price.** The model is still chosen only in
`openrouter_config.py` (see `docs/replay.md`). If the provider lists its prices,
nothing else needs to change. If it does not, add or edit the one entry in
`replay/prices.json`. A model without a price is reported as unknown, never as
free.

## Failed, slow and stopped runs

- A failed AI call does not stop or reject the run. That covers errors,
  timeouts, error bodies and answers with no choices. The call is counted,
  timed and charged to its turn with unknown cost.
- Slow calls are simply measured; the slowest five are listed.
- `--max-seconds` stops the whole run if it hangs, and Ctrl-C stops it by
  hand. Everything measured up to that moment is kept, and `timings.json` and
  `summary.txt` are still written:
  - `timings.json` says `"status": "incomplete"` with the reason;
  - the step that was running is marked unfinished (`~`), with its seconds
    counted up to the last thing measured;
  - an AI call that was still waiting is counted as sent, with unknown cost.
- Network use outside an AI call (for example images) stops the run, because
  its time and cost would not be measured. It is switched off in these runs.
- A run is `complete` only when it used every scripted input and the
  simulation ended normally: it returned, or exited with code 0 or no code.
  Any other ending, such as a crash or a non-zero exit, is given as a reason in
  `status_reasons`.

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | the walk ran to its end |
| 7 | the run ended before all inputs were used, or the simulation did not end normally |
| 11 | stopped by `--max-seconds` |
| 130 | interrupted with Ctrl-C |

The other codes are as in `docs/replay.md`. Results are saved in every case. If
they are not (the tool itself was killed), rebuild them with
`python3 -m replay timings <folder>`.

## Tests

The tests need no key, no network and no model. A pinned clock checks the time
of each turn exactly. A small stand-in program uses the real openai client over a
fake HTTP transport, and the provider price list comes from a fake transport too:

```bash
python3 -m pytest -p no:cacheprovider -q tests/test_live_timing*.py
```

They run in about half a minute and are part of `scripts/smoke-test.sh`.

# Safety net: tests for what already works

These tests pin down what Distortia does **today** in the parts that worked in
the smoke runs, so that a later change that breaks them fails at once. They
make no model calls and use no network or keys, and they leave nothing behind.

## Run them

From the repository root:

```bash
python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
```

`scripts/smoke-test.sh` runs them too, so CI does.

## What each file protects

| File | Protects |
| --- | --- |
| `tests/test_safety_net_travel.py` | Travel between locations in the live entry `MAIN/redesigned_main.py`: travel time (`calculate_travel_time`), move detection (`_detect_location_move`), multi-segment journeys (`TravelChunkingState`) and the "3 minutes or less moves at once" rule; plus `location_distance_tracker.py` routes and `journey_chunking_system.py` duration and chunking. |
| `tests/test_safety_net_theft.py` | Theft detection: `InterpreterAgent.detect_monetary_exchange` reading a "Theft" answer, `EnhancedMonetaryProcessor.process_enhanced_transaction` moving items, money and sympathy, and the witness side (`ExchangeSystem.process_witness_reactions`, `witness_reaction_system.py`). |
| `tests/test_safety_net_goals.py` | Goal tracking: `goal_progress_tracker.py` (how a model answer becomes progress, clamping, completion, which actions are evaluated, the progress printout) and `goal_task_system.GoalTaskManager`. |
| `tests/test_safety_net_dice.py` | Dice and scoring: `unified_formula.py` (status modifier table, 2d6-7 serendipity, the full formula), `sympathy_utils.py`, the success ladders in `narrative_utils.py`, the live exploration scoring in `ConductorAgent.handle_inquiry`, and `rule_of_3s.py`. |
| `tests/test_safety_net_initiative.py` | Initiative: `initiative_system.py` (serendipity table, actor initiative, turn order, arrivals and departures), checked against the documented rule in `UTAS OBJECTIVE.md` (Swiftness + Serendipity; ties to higher Swiftness, then a coin toss), and `InterpreterAgent.roll_for_initiative`. |
| `tests/test_safety_net_rewrite_guard.py` | The description rewrite guard: `NarratorAgent.generate_contextual_exploration_action_result_narrative`, which rejects a model description containing a "sweeping" phrase (and asks again, up to 2 more times), strips meta-commentary, and puts the user actor's narration into second person through `ResponseNormalizer._ensure_narrative_sensory_perspective`. Also the smaller exchange-path guard, `generate_ua_action_perceptual_narrative`. |
| `tests/fixtures/safety_net/safety_net_support.py` | Shared set-up, not a test file (see below). |

## How they stay offline and repeatable

- **No real model.** `OpenRouterConfig.create_client` is replaced by a function
  that refuses, and the AI key variables are removed. Model answers come from a
  small fake client: either typed in the test, or the real answers saved in the
  recorded market walk (`replay/recordings/market-walk`, see `docs/replay.md`),
  which is only read and is checksum-checked by the replay tool's loader. Every
  refusal (a real client asked for, or more fake-client calls than the test
  scripted) is recorded, and the test fails at the end if any happened, even
  when the simulation's own error handling swallowed the error. A test that
  expects a refusal says so with `expect_refusals(n)`.
- **No network.** Socket connections and name lookups raise an error.
- **No chance.** `random` is seeded (and its previous state put back after each
  test), and dice are patched wherever a test checks a roll.
- **No litter.** Each test runs in its own temporary folder, because several
  modules write to `simulation_data/` in the working folder.
- **Live code, not copies.** The travel functions are read straight out of
  `MAIN/redesigned_main.py` (only the named functions are compiled; the
  whole script is not imported). If one is renamed or moved, the test says so.
- **Missing packages.** If `openai` or `python-dotenv` is not installed, a small
  stand-in is used so the simulation's own logic can still be tested; the
  stand-in openai client refuses to be built, and a warning names every
  stand-in used. With `requirements.txt` installed, the real packages are used.

## "CURRENT BEHAVIOUR, suspected bug"

Some tests pin behaviour that looks wrong. Each is marked in the test with a
comment starting `CURRENT BEHAVIOUR, suspected bug:` and none is fixed here. If
you fix one on purpose, update that test in the same change.

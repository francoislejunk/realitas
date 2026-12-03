"""Safety net: goal tracking (card #20, area 3).

Protects goal_progress_tracker (evaluate_progress, should_evaluate_progress,
process_goal_progress, display_goal_progress_update), goal_task_system.GoalTaskManager
and ActorSheet.update_goal_progress. Offline; the model's answer comes from the
answers frozen from the pre-#369 market walk (commit 2673674, call #102) or FakeClient.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

import goal_progress_tracker as gpt  # noqa: E402
from goal_task_system import GoalImportance, GoalTaskManager  # noqa: E402
from narrative_utils import get_success_level_numeric  # noqa: E402

GOAL = "Track a compromised route in a data-slum processing hub without losing your last trusted witness."
FLATTER = "I try to talk the vendor into giving me a better price by flattering their goods."
FLATTER_RESULT = (
    "You lean into the pitch, praising the vendor's protein cakes as if they were delicacies, and the woman's "
    "scowl softens into a grudging nod as she knocks a few credits off the tag. She gestures toward a battered "
    "tray of pale, gelatinous cubes—yield-gel, she claims, cut with real fruit pulp—and mutters that "
    "the morning batch is going fast."
)


def answer(advanced, increment, completed=False, reasoning="r"):
    return ('{"goal_advanced": %s, "progress_increment": %s, "reasoning": "%s", "goal_completed": %s, '
            '"completion_narrative": null}' % (str(advanced).lower(), increment, reasoning, str(completed).lower()))


class GoalCase(net.SafetyNetCase):
    def setUp(self):
        super().setUp()
        self.ines = net.make_actor("Ines Kalder, the Quiet Ledger", user=True, goals=[GOAL])

    def tracker(self, *answers):
        tracker = gpt.GoalProgressTracker.__new__(gpt.GoalProgressTracker)
        tracker.client = net.FakeClient(*answers)
        tracker.model = net.oc.AI_MODEL
        return tracker

    def goal(self):
        return self.ines.sheet.goal_task_manager.goals[0]

    def progress(self, tracker, action=FLATTER, success_level=3):
        with net.quiet():
            return gpt.process_goal_progress(tracker, self.ines, action, FLATTER_RESULT, success_level)


class RecordedWalkTests(GoalCase):
    def test_recorded_flattery_moves_the_goal_one_percent(self):
        """The answer is frozen from the pre-#369 walk (commit 2673674); move it back to the
        live recording (net.recorded_answer) when a recording reaches this step again."""
        # Pre-#369 walk, transcript lines 1242-1245: "Goal Progress: 0% -> 1% (+1%)".
        recorded = net.frozen_answer("goal_progress_tracker.py", "evaluate_progress", "CURRENT PROGRESS: 0%")
        tracker = self.tracker(recorded)
        info = self.progress(tracker)
        self.assertEqual(info["old_progress"], 0.0)
        self.assertAlmostEqual(info["new_progress"], 0.01)
        self.assertFalse(info["goal_completed"])
        self.assertAlmostEqual(self.goal().progress, 0.01)
        request = tracker.client.requests[0]
        self.assertEqual((request["model"], request["temperature"], request["max_tokens"]), (net.oc.AI_MODEL, 0.7, 500))
        self.assertIn(f"GOAL: {GOAL}\nIMPORTANCE: major\nCURRENT PROGRESS: 0%", tracker.client.prompt())
        with net.quiet() as out:
            gpt.display_goal_progress_update(info, self.ines.sheet.name)
        self.assertIn("Goal Progress: 0% → 1% (+1%)", out.getvalue())


class EvaluationTests(GoalCase):
    def evaluate(self, reply, current=0.0):
        return self.tracker(reply).evaluate_progress(self.goal(), current, FLATTER, FLATTER_RESULT)

    def test_increment_is_clamped_to_0_to_5_percent(self):
        self.assertEqual(self.evaluate(answer(True, 0.5)).progress_increment, 0.05)
        self.assertEqual(self.evaluate(answer(True, -0.2)).progress_increment, 0.0)

    def test_overshoot_completes_the_goal(self):
        evaluation = self.evaluate(answer(True, 0.05), current=0.98)
        self.assertAlmostEqual(evaluation.progress_increment, 0.02)
        self.assertTrue(evaluation.goal_completed)

    def test_completion_jumps_to_100_percent(self):
        evaluation = self.evaluate(answer(True, 0.01, completed=True), current=0.4)
        self.assertAlmostEqual(evaluation.progress_increment, 0.6)

    def test_fenced_json_is_read(self):
        evaluation = self.evaluate("```json\n" + answer(True, 0.02) + "\n```")
        self.assertTrue(evaluation.goal_advanced)
        self.assertEqual(evaluation.progress_increment, 0.02)

    def test_unreadable_answer_means_no_progress(self):
        tracker = self.tracker("not json at all")
        evaluation = tracker.evaluate_progress(self.goal(), 0.0, FLATTER, FLATTER_RESULT)
        self.assertFalse(evaluation.goal_advanced)
        self.assertEqual(evaluation.progress_increment, 0.0)
        self.assertTrue(evaluation.reasoning.startswith("Evaluation failed"))
        self.assertEqual(len(tracker.client.requests), 1)


class ProcessTests(GoalCase):
    def test_completed_but_not_advanced_is_ignored(self):
        # CURRENT BEHAVIOUR, suspected bug: goal_completed=true is dropped unless the
        # model also says goal_advanced=true.
        self.assertIsNone(self.progress(self.tracker(answer(False, 0.0, completed=True))))
        self.assertEqual(self.goal().progress, 0.0)

    def test_advanced_with_zero_increment_is_ignored_and_logged(self):
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNone(self.progress(self.tracker(answer(True, 0.0))))
        self.assertIn("LLM contradiction", logs.output[0])
        self.assertEqual(self.goal().progress, 0.0)

    def test_finished_goal_is_not_evaluated(self):
        with net.quiet():
            self.ines.sheet.update_goal_progress(0, 1.0)
        tracker = self.tracker()
        self.assertIsNone(self.progress(tracker))
        self.assertEqual(tracker.client.requests, [])

    def test_actor_without_goals(self):
        tracker = self.tracker()
        nobody = net.make_actor("Nobody")
        with net.quiet():
            self.assertIsNone(gpt.process_goal_progress(tracker, nobody, FLATTER, "", 3))
        self.assertEqual(tracker.client.requests, [])

    def test_minimal_successes_never_count(self):
        # CURRENT BEHAVIOUR, suspected bug: success totals 0 and 1 both map to level 1,
        # and level 1 is skipped, so a Minimal success never moves a goal.
        tracker = self.tracker()
        self.assertEqual((get_success_level_numeric(0), get_success_level_numeric(1)), (1, 1))
        self.assertIsNone(self.progress(tracker, success_level=get_success_level_numeric(1)))
        self.assertEqual(tracker.client.requests, [])

    def test_trivial_action_filter_matches_inside_words(self):
        # CURRENT BEHAVIOUR, suspected bug: "sit" in "visit", "stand" in "understand",
        # "rest" in "arrest" make real actions count as trivial.
        tracker = self.tracker()
        self.assertFalse(tracker.should_evaluate_progress("I visit the vendor", 3))
        self.assertFalse(tracker.should_evaluate_progress("I understand the ledger", 3))
        self.assertFalse(tracker.should_evaluate_progress("I arrest the courier", 3))
        self.assertFalse(tracker.should_evaluate_progress("I look around", 5))
        self.assertTrue(tracker.should_evaluate_progress("I bribe the guard", 2))
        self.assertFalse(tracker.should_evaluate_progress("I bribe the guard", 1))

    def test_display_truncates_percentages(self):
        info = {"old_progress": 0.01, "new_progress": 0.015, "increment": 0.005, "goal_completed": False,
                "reasoning": "small", "completion_narrative": None}
        with net.quiet() as out:
            gpt.display_goal_progress_update(info, "Ines")
        self.assertIn("Goal Progress: 1% → 1% (+0%)", out.getvalue())


class GoalTaskManagerTests(net.SafetyNetCase):
    def test_legacy_goals_become_major(self):
        actor = net.make_actor("Ines", goals=[GOAL, "Second"])
        goals = actor.sheet.goal_task_manager.goals
        self.assertEqual([(g.description, g.importance, g.progress) for g in goals],
                         [(GOAL, GoalImportance.MAJOR, 0.0), ("Second", GoalImportance.MAJOR, 0.0)])

    def test_progress_is_clamped_and_round_trips(self):
        manager = GoalTaskManager()
        manager.add_goal("Find the courier", GoalImportance.LIFE_DEFINING)
        self.assertTrue(manager.update_goal(0, new_progress=1.7))
        self.assertEqual(manager.goals[0].progress, 1.0)
        self.assertTrue(manager.update_goal(0, new_progress=-0.3))
        self.assertEqual(manager.goals[0].progress, 0.0)
        self.assertFalse(manager.update_goal(5, new_progress=0.5))
        manager.update_goal(0, new_progress=0.25)
        copy = GoalTaskManager.from_dict(manager.to_dict())
        self.assertEqual((copy.goals[0].description, copy.goals[0].importance, copy.goals[0].progress),
                         ("Find the courier", GoalImportance.LIFE_DEFINING, 0.25))
        self.assertIn("Progress: [██░░░░░░░░] 25%", copy.get_summary())


if __name__ == "__main__":
    unittest.main()

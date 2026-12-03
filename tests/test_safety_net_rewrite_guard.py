"""Safety net: the description rewrite guard (card #20, area 5).

"The rewrite guard" is NarratorAgent.generate_contextual_exploration_action_result_narrative
(agents/narrator_agent.py, guard block "SWEEPING ACTION DETECTOR WITH REGENERATION").
It is the one place on the live exploration path (MAIN/redesigned_main.py, the
"ACTION RESULT" narration) that inspects a model's description and
- rejects it: a "sweeping" phrase (location change, chained actions, time skip)
  that is not in the user's own input triggers up to 2 regenerations;
- rewrites it: parenthetical meta-commentary is stripped, and the user actor's
  narration is forced into second person by
  ResponseNormalizer._ensure_narrative_sensory_perspective (response_normalizer.py).
It ran on call #97 of the pre-#369 market walk (commit 2673674); that answer is
frozen in tests/fixtures/safety_net/frozen_walk_answers.json. The exchange path's smaller guard,
generate_ua_action_perceptual_narrative, is pinned at the end.

Offline: _call_llm / robust_llm_call are replaced by scripted answers.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
"""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

from agents.narrator_agent import NarratorAgent  # noqa: E402
from response_normalizer import ResponseNormalizer  # noqa: E402

UA = "Ines Kalder, the Quiet Ledger"
NUA = "Adaeze the Tray-Tender"
FLATTER = "I try to talk the vendor into giving me a better price by flattering their goods."
HAGGLE = "I haggle with the vendor."


def perspective(text, name=UA, user=True):
    return ResponseNormalizer._ensure_narrative_sensory_perspective(text, name, is_user_actor=user)


class GuardCase(net.SafetyNetCase):
    def setUp(self):
        super().setUp()
        self.narrator = NarratorAgent.__new__(NarratorAgent)
        self.narrator.rag_system = None
        self.narrator.narrative_context_manager = None
        self.narrator.key_memories_system = None
        self.narrator.mention_system = None
        self.narrator.client = None
        self.narrator.model = net.oc.AI_MODEL
        self.prompts = []
        self.ines = net.make_actor(UA, user=True, shadow=4)
        patch = mock.patch("random.random", return_value=0.9)  # the 66% "descriptive" branch
        patch.start()
        self.addCleanup(patch.stop)

    def narrate(self, user_input, *answers, success_total=3):
        answers = list(answers)

        def fake_call_llm(prompt, **kwargs):
            self.prompts.append(prompt)
            return answers.pop(0)

        self.narrator._call_llm = fake_call_llm
        with net.quiet():
            return self.narrator.generate_contextual_exploration_action_result_narrative(
                user_input, self.ines, "A market street of tarp stalls.", success_total)


class RejectTests(GuardCase):
    def test_recorded_walk_description_passes_unchanged(self):
        """The answer is frozen from the pre-#369 walk (commit 2673674); move it back to the
        live recording (net.recorded_answer) when a recording reaches this step again."""
        # Pre-#369 walk, transcript line 1233.
        recorded = net.frozen_answer("agents/narrator_agent.py", "_call_llm",
                                     "crafting an exploration action RESULT", FLATTER)
        self.assertEqual(self.narrate(FLATTER, recorded["content"]), recorded["content"].strip())
        self.assertEqual(len(self.prompts), 1)
        self.assertIn(f"— Action: {FLATTER}", self.prompts[0])

    def test_sweeping_description_is_regenerated(self):
        result = self.narrate(HAGGLE, "You haggle, and then you wander off.", "You haggle and she nods.")
        self.assertEqual(result, "You haggle and she nods.")
        self.assertEqual(len(self.prompts), 2)
        self.assertNotIn("CRITICAL RETRY", self.prompts[0])
        self.assertIn("CRITICAL RETRY #1", self.prompts[1])

    def test_phrases_the_user_wrote_are_allowed(self):
        user_input = "I walk to the stall and haggle."
        self.assertEqual(self.narrate(user_input, "You walk to the stall and haggle."), "You walk to the stall and haggle.")
        self.assertEqual(len(self.prompts), 1)

    def test_still_sweeping_after_three_tries_is_returned_anyway(self):
        # CURRENT BEHAVIOUR, suspected bug: the guard only logs on the last attempt; the
        # multi-action description still reaches the user.
        bad = "You haggle, and then you leave."
        self.assertEqual(self.narrate(HAGGLE, bad, bad, bad), bad)
        self.assertEqual(len(self.prompts), 3)
        self.assertIn("CRITICAL RETRY #2", self.prompts[2])

    def test_indicator_inside_another_word_triggers_a_retry(self):
        # CURRENT BEHAVIOUR, suspected bug: plain substring match, so "leaves" counts as
        # "leave" and a harmless description is thrown away.
        result = self.narrate(HAGGLE, "The leaves rustle overhead as you haggle.", "You haggle; she nods.")
        self.assertEqual(result, "You haggle; she nods.")
        self.assertEqual(len(self.prompts), 2)

    def test_no_answer_at_all_uses_the_outcome_fallback(self):
        self.assertTrue(self.narrate(HAGGLE, None, None, None, success_total=-1).startswith("Your attempt backfires."))
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.narrate(HAGGLE, None, None, None, success_total=0),
                         "You try, but nothing meaningful comes of it just yet. The scene holds steady, "
                         "offering only hints and static details without yielding progress.")
        self.assertEqual(self.narrate(HAGGLE, None, None, None, success_total=2),
                         "You make headway. The immediate surroundings respond in subtle, telling ways, "
                         "revealing details that open a few promising avenues to pursue next.")


class RewriteTests(GuardCase):
    def test_meta_parentheticals_are_stripped(self):
        self.assertEqual(self.narrate(HAGGLE, "You haggle (SPARK hooks: none) and she nods."),
                         "You haggle and she nods.")
        self.assertEqual(self.narrate(HAGGLE, "You haggle (she smiles)  and pay."), "You haggle (she smiles) and pay.")

    def test_user_actor_is_put_in_second_person(self):
        # CURRENT BEHAVIOUR, suspected bug: the subject is swapped but the verb is not.
        self.assertEqual(self.narrate(HAGGLE, "Ines leans in and haggles."), "You leans in and haggles.")

    def test_user_actor_rewrites(self):
        self.assertEqual(perspective("You haggle."), "You haggle.")
        self.assertEqual(perspective("I haggle."), "You haggle.")
        self.assertEqual(perspective('"Deal," I say.'), 'You say, "Deal," I say.')
        # CURRENT BEHAVIOUR, suspected bug: these come out garbled.
        self.assertEqual(perspective("She shrugs."), "You shrugs.")
        self.assertEqual(perspective("Your hands shake."), "You Your hands shake.")
        self.assertEqual(perspective("The vendor shrugs."), "You The vendor shrugs.")

    def test_other_actor_rewrites(self):
        self.assertEqual(perspective("You see her nod.", NUA, False), "You see her nod.")
        self.assertEqual(perspective("Her hands tremble.", NUA, False), f"You see {NUA}'s hands tremble.")
        # CURRENT BEHAVIOUR, suspected bug: verb agreement and unknown openings are not
        # handled, and curly quotes are not recognised as dialogue (the quote check
        # tests the straight quote twice).
        self.assertEqual(perspective("Adaeze says the batch is fresh.", NUA, False),
                         f"You hear {NUA} says the batch is fresh.")
        self.assertEqual(perspective("nods slowly.", NUA, False), f"You see {NUA} nods slowly.")
        self.assertEqual(perspective("The crowd parts.", NUA, False), f"You see {NUA} The crowd parts.")
        self.assertEqual(perspective("“Fresh,” she says.", NUA, False),
                         f"You see {NUA} “Fresh,” she says.")
        self.assertEqual(perspective('"Fresh," she says.', NUA, False), f'You hear {NUA} say, "Fresh," she says.')


class ExchangeAttemptGuardTests(GuardCase):
    """generate_ua_action_perceptual_narrative: keep a model paraphrase only if it starts with "You"."""

    def attempt(self, user_input, model_output):
        no_spatial = types.ModuleType("spatial_context_system")
        with mock.patch.dict(sys.modules, {"spatial_context_system": no_spatial}), \
                mock.patch("agents.narrator_agent.robust_llm_call", return_value=model_output) as call:
            text = self.narrator.generate_ua_action_perceptual_narrative(
                user_input=user_input, scene_description="A market street.")
        return text, call

    def test_model_text_must_start_with_you(self):
        self.assertEqual(self.attempt("I'll go to the stall", "Ines goes to the stall.")[0], "You will go to the stall")
        self.assertEqual(self.attempt("I'm ready", "You")[0], "You are ready")
        self.assertEqual(self.attempt("I nod", None)[0], "You nod")
        self.assertEqual(self.attempt("wave", "")[0], "You wave")
        text, call = self.attempt("", "anything")
        self.assertEqual(text, "You act.")
        call.assert_not_called()

    def test_added_actions_are_not_detected(self):
        # CURRENT BEHAVIOUR, suspected bug: the prompt forbids adding actions, but the
        # guard only checks the opening word.
        self.assertEqual(self.attempt("I nod", '"You nod and pocket the coin."')[0], "You nod and pocket the coin.")


if __name__ == "__main__":
    unittest.main()

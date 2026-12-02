"""Safety net: the dice and scoring maths (card #20, area 4).

Protects unified_formula.calculate_status_modifier / calculate_unified_result,
sympathy_utils.calculate_sympathy_modifier, the success ladders in
narrative_utils, the live exploration scoring in ConductorAgent.handle_inquiry,
and the keyword fallback / transitions in rule_of_3s. Offline; dice patched.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_dice.py
"""
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

from actor_sheet import SFactorType, StatusType  # noqa: E402
import narrative_utils  # noqa: E402
import rule_of_3s  # noqa: E402
import sympathy_utils  # noqa: E402
import unified_formula  # noqa: E402
from rule_of_3s import RuleOf3Category, RuleOf3Context  # noqa: E402


class StatusModifierTests(net.SafetyNetCase):
    def test_table_matches_utas_objective(self):
        # UTAS OBJECTIVE.md lines 295-301: status 0..5 -> +3..-2.
        table = {value: unified_formula.calculate_status_modifier(value) for value in range(6)}
        self.assertEqual(table, {0: 3, 1: 2, 2: 1, 3: 0, 4: -1, 5: -2})

    def test_out_of_range_values_are_clamped(self):
        self.assertEqual(unified_formula.calculate_status_modifier(-1), 3)
        self.assertEqual(unified_formula.calculate_status_modifier(9), -2)


class UnifiedFormulaTests(net.SafetyNetCase):
    def actor(self, **kwargs):
        return net.make_actor("Ines", user=True, **kwargs)

    def test_serendipity_is_2d6_minus_7(self):
        actor = self.actor(shadow=3)
        for dice, expected in (((1, 1), -5), ((6, 6), 5), ((3, 4), 0)):
            with mock.patch("random.randint", side_effect=list(dice)) as roll:
                result = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW)
            self.assertEqual(result["positive_components"]["serendipity"], expected, dice)
            self.assertEqual(roll.call_args_list, [mock.call(1, 6), mock.call(1, 6)])

    def test_positive_minus_negative_with_every_component(self):
        actor = self.actor(shadow=4, skills={"Stealth": 3}, endowments={"Ghosting": 1})
        actor.sheet.statuses[StatusType.STAMINA].value = 1
        result = unified_formula.calculate_unified_result(
            actor, SFactorType.SHADOW, skill_name="Stealth", endowment_name="Ghosting",
            supplement_val=2, serendipity_override=1, stress_level_override=9,
            targeted_status=StatusType.STAMINA,
        )
        self.assertEqual(result["positive_components"],
                         {"s_trait": 4, "skill": 3, "endowment": 1, "supplement": 2, "serendipity": 1, "total": 11})
        # Stress 9 clamps to 5 -> +2; Stamina 1 -> +2; no target -> no sympathy.
        self.assertEqual(result["negative_components"],
                         {"stress_modifier": 2, "status_modifier": 2, "sympathy_modifier": 0, "total": 4})
        self.assertEqual(result["final_result"], 7)
        self.assertEqual(unified_formula.format_calculation_display(result), "(4 + 3 + 1 + 2 + 1) - (2 + 2 + 0) = 7")

    def test_stress_levels_map_to_minus_2_through_plus_2(self):
        actor = self.actor()
        modifiers = [
            unified_formula.calculate_unified_result(
                actor, SFactorType.SHADOW, serendipity_override=0, stress_level_override=level,
            )["negative_components"]["stress_modifier"]
            for level in (0, 1, 2, 3, 4, 5, 6)
        ]
        self.assertEqual(modifiers, [-2, -2, -1, 0, 1, 2, 2])
        default = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW, serendipity_override=0)
        self.assertEqual(default["negative_components"]["stress_modifier"], 0)

    def test_super_name_is_an_alias_for_endowment(self):
        actor = self.actor(endowments={"Ghosting": 2})
        result = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW, serendipity_override=0,
                                                          super_name="Ghosting")
        self.assertEqual(result["positive_components"]["endowment"], 2)

    def test_supplement_zero_or_negative_falls_back_to_the_sheet(self):
        # CURRENT BEHAVIOUR, suspected bug: the docstring says pass supplement_val=0 for
        # inquiries, but 0 (or a negative value) means "use the sheet's supplement
        # bonus". ActorSheet has no get_supplement_bonus today, so it ends up 0.
        actor = self.actor()
        self.assertFalse(hasattr(actor.sheet, "get_supplement_bonus"))
        for value in (0, -2):
            result = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW, serendipity_override=0,
                                                              supplement_val=value)
            self.assertEqual(result["positive_components"]["supplement"], 0)
        with mock.patch.object(type(actor.sheet), "get_supplement_bonus", lambda sheet: 5, create=True):
            result = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW, serendipity_override=0,
                                                              supplement_val=0)
        self.assertEqual(result["positive_components"]["supplement"], 5)

    def test_targeted_status_reads_the_acting_actor(self):
        actor = self.actor(sturdiness=5, swiftness=5)
        target = net.make_actor("Vendor", sturdiness=5, swiftness=5)
        actor.sheet.statuses[StatusType.STAMINA].value = 1
        result = unified_formula.calculate_unified_result(actor, SFactorType.SHADOW, serendipity_override=0,
                                                          target_actor=target, targeted_status=StatusType.STAMINA)
        self.assertEqual(result["negative_components"]["status_modifier"], 2)

    def test_sympathy_as_targeted_status_uses_the_0_to_5_table(self):
        # CURRENT BEHAVIOUR, suspected bug: sympathy runs -5..+5 but goes through the
        # 0..5 status table, so "no relationship" and any hostile value all give the
        # maximum +3 penalty, and only friends get anything better.
        actor = self.actor(sociability=5)
        target = net.make_actor("Vendor")

        def status_modifier():
            return unified_formula.calculate_unified_result(
                actor, SFactorType.SOCIABILITY, serendipity_override=0, target_actor=target,
                targeted_status=StatusType.SYMPATHY, shift_polarity="Additive",
            )["negative_components"]["status_modifier"]

        self.assertEqual(status_modifier(), 3)  # no relationship yet
        with net.quiet():
            actor.sheet.update_sympathy("Vendor", -4)
        self.assertEqual(status_modifier(), 3)
        with net.quiet():
            actor.sheet.update_sympathy("Vendor", 9)  # clamps to +5
        self.assertEqual(status_modifier(), -2)


class SympathyModifierTests(net.SafetyNetCase):
    def test_polarity_rules(self):
        me = net.make_actor("Ines", user=True)
        friend = net.make_actor("Friend")
        stranger = net.make_actor("Stranger")
        with net.quiet():
            me.sheet.update_sympathy("Friend", 3)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, friend, "Additive"), -3)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, friend, "Subtractive"), 3)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, friend, " additive "), -3)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, friend, "Sideways"), 0)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, friend, None), 0)
            self.assertEqual(sympathy_utils.calculate_sympathy_modifier(me, stranger, "Additive"), 0)


class SuccessLadderTests(net.SafetyNetCase):
    def test_market_walk_theft_roll_is_reproduced(self):
        # Recorded walk, transcript lines 1286-1292: Shadow 4, no skill, serendipity 0,
        # stress 3 -> total 4, "EXTRAORDINARY".
        ines = net.make_actor("Ines Kalder, the Quiet Ledger", user=True, swiftness=3, sociability=2,
                              sturdiness=2, smarts=4, shadow=4)
        with mock.patch("random.randint", side_effect=[3, 4]):
            result = unified_formula.calculate_unified_result(ines, SFactorType.SHADOW, stress_level_override=3,
                                                              supplement_val=0)
        self.assertEqual(result["final_result"], 4)
        self.assertEqual(narrative_utils.get_success_level_narration(4), "with an EXTRAORDINARY success attempt")

    def test_narration_ladder(self):
        expected = {
            -2: "with a FAILED attempt", 0: "with a FAILED attempt", 1: "with a MINIMAL success attempt",
            2: "with a SUBPAR success attempt", 3: "with an AVERAGE success attempt",
            5: "with a SUPERB success attempt", 6: "with a CRITICAL success attempt",
            8: "with a CRITICAL + (2) success attempt",
        }
        for value, text in expected.items():
            self.assertEqual(narrative_utils.get_success_level_narration(value), text, value)
        self.assertEqual([narrative_utils.get_success_level_numeric(v) for v in (-3, 0, 1, 2, 3, 4, 5, 9)],
                         [1, 1, 1, 2, 3, 4, 5, 5])

    def test_zero_total_is_a_success_in_the_live_loop_but_narrated_failed(self):
        # CURRENT BEHAVIOUR, suspected bug: MAIN/redesigned_main.py (lines 15685, 16543)
        # treats total 0 as SUCCESS while the narration ladder calls 0 a FAILED attempt.
        self.assertEqual(net.live_source().count("success = success_total >= 0"), 2)
        self.assertEqual(narrative_utils.get_success_level_narration(0), "with a FAILED attempt")

    def test_endowment_descriptor_raises(self):
        # CURRENT BEHAVIOUR, suspected bug: N2N_Endowment_Level looks up the undefined
        # name super_descriptors.
        with self.assertRaises(NameError):
            narrative_utils.N2N_Endowment_Level(1)

    def test_serendipity_descriptors(self):
        self.assertEqual(narrative_utils.N2N_Serendipity_Level(-5), "Superb Reverse")
        self.assertEqual(narrative_utils.N2N_Serendipity_Level(0), "Null")
        self.assertEqual(narrative_utils.N2N_Serendipity_Level(5), "Superb")
        self.assertEqual(narrative_utils.get_serendipity_descriptor(None), "null")


class LiveExplorationScoringTests(net.SafetyNetCase):
    """ConductorAgent.handle_inquiry scores every exploration action in the live loop."""

    def handle(self, actor, utas_factors, die):
        from agents.conductor_agent import ConductorAgent
        conductor = ConductorAgent.__new__(ConductorAgent)
        conductor.interpreter_agent = SimpleNamespace(
            interpret_fallible_action=lambda user_input, proactor: {"utas_factors": utas_factors,
                                                                    "action_description": user_input})
        conductor.narrator = SimpleNamespace(narrative_loop=SimpleNamespace(
            process_turn=lambda turn_data, time_context=None: {}))
        conductor.scene_description = "a market street"
        conductor.tracker_agent = None
        inquiry = types.ModuleType("inquiry_system")
        inquiry.InquiryNarrativeGenerator = lambda narrator: SimpleNamespace(
            generate_narrative_response=lambda *args, **kwargs: "narration")
        with mock.patch.dict(sys.modules, {"inquiry_system": inquiry}), \
                mock.patch("random.randint", return_value=die) as roll:
            outcome = conductor.handle_inquiry("I try to talk the vendor into a better price.", actor, None)
        self.assertEqual(roll.call_args_list, [mock.call(1, 6)])
        return outcome["success_data"]

    def test_market_walk_flattery_score_is_reproduced(self):
        # Recorded walk, transcript lines 1223-1229: "S-Trait: Shadow (1) / Skill: none (0) /
        # Serendipity: 1 / Stress Level: 3 / Total Success: 3", for an actor with Shadow 4.
        # CURRENT BEHAVIOUR, suspected bug (three of them, all on this live path):
        #  - serendipity is one d6 (1..6), not the documented 2d6-7 (-5..+5);
        #  - the stress level gets +3 on top, so Average stress 3 becomes 6 -> 5 -> +2 penalty;
        #  - the displayed S-trait value falls back to 1 (SFactors is not subscriptable).
        ines = net.make_actor("Ines Kalder, the Quiet Ledger", user=True, swiftness=3, sociability=2,
                              sturdiness=2, smarts=4, shadow=4)
        data = self.handle(ines, {"s_trait_to_use": "Shadow", "stress_level": 3, "skill": {"name": "none"}}, die=1)
        self.assertEqual(data["total_score"], 3)  # 4 + 1 - 2
        self.assertEqual(data["success_level"], 3)
        self.assertEqual((data["s_trait_used"], data["s_trait_value"]), ("Shadow", 1))
        self.assertEqual((data["skill_used"], data["skill_value"]), ("none", 0))
        self.assertEqual((data["serendipity"], data["stress_level"]), (1, 3))

    def test_stress_zero_is_what_gives_a_neutral_modifier(self):
        ines = net.make_actor("Ines", user=True, shadow=4)
        data = self.handle(ines, {"s_trait_to_use": "Shadow", "stress_level": 0}, die=6)
        self.assertEqual(data["total_score"], 10)  # 4 + 6 - 0

    def test_missing_interpretation_defaults(self):
        ines = net.make_actor("Ines", user=True, smarts=4, shadow=2)
        data = self.handle(ines, {}, die=2)
        self.assertEqual(data["s_trait_used"], "Smarts")
        self.assertEqual(data["total_score"], 6)  # Smarts 4 + 2, stress 0+3 -> 0
        unknown = self.handle(ines, {"s_trait_to_use": "Luck"}, die=2)
        self.assertEqual(unknown["s_trait_type"], SFactorType.SHADOW)
        self.assertEqual(unknown["total_score"], 4)  # falls back to Shadow 2 + 2
        failed = self.handle(net.make_actor("Weak", shadow=0), {"s_trait_to_use": "Shadow", "stress_level": 5},
                             die=1)
        self.assertEqual((failed["total_score"], failed["success_level"]), (-1, -1))


class RuleOfThreeTests(net.SafetyNetCase):
    def classifier(self, *answers):
        with mock.patch.object(rule_of_3s, "create_role_client", return_value=net.FakeClient(*answers)):
            return rule_of_3s.RuleOf3Classifier()

    def test_keyword_fallback_when_the_model_fails(self):
        cases = {
            "I take a nap": RuleOf3Category.SLEEP,
            "I lie down on the cot": RuleOf3Category.SLEEP,
            "I attack the guard": RuleOf3Category.THREE_SECOND,
            "I quickly look around": RuleOf3Category.THREE_SECOND,
            "I walk to the market": RuleOf3Category.THREE_MINUTE,
            "I rest on the bench": RuleOf3Category.THREE_MINUTE,
        }
        classifier = self.classifier(*[RuntimeError("model down")] * len(cases))
        with net.quiet():
            for text, category in cases.items():
                self.assertEqual(classifier.classify_action(text), category, text)

    def test_model_answer_is_read_loosely(self):
        classifier = self.classifier("3_second", "SLEEP.", "anything else")
        self.assertEqual(classifier.classify_action("x"), RuleOf3Category.THREE_SECOND)
        self.assertEqual(classifier.classify_action("x"), RuleOf3Category.SLEEP)
        self.assertEqual(classifier.classify_action("x"), RuleOf3Category.THREE_MINUTE)

    def test_transitions(self):
        classifier = self.classifier()
        calm = RuleOf3Context(RuleOf3Category.THREE_MINUTE, "calm")
        fight = RuleOf3Context(RuleOf3Category.THREE_SECOND, "fight")
        self.assertEqual(classifier._detect_transition("i attack the guard", calm)[0], RuleOf3Category.THREE_SECOND)
        self.assertIsNone(classifier._detect_transition("i attack the guard", fight))
        self.assertEqual(classifier._detect_transition("i flee", fight)[0], RuleOf3Category.THREE_MINUTE)
        manager = rule_of_3s.RuleOf3TransitionManager()
        first = manager.process_transition(None, RuleOf3Category.THREE_MINUTE, "start")
        self.assertEqual(first.description, "Scene established in 3_minute Rule of 3's timeframe")
        second = manager.process_transition(first, RuleOf3Category.THREE_SECOND, "ambush")
        self.assertEqual(second.previous_category, RuleOf3Category.THREE_MINUTE)
        self.assertEqual(len(manager.get_transition_narrative_cues(second)), 3)

    def test_sleep_has_no_display_name_or_guidance(self):
        # CURRENT BEHAVIOUR, suspected bug: SLEEP is a category but the display-name,
        # description and guidance tables only know 3-second and 3-minute.
        self.assertEqual(rule_of_3s.get_rule_of_3s_display_name(RuleOf3Category.THREE_MINUTE), "3-Minute (Real-Time)")
        with self.assertRaises(KeyError):
            rule_of_3s.get_rule_of_3s_display_name(RuleOf3Category.SLEEP)
        with self.assertRaises(KeyError):
            self.classifier().get_narrative_guidance(RuleOf3Category.SLEEP)


if __name__ == "__main__":
    unittest.main()

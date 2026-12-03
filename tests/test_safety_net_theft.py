"""Safety net: theft detection (card #20, area 2).

The live theft path has three layers, each pinned here:
- detection: InterpreterAgent.detect_monetary_exchange (agents/interpreter_agent.py)
  turns the model's answer into a "Theft" transaction (call #109 of the pre-#369
  walk, commit 2673674, frozen in tests/fixtures/safety_net/frozen_walk_answers.json);
- consequences: EnhancedMonetaryProcessor.process_enhanced_transaction
  (enhanced_monetary_system.py) moves items, money and sympathy;
- witnesses: ExchangeSystem.process_witness_reactions (exchange_system.py) calls
  an exchange that shifted SUPPLY a "theft" and WitnessReactionSystem decides
  how bystanders react.
Offline; the model answer comes from the frozen pre-#369 answers or FakeClient.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
"""
import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

from actor_sheet import StatusType  # noqa: E402
from agents.interpreter_agent import InterpreterAgent  # noqa: E402
from enhanced_monetary_system import EnhancedMonetaryProcessor  # noqa: E402
from exchange_system import ExchangeSystem  # noqa: E402
from witness_reaction_system import WitnessReactionSystem  # noqa: E402

WALK_THEFT_INPUT = "I quietly try to slip a small item off the vendor's table while they are distracted."
THIEF = "Ines Kalder, the Quiet Ledger"
VENDOR = "Adaeze the Tray-Tender"


def money(actor):
    return actor.sheet.statuses[StatusType.SUPPLY].money_amount


class TheftCase(net.SafetyNetCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch("persistent_context_manager.get_context_manager", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)
        self.thief = net.make_actor(THIEF, user=True, swiftness=3, sociability=2, sturdiness=2, smarts=4, shadow=4)
        self.vendor = net.make_actor(VENDOR)


class DetectionTests(TheftCase):
    def interpreter(self, *answers):
        agent = InterpreterAgent.__new__(InterpreterAgent)
        agent.client = net.FakeClient(*answers)
        agent.model = net.oc.AI_MODEL
        agent.response_cache = {}
        agent.cache_hits = agent.cache_misses = 0
        agent.logger = mock.Mock()
        return agent

    def test_recorded_walk_theft_is_detected(self):
        """The answer is frozen from the pre-#369 walk (commit 2673674); move it back to the
        live recording (net.recorded_answer) when a recording reaches this step again."""
        answer = net.frozen_answer("agents/interpreter_agent.py", "<lambda>",
                                   "Monetary Exchange Detector", WALK_THEFT_INPUT)
        agent = self.interpreter(answer)
        with net.quiet():
            result = agent.detect_monetary_exchange(WALK_THEFT_INPUT, self.thief, "a vendor's tarp stall")
        self.assertTrue(result["transaction_detected"])
        self.assertEqual(result["transaction_type"], "Theft")
        self.assertEqual((result["amount"], result["creates_item"], result["item_name"]), (0, True, "Protein Cake"))
        self.assertEqual(len(agent.client.requests), 1)
        self.assertIn(WALK_THEFT_INPUT, agent.client.prompt())
        self.assertIn("Current Money: $5000.00", agent.client.prompt())

    def test_answer_missing_required_fields_means_no_transaction(self):
        agent = self.interpreter('{"transaction_detected": true, "transaction_type": "Theft"}')
        with net.quiet():
            result = agent.detect_monetary_exchange(WALK_THEFT_INPUT, self.thief, "a stall")
        self.assertFalse(result["transaction_detected"])
        self.assertEqual(result["transaction_type"], "None")
        self.assertEqual(len(agent.client.requests), 1)

    def test_fallible_action_fallback_is_missing(self):
        # CURRENT BEHAVIOUR, suspected bug: interpret_fallible_action falls back to
        # self._create_fallback_interpretation, which does not exist. The pre-#369 walk
        # (commit 2673674) hit it on the theft attempt (transcript lines 1282-1284).
        self.assertIn("self._create_fallback_interpretation(", inspect.getsource(InterpreterAgent.interpret_fallible_action))
        self.assertFalse(hasattr(InterpreterAgent, "_create_fallback_interpretation"))


class ConsequenceTests(TheftCase):
    def process(self, data, success):
        with net.quiet():
            return EnhancedMonetaryProcessor().process_enhanced_transaction(data, self.thief, self.vendor, success)

    def test_recorded_item_theft_puts_the_item_in_the_inventory(self):
        """The answer is frozen from the pre-#369 walk (commit 2673674); move it back to the
        live recording (net.recorded_answer) when a recording reaches this step again."""
        answer = net.frozen_answer("agents/interpreter_agent.py", "<lambda>",
                                   "Monetary Exchange Detector", WALK_THEFT_INPUT)
        import json
        data = json.loads(answer["content"])
        can_proceed, narrative, consequences = self.process(data, success=True)
        self.assertTrue(can_proceed)
        self.assertEqual(consequences["item_added"], "Protein Cake")
        self.assertEqual(self.thief.sheet.inventory[-1].name, "Protein Cake")
        self.assertEqual(narrative, f"You successfully steal {data['item_or_service']} from {VENDOR}...")
        self.assertEqual((money(self.thief), money(self.vendor)), (5000, 5000))
        self.assertEqual(consequences["sympathy_shift"], 0)

    def money_theft(self, amount):
        return {"transaction_detected": True, "transaction_type": "Theft", "amount": amount,
                "item_or_service": "coins from the till", "explicit_intent": True, "payment_amount": amount,
                "creates_item": False, "item_name": "", "removes_item": ""}

    def test_successful_money_theft(self):
        # CURRENT BEHAVIOUR, suspected bug: the thief gains the money but the victim
        # loses nothing (only Purchase/Bribe/Service move money between actors).
        _, narrative, _ = self.process(self.money_theft(40), success=True)
        self.assertEqual(narrative, f"You successfully steal $40.00 from {VENDOR}...")
        self.assertEqual((money(self.thief), money(self.vendor)), (5040, 5000))

    def test_caught_money_theft(self):
        # CURRENT BEHAVIOUR, suspected bugs: a failed theft still pays the thief, and the
        # "caught stealing" -3 lowers the thief's sympathy for the victim, not the
        # victim's sympathy for the thief.
        can_proceed, narrative, consequences = self.process(self.money_theft(40), success=False)
        self.assertTrue(can_proceed)
        self.assertEqual(narrative, f"You fail to steal from {VENDOR}...")
        self.assertEqual((money(self.thief), money(self.vendor)), (5040, 5000))
        self.assertEqual(consequences["sympathy_shift"], -3)
        self.assertEqual(consequences["social_impact"], "caught stealing, relationship severely damaged")
        self.assertEqual(self.thief.sheet.get_sympathy(VENDOR), -3)
        self.assertEqual(self.vendor.sheet.get_sympathy(THIEF), 0)


class WitnessTests(TheftCase):
    def setUp(self):
        super().setUp()
        self.witness = net.make_actor("Porter")
        self.exchange = ExchangeSystem.__new__(ExchangeSystem)
        self.exchange.proactor = self.thief
        self.exchange.reactor = self.vendor

    def react(self, status, shift, winner="proactor"):
        result = {"winner": winner, "status_shifted": status, "final_shift_amount": shift}
        with net.quiet() as out:
            reactions = self.exchange.process_witness_reactions([self.witness], "a market row", result)
        self.assertEqual(len(reactions), 1)
        self.output = out.getvalue()
        return reactions[0]

    def sympathy(self, name):
        return self.witness.sheet.get_sympathy(name)

    def test_supply_shift_is_a_theft_and_a_stranger_looks_away(self):
        reaction = self.react("SUPPLY", -2)
        self.assertEqual(reaction["event_type"], "theft")
        self.assertEqual(reaction["reaction_type"], "pretend_not_notice")
        self.assertEqual(reaction["sympathy_shifts"], {"perpetrator": 0, "victim": 0})
        self.assertEqual(reaction["behavioral_change"], "cautious")
        # CURRENT BEHAVIOUR, suspected bug: the reactions are printed here and then
        # printed again by the live loop (MAIN/redesigned_main.py lines 18580, 20975).
        self.assertEqual(self.output.count("WITNESS REACTIONS"), 1)
        self.assertEqual(net.live_source().count("_witness_system.display_witness_reactions(witness_reactions)"), 2)

    def test_friend_of_the_victim_warns_them(self):
        with net.quiet():
            self.witness.sheet.update_sympathy(VENDOR, 3)
        reaction = self.react("SUPPLY", -1)
        self.assertEqual(reaction["reaction_type"], "alert_victim")
        self.assertEqual((self.sympathy(THIEF), self.sympathy(VENDOR)), (-1, 4))

    def test_enemy_of_the_thief_calls_the_authorities(self):
        with net.quiet():
            self.witness.sheet.update_sympathy(THIEF, -2)
        reaction = self.react("SUPPLY", -1)
        self.assertEqual(reaction["reaction_type"], "call_authorities")
        self.assertEqual(reaction["behavioral_change"], "alert_others")
        self.assertEqual((self.sympathy(THIEF), self.sympathy(VENDOR)), (-3, 1))

    def test_when_the_reactor_wins_the_labels_and_the_shifts_disagree(self):
        # CURRENT BEHAVIOUR, suspected bug: with the reactor winning, the event names the
        # reactor as perpetrator and the proactor as victim, but the sympathy shifts are
        # still applied as if the proactor were the perpetrator. A friend of the thief
        # "warns" the thief and then likes the thief less.
        with net.quiet():
            self.witness.sheet.update_sympathy(THIEF, 3)
        reaction = self.react("SUPPLY", -1, winner="reactor")
        self.assertEqual(reaction["reaction_type"], "alert_victim")
        self.assertEqual((self.sympathy(THIEF), self.sympathy(VENDOR)), (2, 1))

    def test_event_type_boundaries(self):
        self.assertEqual(self.react("STAMINA", -3)["event_type"], "murder")
        self.assertEqual(self.react("STAMINA", -2)["event_type"], "violence")
        self.assertEqual(self.react("SPIRIT", -2)["event_type"], "threat")
        self.assertEqual(self.react("SPIRIT", -1)["event_type"], "violence")
        self.assertEqual(self.react("SUPPLY", 0)["event_type"], "theft")

    def test_no_witnesses_no_reactions(self):
        self.assertEqual(self.exchange.process_witness_reactions([], "x", {"status_shifted": "SUPPLY"}), [])

    def test_witnessing_at_severity_zero_raises_spirit(self):
        # CURRENT BEHAVIOUR, suspected bug: -min(severity - 1, 2) is +1 at severity 0.
        system = WitnessReactionSystem()
        self.assertEqual(system._calculate_status_effects("shocked_watching", 0), {"spirit": 1, "stamina": 0})
        self.assertEqual(system._calculate_status_effects("shocked_watching", 3), {"spirit": -2, "stamina": 0})
        self.assertEqual(system._calculate_status_effects("pretend_not_notice", 5), {"spirit": 0, "stamina": 0})


if __name__ == "__main__":
    unittest.main()

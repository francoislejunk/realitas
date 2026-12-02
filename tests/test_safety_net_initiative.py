"""Safety net: the initiative maths (card #20, area 4b).

Protects initiative_system (roll_serendipity, calculate_actor_initiative,
roll_location_initiative, LocationInitiativeTracker) and checks it against its
documented intent in "UTAS OBJECTIVE.md" lines 402-406:

    Initiative Score = Swiftness + Serendipity Roll
    Tie-breakers: higher base Swiftness first, then a coin toss.

InterpreterAgent.roll_for_initiative is pinned alongside, because it is the one
implementation that follows that intent. Offline; dice patched.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
"""
import itertools
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

import initiative_system  # noqa: E402
from actor_sheet import StatusType  # noqa: E402
from initiative_system import LocationInitiativeTracker  # noqa: E402


class SerendipityTests(net.SafetyNetCase):
    def test_every_2d6_total_maps_to_total_minus_7(self):
        for die1, die2 in itertools.product(range(1, 7), repeat=2):
            with mock.patch("random.randint", side_effect=[die1, die2]):
                value, detail = initiative_system.roll_serendipity()
            total = die1 + die2
            self.assertEqual(value, total - 7)
            self.assertEqual(detail, f"2d6({die1}+{die2}={total})→{total - 7:+d}")
        self.assertEqual(initiative_system.UTAS_SERENDIPITY_TABLE, {t: t - 7 for t in range(2, 13)})


class ActorInitiativeTests(net.SafetyNetCase):
    def test_current_formula_and_its_gap_from_the_documented_one(self):
        # CURRENT BEHAVIOUR, suspected bug: the documented score is Swiftness +
        # Serendipity; the code also adds (Stamina + Spirit) // 2. That is a raw average
        # (higher status = earlier turn), not the UTAS status-modifier table.
        ines = net.make_actor("Ines", user=True, swiftness=3, sturdiness=3, sociability=4, smarts=3)
        with mock.patch("random.randint", side_effect=[4, 5]):
            total, breakdown = initiative_system.calculate_actor_initiative(ines)
        self.assertEqual(breakdown, {
            "swiftness": 3, "status_modifier": 3, "stamina": 3, "spirit": 4, "serendipity": 2,
            "serendipity_detail": "2d6(4+5=9)→+2", "total": 8,
        })
        documented = breakdown["swiftness"] + breakdown["serendipity"]
        self.assertEqual(total - documented, (breakdown["stamina"] + breakdown["spirit"]) // 2)

    def test_status_drops_lower_initiative(self):
        ines = net.make_actor("Ines", user=True, swiftness=3, sturdiness=3, sociability=3, smarts=3)
        ines.sheet.statuses[StatusType.STAMINA].value = 0
        ines.sheet.statuses[StatusType.SPIRIT].value = 1
        with mock.patch("random.randint", side_effect=[3, 4]):
            total, breakdown = initiative_system.calculate_actor_initiative(ines)
        self.assertEqual((breakdown["status_modifier"], total), (0, 3))


class TurnOrderTests(net.SafetyNetCase):
    def tied_pair(self):
        # Same totals; the NPC has the higher base Swiftness.
        ua = net.make_actor("Ines", user=True, swiftness=2, sturdiness=4, sociability=4, smarts=3)
        npc = net.make_actor("Porter", swiftness=3, sturdiness=3, sociability=3, smarts=3)
        return ua, npc

    def test_ties_ignore_the_swiftness_tie_breaker(self):
        # CURRENT BEHAVIOUR, suspected bug: ties keep list order (the user actor first),
        # though the documented tie-breaker puts the higher Swiftness first.
        ua, npc = self.tied_pair()
        with mock.patch("random.randint", return_value=3), net.quiet():
            order = initiative_system.roll_location_initiative(ua, [npc])
            tracked = LocationInitiativeTracker().set_location_initiative("Market", ua, [npc])
        self.assertEqual(order, [("Ines", 5), ("Porter", 5)])
        self.assertEqual([entry["name"] for entry in tracked], ["Ines", "Porter"])

    def test_higher_score_goes_first(self):
        ua, npc = self.tied_pair()
        with mock.patch("random.randint", side_effect=[1, 1, 6, 6]), net.quiet():
            order = initiative_system.roll_location_initiative(ua, [npc])
        self.assertEqual(order, [("Porter", 11), ("Ines", 1)])

    def test_alone_at_a_location(self):
        # CURRENT BEHAVIOUR, suspected bug: the two entry points disagree when no NPC is
        # present - one returns nothing, the other puts the user actor first with 100.
        ua, _ = self.tied_pair()
        self.assertEqual(initiative_system.roll_location_initiative(ua, []), [])
        tracked = LocationInitiativeTracker().set_location_initiative("Market", ua, [])
        self.assertEqual([(e["name"], e["score"], e["is_user"]) for e in tracked], [("Ines", 100, True)])

    def test_npc_missing_a_status(self):
        # CURRENT BEHAVIOUR, suspected bug: roll_location_initiative gives such an NPC a
        # default of 5; the tracker the live loop uses raises KeyError instead.
        ua, npc = self.tied_pair()
        del npc.sheet.statuses[StatusType.STAMINA]
        with mock.patch("random.randint", return_value=3), net.quiet():
            order = initiative_system.roll_location_initiative(ua, [npc])
            self.assertIn(("Porter", 5), order)
            with self.assertRaises(KeyError):
                LocationInitiativeTracker().set_location_initiative("Market", ua, [npc])

    def test_arrivals_and_departures_keep_the_user_position(self):
        ua = net.make_actor("Ines", user=True)
        p1, p2, p3 = (net.make_actor(name) for name in ("P1", "P2", "P3"))
        scores = {"Ines": 5, "P1": 7, "P2": 9, "P3": 1}
        tracker = LocationInitiativeTracker()
        with mock.patch.object(initiative_system, "calculate_actor_initiative",
                               side_effect=lambda actor: (scores[actor.sheet.name], {})), net.quiet():
            tracker.add_actor(p1)  # nothing rolled yet: ignored
            self.assertFalse(tracker.has_initiative())
            tracker.set_location_initiative("Market", ua, [p1])
            self.assertEqual(tracker.ua_position, 1)
            tracker.add_actor(p2)
            tracker.add_actor(p3)
            self.assertEqual([e["name"] for e in tracker.get_turn_order()], ["P2", "P1", "Ines", "P3"])
            self.assertEqual(tracker.ua_position, 2)
            tracker.remove_actor("P1")
        self.assertEqual(tracker.ua_position, 1)
        self.assertEqual([e["name"] for e in tracker.get_pre_ua_actors()], ["P2"])
        self.assertEqual([e["name"] for e in tracker.get_post_ua_actors()], ["P3"])
        tracker.clear()
        self.assertEqual((tracker.current_location, tracker.get_turn_order(), tracker.ua_position), (None, [], 0))

    def test_display(self):
        text = initiative_system.get_initiative_order_display([("Ines", 5), ("Porter", 3)], "Ines")
        self.assertEqual(text, "Turn Order:\n  → 1. Ines (Initiative: 5)\n    2. Porter (Initiative: 3)")

    def test_live_loop_calls_a_missing_method(self):
        # CURRENT BEHAVIOUR, suspected bug: MAIN/redesigned_main.py line 10114 calls
        # has_location_initiative (which does not exist) and then a 2-argument
        # set_location_initiative, inside a bare "except Exception: pass", so pruning
        # departed NPCs from the stored turn order never takes effect.
        source = net.live_source()
        self.assertIn("if init_tracker.has_location_initiative(current_loc):", source)
        self.assertIn("init_tracker.set_location_initiative(current_loc, roam_turn_order)", source)
        self.assertFalse(hasattr(LocationInitiativeTracker, "has_location_initiative"))
        with self.assertRaises(TypeError):
            LocationInitiativeTracker().set_location_initiative("Market", [])


class InterpreterInitiativeTests(net.SafetyNetCase):
    """agents/interpreter_agent.py InterpreterAgent.roll_for_initiative follows the documented rule."""

    def roll(self, actor1, actor2, dice, choice=None):
        from agents.interpreter_agent import InterpreterAgent
        agent = InterpreterAgent.__new__(InterpreterAgent)
        agent.logger = mock.Mock()
        with mock.patch("random.randint", side_effect=dice), \
                mock.patch("random.choice", return_value=choice), net.quiet() as out:
            result = agent.roll_for_initiative(actor1, actor2)
        return result, out.getvalue()

    def test_documented_formula_and_tie_breakers(self):
        slow = net.make_actor("Slow", swiftness=2)
        quick = net.make_actor("Quick", swiftness=3)
        twin = net.make_actor("Twin", swiftness=3)
        # CURRENT BEHAVIOUR, suspected bug: the method has no return statement, so it
        # returns None despite its Tuple[Actor, Actor] annotation; only the printout
        # says who won.
        result, out = self.roll(slow, quick, [3, 4, 3, 4])
        self.assertIsNone(result)
        self.assertIn("Slow: Swiftness(2) + Serendipity(0) = ", out)
        self.assertNotIn("tie", out)
        _, out = self.roll(slow, quick, [4, 4, 3, 4])  # 2+1 = 3+0
        self.assertIn("Quick wins due to higher Swiftness (3 > 2).", out)
        _, out = self.roll(quick, twin, [3, 4, 3, 4], choice=twin)
        self.assertIn("Twin wins the coin toss.", out)


if __name__ == "__main__":
    unittest.main()

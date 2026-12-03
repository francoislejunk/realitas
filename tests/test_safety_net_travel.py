"""Safety net: travel between locations (card #20, area 1).

Protects the live travel code in MAIN/redesigned_main.py (calculate_travel_time,
_detect_location_move, TravelChunkingState and the "<= 3 minutes moves at once"
rule), location_distance_tracker.LocationDistanceTracker and the keyword
fallback / chunking in journey_chunking_system. Offline; model answers come
from FakeClient or the recorded market walk.

    python3 -m pytest -p no:cacheprovider -q tests/test_safety_net_*.py
"""
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402

import journey_chunking_system  # noqa: E402
from journey_chunking_system import JourneyType  # noqa: E402
from location_distance_tracker import LocationDistanceTracker, LocationType, TravelMethod  # noqa: E402

WALK_TRAVEL_INPUT = "I leave the safehouse and walk to the busiest market street nearby, where people are trading."
WALK_THEFT_INPUT = "I quietly try to slip a small item off the vendor's table while they are distracted."


class FakeContextManager:
    def __init__(self):
        self.context = SimpleNamespace(active_journey=None, previous_location="")
        self.saves = 0

    def _save(self):
        self.saves += 1


def no_spatial_manager():
    module = types.ModuleType("spatial_context_system")

    def get_spatial_manager():
        raise RuntimeError("no spatial manager in the safety net")

    module.get_spatial_manager = get_spatial_manager
    return mock.patch.dict(sys.modules, {"spatial_context_system": module})


class LiveTravelCase(net.SafetyNetCase):
    def setUp(self):
        super().setUp()
        self.live, self.namespace = net.live_definitions(
            "TravelChunkingState", "calculate_travel_time", "_detect_location_move")
        self.tracker = LocationDistanceTracker(storage_dir=str(self.scratch / "world_map"))
        self.namespace["get_location_tracker"] = lambda *args, **kwargs: self.tracker
        patch = mock.patch("persistent_context_manager.get_context_manager", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)


class TravelTimeTests(LiveTravelCase):
    def travel_time(self, *answers, origin="Maintenance gallery", destination="Busiest market street"):
        fake = self.model_client(net.FakeClient(*answers))
        with net.quiet():
            minutes = self.live.calculate_travel_time(origin, destination)
        return minutes, fake

    def test_recorded_walk_travel_time_is_used(self):
        # Recorded walk, transcript line 610: "[TRAVEL TIME] Rented Office → Busiest
        # Market Street: 12 minutes (...)".
        answer = net.recorded_answer("MAIN/redesigned_main.py", "calculate_travel_time",
                                     "**ORIGIN:** Rented Office", "**DESTINATION:** Busiest Market Street")
        minutes, fake = self.travel_time(answer, origin="Rented Office", destination="Busiest Market Street")
        self.assertEqual(minutes, 12)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(fake.requests[0]["model"], net.oc.AI_MODEL)
        self.assertIn("**ORIGIN:** Rented Office", fake.prompt())

    def test_thinking_alone_is_never_the_answer(self):
        # Card #390: an answer with empty content and only reasoning text (finish_reason
        # "length") is retried, never used; after the last retry the 3-minute fallback is used.
        answer = {"content": "", "reasoning_content": "We need answer JSON only. Need estimate walking time."}
        minutes, fake = self.travel_time(*[answer] * 5)
        self.assertEqual(minutes, 3)
        self.assertEqual(len(fake.requests), 5)  # RetryConfig.MAX_RETRIES empty answers, then the fallback

    def test_model_minutes_are_used_and_floored_at_zero(self):
        self.assertEqual(self.travel_time('{"minutes": 12, "reasoning": "across the district"}')[0], 12)
        self.assertEqual(self.travel_time('{"minutes": -4, "reasoning": "?"}')[0], 0)

    def test_minutes_as_text_raise(self):
        # CURRENT BEHAVIOUR, suspected bug: a quoted number crashes max(0, "5").
        with self.assertRaises(TypeError):
            self.travel_time('{"minutes": "5"}')

    def test_known_route_needs_no_model(self):
        with net.quiet():
            self.tracker.record_travel("Maintenance gallery", "Busiest market street", 7)
            minutes = self.live.calculate_travel_time("Maintenance gallery", "Busiest market street")
        self.assertEqual(minutes, 7)  # create_client would have failed the test

    def test_previous_location_match_is_a_substring_match(self):
        # CURRENT BEHAVIOUR, suspected bug: any destination whose name contains the
        # previous location's name (or vice versa) is an instant 0-minute "return".
        manager = SimpleNamespace(context=SimpleNamespace(previous_location="Market"))
        with mock.patch("persistent_context_manager.get_context_manager", return_value=manager), net.quiet():
            self.assertEqual(self.live.calculate_travel_time("Pier", "Busiest Market Street"), 0)


class LocationMoveTests(LiveTravelCase):
    def test_recorded_walk_move_is_detected(self):
        answer = net.recorded_answer("MAIN/redesigned_main.py", "_detect_location_move",
                                     "**CURRENT LOCATION:** Rented Office", f"**USER INPUT:** {WALK_TRAVEL_INPUT}")
        fake = self.model_client(net.FakeClient(answer))
        with net.quiet():
            label = self.live._detect_location_move(WALK_TRAVEL_INPUT, "", spatial_manager=None)
        self.assertEqual(label, "Busiest Market Street")
        self.assertIn(WALK_TRAVEL_INPUT, fake.prompt())

    def test_in_room_object_is_not_a_move(self):
        # Pre-#369 recorded walk (commit 2673674), transcript line 1281: "Target contains
        # 'table' - treating as within-room movement". No model is asked; if 'table' left
        # the in-room list (MAIN/redesigned_main.py, _detect_location_move) the model would be asked.
        dimensions = SimpleNamespace(location_name="Busiest Market Street", location_type="street", obstacles={})
        spatial = SimpleNamespace(get_current_context=lambda: SimpleNamespace(location_dimensions=dimensions))
        fake = self.model_client(net.FakeClient())
        with net.quiet() as out:
            self.assertIsNone(self.live._detect_location_move(WALK_THEFT_INPUT, "", spatial_manager=spatial))
        self.assertEqual(fake.requests, [])
        self.assertIn("[LOCATION] Target contains 'table' - treating as within-room movement", out.getvalue())

    def test_plain_true_false_answers(self):
        fake = self.model_client(net.FakeClient("false"))
        with net.quiet():
            self.assertIsNone(self.live._detect_location_move("I go to the pier", ""))
        self.assertEqual(len(fake.requests), 1)
        # CURRENT BEHAVIOUR, suspected bug: a bare "true" parses as JSON True, so the
        # plain-text fallback never runs; True.get(...) raises, is swallowed, and the
        # move is lost.
        fake = self.model_client(net.FakeClient("true"))
        with net.quiet():
            self.assertIsNone(self.live._detect_location_move("I go to the pier", ""))
        self.assertEqual(len(fake.requests), 1)

    def test_moves_of_3_minutes_or_less_are_instant_everywhere(self):
        # The live loop decides "instant move" versus "chunked journey" inline at
        # seven sites; all use the same threshold.
        self.assertEqual(net.live_source().count("if travel_minutes <= 3:"), 7)


class JourneyTests(LiveTravelCase):
    def journey(self):
        manager = FakeContextManager()
        return self.live.TravelChunkingState(manager), manager

    def test_ten_minute_journey_walks_three_segments(self):
        state, manager = self.journey()
        with no_spatial_manager(), net.quiet():
            segments = state.start_journey("North Pier", 10, origin="Market Street")
            journey = dict(state.get_progress())
            steps = [state.advance_segment() for _ in range(3)]
            after = state.advance_segment()
            traveling = state.is_traveling()
        self.assertEqual(segments, 3)
        self.assertEqual(journey["intermediate_locations"], ["North Side Street", "North Alley", "North Pier"])
        self.assertEqual((journey["direction"], journey["world_distance"], journey["is_outdoor"]), ("N", 500, True))
        self.assertEqual((journey["current_segment"], journey["current_location"]), (0, "Market Street"))
        self.assertEqual(steps, [(False, "North Side Street"), (False, "North Alley"), (True, "North Pier")])
        self.assertEqual(after, (False, None))
        self.assertFalse(traveling)
        self.assertEqual(manager.saves, 4)  # start + two progress saves + clear
        # CURRENT BEHAVIOUR, suspected bug: whole 3-minute segments only, so a
        # 10-minute journey is lived as 9 minutes.
        self.assertEqual(journey["total_segments"] * journey["segment_duration"], 9)

    def test_short_journey_is_one_segment_straight_to_the_destination(self):
        state, _ = self.journey()
        with no_spatial_manager(), net.quiet():
            self.assertEqual(state.start_journey("North Pier", 2, origin="Market Street"), 1)
            self.assertEqual(state.get_progress()["intermediate_locations"], ["North Pier"])
            self.assertEqual(state.advance_segment(), (True, "North Pier"))

    def test_indoor_route_uses_corridors(self):
        state, _ = self.journey()
        with no_spatial_manager(), net.quiet():
            state.start_journey("Server Room", 7, origin="Office Lobby")
            self.assertEqual(state.get_progress()["intermediate_locations"], ["Corridor", "Server Room"])

    def test_cancel_clears_the_journey(self):
        state, _ = self.journey()
        with no_spatial_manager(), net.quiet():
            state.start_journey("North Pier", 9, origin="Market Street")
            state.cancel_journey()
            self.assertIsNone(state.get_current_transitional_location())
            self.assertFalse(state.is_traveling())

    def test_direction_from_coordinates_and_names(self):
        state, _ = self.journey()
        cardinal = state._coords_to_cardinal
        self.assertEqual([cardinal(0, 1), cardinal(1, 0), cardinal(0, -1), cardinal(-1, 0), cardinal(1, 1)],
                         ["N", "E", "S", "W", "NE"])
        self.assertEqual(cardinal(0, 0), "")
        with no_spatial_manager():
            self.assertEqual(state._infer_cardinal_direction("A", "Uptown Bar"), "N")
            self.assertEqual(state._infer_cardinal_direction("A", "Downtown"), "S")
            self.assertEqual(state._infer_cardinal_direction("A", "East Gate"), "E")
            self.assertEqual(state._infer_cardinal_direction("A", "West Docks"), "W")
            hashed = state._infer_cardinal_direction("A", "Harbor")
            self.assertIn(hashed, ["N", "NE", "E", "SE", "S", "SW", "W", "NW"])
            self.assertEqual(state._infer_cardinal_direction("B", "Harbor"), hashed)


class DistanceTrackerTests(net.SafetyNetCase):
    def tracker(self):
        return LocationDistanceTracker(storage_dir=str(self.scratch / "world_map"))

    def test_recorded_routes_both_ways_any_case(self):
        tracker = self.tracker()
        with net.quiet():
            edge = tracker.record_travel("Market Street", "North Pier", 6.0)
        self.assertEqual((edge.distance_blocks, edge.travel_time_driving), (2.0, 1.0))
        self.assertEqual(tracker.get_travel_time("north pier", "MARKET STREET"), (6.0, True))
        self.assertEqual(tracker.get_travel_time("Market Street", "North Pier", TravelMethod.DRIVING), (1.0, True))
        self.assertEqual(tracker.get_travel_time("Market Street", "North Pier", TravelMethod.RUNNING), (3.0, True))
        self.assertEqual(tracker.get_distance_description("Market Street", "North Pier"),
                         "a few blocks away (about 6 minutes)")
        with net.quiet():
            reloaded = self.tracker()
        self.assertEqual(reloaded.get_travel_time("Market Street", "North Pier"), (6.0, True))

    def test_unknown_routes_are_estimated(self):
        tracker = self.tracker()
        with net.quiet():
            tracker.add_location("Tavern", LocationType.ENTERTAINMENT)
            tracker.add_location("Inn", LocationType.ENTERTAINMENT)
        # The code comment says "Default estimate: 10 minutes"; it is 3 blocks x 3 = 9.
        self.assertEqual(tracker.get_travel_time("Tavern", "Nowhere"), (9.0, False))
        self.assertEqual(tracker.get_travel_time("Tavern", "Inn"), (6.0, False))
        self.assertEqual(tracker.get_distance_description("Tavern", "Nowhere"),
                         "a few blocks away (estimated 9 minutes)")


class JourneyChunkingTests(net.SafetyNetCase):
    def system(self):
        with mock.patch.object(journey_chunking_system, "create_role_client", return_value=net.FakeClient()):
            return journey_chunking_system.JourneyChunkingSystem()

    def test_transport_detection_matches_inside_words(self):
        # CURRENT BEHAVIOUR, suspected bug: keywords match inside other words.
        system = self.system()
        self.assertEqual(system._detect_transportation_method(WALK_TRAVEL_INPUT, ""),
                         JourneyType.PUBLIC_TRANSIT)  # "bus" in "busiest"
        self.assertEqual(system._detect_transportation_method("I carefully walk to the pier", ""),
                         JourneyType.DRIVING)  # "car" in "carefully"
        self.assertEqual(system._detect_transportation_method("I walk to the pier", ""), JourneyType.WALKING)
        self.assertEqual(system._detect_transportation_method("I board the train", ""), JourneyType.TRAIN)

    def test_fallback_duration(self):
        system = self.system()
        self.assertEqual(system._fallback_estimate_duration(WALK_TRAVEL_INPUT), 3.0)  # "nearby" 5 x bus 0.6
        self.assertEqual(system._fallback_estimate_duration("I carefully walk to the pier"), 5.0)
        self.assertEqual(system._fallback_estimate_duration("I walk to the pier"), 10.0)
        self.assertEqual(system._fallback_estimate_duration("I swim across town"), 90.0)
        self.assertEqual(system._fallback_estimate_duration("I fly to the coast"), 3.0)  # floor of one chunk

    def test_only_travel_phrases_are_chunked(self):
        system = self.system()
        self.assertFalse(system.should_chunk_action("I look around the stall", ""))

    def test_chunks(self):
        system = self.system()

        def durations(minutes):
            return [c.duration_minutes for c in system.create_journey_chunks("x", "x", minutes, "Market", "Pier")]

        chunks = system.create_journey_chunks("x", "x", 10.0, "Market", "Pier")
        self.assertEqual([c.chunk_type for c in chunks], ["departure", "transit", "transit", "arrival"])
        self.assertEqual([c.progress_percentage for c in chunks], [25, 50, 75, 100])
        self.assertEqual(durations(10.0), [3.0, 3.0, 3.0, 1.0])
        # CURRENT BEHAVIOUR, suspected bug: always at least 2 chunks, so short journeys
        # get a 0-minute or negative last chunk.
        self.assertEqual(durations(3.0), [3.0, 0.0])
        self.assertEqual(durations(2.0), [3.0, -1.0])


if __name__ == "__main__":
    unittest.main()

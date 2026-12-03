"""Tests for the map-drawing prompt's rules (card #27 rework).

The LAYOUT_GENERATION prompt states one scale (the room's own metres, walls on
x = 0, x = W, y = 0, y = H), a clearance rule for furniture only, doors and
windows on the wall line, and examples that follow every rule for their own
stated size. No model is called: the prompt is built and read directly.

    python3 -m pytest -p no:cacheprovider -q tests/test_layout_prompt_rules.py
"""
import importlib
import json
import math
import os
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# Like tests/test_layout_answer_room.py: without openai these tests fail, unless REPLAY_ALLOW_SKIP=1.
ALLOW_SKIP = os.environ.get("REPLAY_ALLOW_SKIP") == "1"
TINY = 1e-6
WALL_RULE = "**DOORS AND WINDOWS sit ON a wall line**"
# Rule 4 names the items that sit on the wall line and the rules they are exempt from.
WALL_ITEMS = re.compile(r"If you (?:also )?list an? (\w+), (\w+) or (\w+) as an item")
EXEMPTION = re.compile(r"Door, gate and window items are exempt from the (.+?) rules\.")
WALL_FURNITURE_WORDS = ("desk", "bed", "shelf", "counter", "wardrobe")
EXAMPLE = re.compile(r"## EXAMPLE (\d+): (.+?) \(example (room|area) (\d+(?:\.\d+)?) x (\d+(?:\.\d+)?) m[^)]*\)"
                     r".*?```json\s*(.*?)\s*```", re.S)
OUTPUT = re.compile(r"\*\*OUTPUT FORMAT:\*\*.*?```json\s*(.*?)\s*```", re.S)


def _import_without_dotenv(load):
    """openrouter_config runs load_dotenv(override=True); keep a local .env out of the tests."""
    saved = dict(os.environ)
    try:
        return load()
    finally:
        os.environ.clear()
        os.environ.update(saved)


try:
    llg = _import_without_dotenv(lambda: importlib.import_module("llm_layout_generator"))
    MISSING = None
except ImportError as exc:
    MISSING = exc


def setUpModule():
    if MISSING is None:
        return
    if ALLOW_SKIP:
        raise unittest.SkipTest(f"{MISSING} and REPLAY_ALLOW_SKIP=1")
    raise AssertionError(f"{MISSING} in {sys.executable}: run the tests with the project virtualenv, "
                         "or set REPLAY_ALLOW_SKIP=1 to skip them")


def generator(width, height):
    """A layout generator for a space of this size, without a client: only the prompt is built."""
    gen = llg.LLMLayoutGenerator.__new__(llg.LLMLayoutGenerator)
    gen.width, gen.height, gen.use_vision, gen.reference_images = float(width), float(height), False, []
    return gen


def interior_prompt(width=10, height=12):
    return generator(width, height)._build_prompt("A cramped audit office with one terminal.", "Audit Office",
                                                  "interior", None)


def exterior_prompt(width=30, height=8):
    return generator(width, height)._build_prompt("A narrow alley with a dumpster.", "Back Alley", "exterior", None)


def rule_line(prompt, marker):
    """The one line of the prompt that holds this marker."""
    lines = [line for line in prompt.splitlines() if marker in line]
    if len(lines) != 1:
        raise AssertionError(f"{len(lines)} lines hold {marker!r}")
    return lines[0]


def wall_item_words(prompt):
    """The items rule 4 puts on the wall line, as the prompt names them."""
    (words,) = WALL_ITEMS.findall(rule_line(prompt, WALL_RULE))
    return words


def exempt_rules(prompt):
    """{rule name: rule number} for every rule that rule 4 exempts wall items from."""
    (names,) = EXEMPTION.findall(rule_line(prompt, WALL_RULE))
    return {name: number for name, number in re.findall(r"([\w-]+) \(rule (\d+)\)", names)}


def on_wall(item, words):
    text = f"{item.get('type', '')} {item.get('name', '')}".lower()
    return any(word in text for word in words)


def overlap(a, b):
    return (a["x"] < b["x"] + b["width"] - TINY and b["x"] < a["x"] + a["width"] - TINY
            and a["y"] < b["y"] + b["height"] - TINY and b["y"] < a["y"] + a["height"] - TINY)


def distance(point, item):
    px, py = point
    dx = max(item["x"] - px, 0.0, px - (item["x"] + item["width"]))
    dy = max(item["y"] - py, 0.0, py - (item["y"] + item["height"]))
    return math.hypot(dx, dy)


class RuleChecker:
    """Checks a layout against every measurable rule the prompt states for a space of this size.

    Wall items (the door, gate and window items named in the prompt's rule 4)
    are checked for the wall line, the size cap and overlap. They skip the
    clearance, against-a-wall and door-space checks, which the checker first
    confirms rule 4 exempts them from, and also the 0.6 m minimum and the
    inner-wall check, which hold for furniture inside the clearance only.
    """

    def __init__(self, test, data, width, height, exterior, label, prompt):
        self.test, self.data, self.width, self.height = test, data, float(width), float(height)
        self.exterior, self.label = exterior, label
        self.rules = llg.layout_rules(width, height)
        self.wall_words = wall_item_words(prompt)
        exempt = exempt_rules(prompt)
        skipped = {"clearance"} if exterior else {"clearance", "against-a-wall", "door-space"}
        test.assertLessEqual(skipped, set(exempt), f"{label}: rule 4 does not exempt wall items from {skipped}")
        if not exterior:
            test.assertIn("(furniture only; door, gate and window items are exempt)",
                          rule_line(prompt, f"{exempt['door-space']}. **DOOR SPACE"))

    def fail_unless(self, condition, message):
        self.test.assertTrue(condition, f"{self.label}: {message}")

    def inside(self, x, y, w=0.0, h=0.0):
        return -TINY <= x and x + w <= self.width + TINY and -TINY <= y and y + h <= self.height + TINY

    def check(self, count=None):
        self.test.assertEqual(set(self.data), {"rooms", "walls", "furniture"}, self.label)
        self.check_rooms()
        inner = self.check_walls()
        furniture = [item for item in self.data["furniture"] if not on_wall(item, self.wall_words)]
        self.check_on_wall_items()
        self.check_furniture(furniture, inner)
        items = self.data["furniture"]
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                self.fail_unless(not overlap(a, b), f"{a['name']} and {b['name']} overlap")
        if count is not None:
            low, high = count
            self.fail_unless(low <= len(furniture) <= high, f"{len(furniture)} pieces, not {low}-{high}")

    def check_rooms(self):
        rooms = self.data["rooms"]
        for room in rooms:
            self.test.assertEqual(set(room), {"id", "name", "x", "y", "width", "height"}, self.label)
            self.fail_unless(self.inside(room["x"], room["y"], room["width"], room["height"]), f"room {room['id']} outside")
        area = sum(room["width"] * room["height"] for room in rooms)
        self.fail_unless(abs(area - self.width * self.height) < TINY, "rooms do not cover the whole space")
        for i, a in enumerate(rooms):
            for b in rooms[i + 1:]:
                self.fail_unless(not overlap(a, b), f"rooms {a['id']} and {b['id']} overlap")

    def check_walls(self):
        rooms, inner = self.data["rooms"], []
        for wall in self.data["walls"]:
            (sx, sy), (ex, ey) = wall["start"], wall["end"]
            self.fail_unless(self.inside(sx, sy) and self.inside(ex, ey), f"wall {wall['id']} outside")
            self.fail_unless(sx == ex or sy == ey, f"wall {wall['id']} is not straight along x or y")
            outer = (sx == ex and sx in (0, self.width)) or (sy == ey and sy in (0, self.height))
            if not outer:
                self.fail_unless(not self.exterior, f"outdoor wall {wall['id']} is not on a wall line")
                if sx == ex:
                    shared = (any(abs(r["x"] + r["width"] - sx) < TINY for r in rooms)
                              and any(abs(r["x"] - sx) < TINY for r in rooms))
                else:
                    shared = (any(abs(r["y"] + r["height"] - sy) < TINY for r in rooms)
                              and any(abs(r["y"] - sy) < TINY for r in rooms))
                self.fail_unless(shared, f"inner wall {wall['id']} is not on an edge two rooms share")
                inner.append(wall)
            if wall.get("has_door"):
                self.fail_unless(0 <= wall["door_position"] <= 1, f"wall {wall['id']} door_position outside 0-1")
        return inner

    def doors(self):
        for wall in self.data["walls"]:
            if wall.get("has_door"):
                (sx, sy), (ex, ey), t = wall["start"], wall["end"], wall["door_position"]
                yield sx + (ex - sx) * t, sy + (ey - sy) * t

    def check_on_wall_items(self):
        for item in self.data["furniture"]:
            if not on_wall(item, self.wall_words):
                continue
            x, y, w, h = item["x"], item["y"], item["width"], item["height"]
            self.fail_unless(self.inside(x, y, w, h), f"{item['name']} outside the space")
            touches = (abs(x) < TINY or abs(x + w - self.width) < TINY
                       or abs(y) < TINY or abs(y + h - self.height) < TINY)
            self.fail_unless(touches, f"{item['name']} is not on a wall line")
            cap = self.rules["size_cap"]
            self.fail_unless(max(w, h) <= cap + TINY, f"{item['name']} is larger than the size cap {cap}")

    def check_furniture(self, furniture, inner):
        m, cap = self.rules["clearance"], self.rules["size_cap"]
        for item in furniture:
            name, x, y, w, h = item["name"], item["x"], item["y"], item["width"], item["height"]
            self.fail_unless(x >= m - TINY and x + w <= self.width - m + TINY
                             and y >= m - TINY and y + h <= self.height - m + TINY, f"{name} breaks the clearance")
            self.fail_unless(max(w, h) <= cap + TINY, f"{name} is larger than the size cap {cap}")
            self.fail_unless(min(w, h) >= 0.6 - TINY, f"{name} is smaller than 0.6 m")
            for wall in inner:
                (sx, sy), (ex, ey) = wall["start"], wall["end"]
                if sx == ex:
                    crosses = x < sx - TINY < x + w and y < max(sy, ey) and y + h > min(sy, ey)
                else:
                    crosses = y < sy - TINY < y + h and x < max(sx, ex) and x + w > min(sx, ex)
                self.fail_unless(not crosses, f"{name} crosses the inner wall {wall['id']}")
            if not self.exterior:
                for point in self.doors():
                    self.fail_unless(distance(point, item) >= self.rules["door_space"] - TINY,
                                     f"{name} is closer than {self.rules['door_space']} m to the door at {point}")
                if any(word in name.lower() for word in WALL_FURNITURE_WORDS):
                    band = self.rules["wall_band"]
                    near = (x <= m + band + TINY or x + w >= self.width - m - band - TINY
                            or y <= m + band + TINY or y + h >= self.height - m - band - TINY)
                    self.fail_unless(near, f"wall furniture {name} is not against a wall")


def examples(text):
    """(label, 'room' or 'area', width, height, layout) for every example in the text."""
    return [(f"example {number}: {name}", space, float(width), float(height), json.loads(body))
            for number, name, space, width, height, body in EXAMPLE.findall(text)]


class ScaleTests(unittest.TestCase):
    def test_walls_are_stated_with_the_rooms_own_numbers(self):
        for prompt, w, h in ((interior_prompt(10, 12), "10", "12"), (exterior_prompt(30, 8), "30", "8")):
            with self.subTest(size=(w, h)):
                self.assertIn(f"This space is {w} m wide (x) and {h} m deep (y).", prompt)
                self.assertIn(f"x = 0 (left), x = {w} (right), y = 0 (top) and y = {h} (bottom)", prompt)
                self.assertIn(f"**Size**: {w} m x {h} m", prompt)

    def test_the_coordinate_system_is_stated_once_in_metres(self):
        for prompt in (interior_prompt(), exterior_prompt()):
            self.assertEqual(prompt.count("## COORDINATES"), 1)
            self.assertEqual(prompt.lower().count("top-left corner;"), 1)
            self.assertNotIn("units", prompt)
            self.assertNotIn("250", prompt)
            self.assertNotIn("Y increases", prompt)

    def test_prompt_numbers_never_fight_the_parser(self):
        # _build_layout moves furniture to max(0.8, min(4.0, 10% of the shorter side)) and caps it at 25%.
        for size in ((10, 12), (4, 4), (7.3, 11.9), (30, 8), (250, 200), (300, 100), (12, 10), (20, 10)):
            with self.subTest(size=size):
                rules, short = llg.layout_rules(*size), max(1.0, min(size))
                parser_margin, parser_cap = max(0.8, min(4.0, short * 0.10)), max(1.0, short * 0.25)
                self.assertGreaterEqual(rules["clearance"], parser_margin - TINY)
                self.assertLess(rules["clearance"], parser_margin + 0.1)
                self.assertLessEqual(rules["size_cap"], parser_cap + TINY)


class ClearanceTests(unittest.TestCase):
    def test_the_clearance_rule_names_furniture_only(self):
        line = rule_line(interior_prompt(10, 12), "**CLEARANCE")
        self.assertIn("(furniture only)", line)
        self.assertIn("x >= 1, x + width <= 9, y >= 1, y + height <= 11", line)
        line = rule_line(exterior_prompt(30, 8), "**CLEARANCE")
        self.assertIn("(outdoor objects only)", line)
        self.assertIn("x >= 0.8, x + width <= 29.2, y >= 0.8, y + height <= 7.2", line)
        for prompt in (interior_prompt(), exterior_prompt()):
            self.assertNotIn("MARGIN", prompt.upper())
            self.assertNotIn("All coordinates must be within", prompt)

    def test_doors_and_windows_sit_on_the_wall_line(self):
        for prompt, w, h in ((interior_prompt(10, 12), "10", "12"), (exterior_prompt(30, 8), "30", "8")):
            with self.subTest(size=(w, h)):
                line = rule_line(prompt, WALL_RULE)
                self.assertIn(f"x = 0, x + width = {w}, y = 0 or y + height = {h}", line)
                self.assertEqual(wall_item_words(prompt), ("door", "gate", "window"))

    def test_door_and_window_items_are_exempt_from_the_furniture_rules(self):
        interior, exterior = interior_prompt(10, 12), exterior_prompt(30, 8)
        self.assertIn("Door, gate and window items are exempt from the clearance (rule 3), against-a-wall (rule 5) "
                      "and door-space (rule 6) rules.", rule_line(interior, WALL_RULE))
        self.assertIn("6. **DOOR SPACE (furniture only; door, gate and window items are exempt)**: Keep at least 2.2 m",
                      interior)
        self.assertIn("Door, gate and window items are exempt from the clearance (rule 3) and placement (rule 7) rules.",
                      rule_line(exterior, WALL_RULE))
        self.assertNotIn("**DOOR SPACE", exterior)  # outdoors there is no door-space rule to conflict with
        # Each exemption points at the rule it names.
        headers = {"clearance": "**CLEARANCE", "against-a-wall": "**AGAINST A WALL**", "door-space": "**DOOR SPACE",
                   "placement": "**OUTDOOR ELEMENT PLACEMENT"}
        for prompt in (interior, exterior):
            for name, number in exempt_rules(prompt).items():
                with self.subTest(rule=name):
                    self.assertTrue(rule_line(prompt, headers[name]).startswith(f"{number}. "))

    def test_a_listed_door_at_its_own_doorway_breaks_no_rule(self):
        layout = {
            "rooms": [{"id": "office", "name": "Office", "x": 0, "y": 0, "width": 10, "height": 12}],
            "walls": [{"id": "top_wall", "start": [0, 0], "end": [10, 0], "has_door": False},
                      {"id": "bottom_wall", "start": [0, 12], "end": [10, 12], "has_door": True, "door_position": 0.5},
                      {"id": "left_wall", "start": [0, 0], "end": [0, 12], "has_door": False},
                      {"id": "right_wall", "start": [10, 0], "end": [10, 12], "has_door": False}],
            "furniture": [{"name": "Steel Door", "x": 4.5, "y": 11.8, "width": 1, "height": 0.2, "type": "door"},
                          {"name": "Desk", "x": 1, "y": 1, "width": 2.4, "height": 1.2, "type": "furniture"}],
        }
        RuleChecker(self, layout, 10, 12, False, "listed door", interior_prompt(10, 12)).check()

    def test_mentioned_objects_come_first_when_space_runs_out(self):
        line = rule_line(interior_prompt(), "**INCLUDE ALL OBJECTS MENTIONED IN THE SCENE DESCRIPTION**")
        self.assertTrue(line.startswith("11. "))
        self.assertIn("If the mentioned objects cannot all fit under these rules, keep every mentioned object at the "
                      "smallest size in its range, never larger than the size cap in rule 7, and drop unmentioned ones.",
                      line)

    def test_in_small_rooms_mentioned_objects_still_obey_the_size_cap(self):
        # 4 x 4: cap 1 m, below the 1.2 m start of medium items; 8 x 6: cap 1.5 m, below the 2.0 m start of large ones.
        for width, height, cap in ((4, 4, "1"), (8, 6, "1.5")):
            with self.subTest(size=(width, height)):
                prompt = interior_prompt(width, height)
                self.assertEqual(llg._num(llg.layout_rules(width, height)["size_cap"]), cap)
                line = rule_line(prompt, "**INCLUDE ALL OBJECTS MENTIONED IN THE SCENE DESCRIPTION**")
                (number,) = re.findall(r"never larger than the size cap in rule (\d+)", line)
                sizes = rule_line(prompt, "**SIZES")
                self.assertTrue(sizes.startswith(f"{number}. **SIZES (meters)**"), sizes)
                self.assertIn(f"No item is wider or deeper than {cap} m", sizes)

    def test_interior_rules_use_the_rooms_numbers(self):
        prompt = interior_prompt(10, 12)
        self.assertIn("within 1.8 m of the clearance line: x <= 2.8, x + width >= 7.2, y <= 2.8 or y + height >= 9.2",
                      prompt)
        self.assertIn("no furniture closer than 2.2 m to the middle of a door", prompt)
        self.assertIn("No item is wider or deeper than 2.5 m", prompt)


class ExampleTests(unittest.TestCase):
    def test_every_example_follows_every_rule_for_its_own_size(self):
        found = examples(llg.LAYOUT_EXAMPLES) + examples(llg.EXTERIOR_LAYOUT_EXAMPLES)
        self.assertEqual(len(examples(llg.LAYOUT_EXAMPLES)), 2)
        self.assertEqual(len(examples(llg.EXTERIOR_LAYOUT_EXAMPLES)), 2)
        for label, space, width, height, data in found:
            with self.subTest(example=label):
                exterior = space == "area"
                prompt = exterior_prompt() if exterior else interior_prompt()
                RuleChecker(self, data, width, height, exterior, label, prompt).check(
                    count=(6, 12) if exterior else (6, 10))

    def test_examples_share_the_numbers_the_prompt_gives_for_them(self):
        expected = llg.layout_rules(*llg.EXAMPLE_ROOM)
        for _, _, width, height, _ in examples(llg.LAYOUT_EXAMPLES) + examples(llg.EXTERIOR_LAYOUT_EXAMPLES):
            self.assertEqual(llg.layout_rules(width, height), expected)
        self.assertIn("the clearance is 1 m, the wall band 1.8 m, the door space 2.2 m and the size cap 2.5 m",
                      interior_prompt())
        self.assertIn("the clearance is 1 m and the size cap 2.5 m", exterior_prompt())
        for prompt, space in ((interior_prompt(), "room"), (exterior_prompt(), "area")):
            self.assertIn(f"(example spaces, NOT your {space})", prompt)
            self.assertIn("never copy the examples' coordinates", prompt)

    def test_the_parser_keeps_every_example_piece_where_it_is(self):
        for label, space, width, height, data in examples(llg.LAYOUT_EXAMPLES) + examples(llg.EXTERIOR_LAYOUT_EXAMPLES):
            words = wall_item_words(exterior_prompt() if space == "area" else interior_prompt())
            layout = generator(width, height)._build_layout(data)
            for item, obstacle in zip(data["furniture"], layout.obstacles):
                if on_wall(item, words):
                    continue
                with self.subTest(example=label, item=item["name"]):
                    for field, value in (("x", obstacle.x), ("y", obstacle.y),
                                         ("width", obstacle.width), ("height", obstacle.height)):
                        self.assertAlmostEqual(value, item[field], places=6)

    def test_output_format_sample_follows_the_rules_for_the_real_room(self):
        for prompt, width, height, exterior in ((interior_prompt(10, 12), 10, 12, False),
                                                (exterior_prompt(30, 8), 30, 8, True),
                                                (interior_prompt(250, 200), 250, 200, False)):
            with self.subTest(size=(width, height)):
                (sample,) = OUTPUT.findall(prompt)
                RuleChecker(self, json.loads(sample), width, height, exterior, "output format", prompt).check()

    def test_reference_images_are_style_only(self):
        gen = generator(10, 12)
        text = gen._build_vision_content(interior_prompt())[-1]["text"]
        self.assertIn("They show style only: their scale and coordinates are not your room's", text)


if __name__ == "__main__":
    unittest.main()

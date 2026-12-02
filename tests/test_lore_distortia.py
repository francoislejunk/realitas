"""Lore rewrite for Distortia (card #369): nothing the system reads is lost.

WORLD_BUILDER/realitas_lore.py builds the 48-page lore store that the agents
search and paste into AI prompts. The quick Distortia rewrite replaces the text
of those pages; this file pins what must survive and what must be gone:

- every module-level name, entry slot (position, category, keys) and category
  recorded from bc92aee in tests/fixtures/lore_slots_bc92aee.json still exists;
- the three job lists parse, through the real parsers, to exactly the approved
  jobs; the goal libraries parse to ordinary goals; no EmpCog job or goal;
- no old-world (Echodrome, Dark Medieval) term or garbled swap word remains in
  the generated entries or in the two rewritten creator prompts;
- the Status and Endowments pages are byte-identical to bc92aee.

The job parsers used are VesselSelectionSystem._extract_allowed_occupations_from_text
and the inline parsers in CreatorAgent._generate_user_actor_profile and
_generate_nua_profile, driven through a stub lore store and an empty model
client. CreatorAgent.generate_mnua is not driven: at bc92aee it reads an
undefined cities_context before its prompt is built (a Step 2 bug), so the
MNUA page is checked through the UA and vessel parsers instead.

Offline: the lore store is built in a temporary folder; no model calls.

    python3 -m pytest -p no:cacheprovider -q tests/test_lore_distortia*.py
"""
import ast
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "safety_net"))
import safety_net_support as net  # noqa: E402  (offline set-up, stand-ins for missing openai/dotenv)

from WORLD_BUILDER import realitas_lore as lore  # noqa: E402
from WORLD_BUILDER.worldbuilding_rag import WorldbuildingCategory, WorldbuildingRAGSystem  # noqa: E402

REPO = net.REPO
FIXTURE = json.loads((REPO / "tests" / "fixtures" / "lore_slots_bc92aee.json").read_text(encoding="utf-8"))
LORE_FILE = REPO / "WORLD_BUILDER" / "realitas_lore.py"
CREATOR_FILE = REPO / "agents" / "creator_agent.py"
REWRITTEN_PROMPTS = ("_generate_user_actor_profile", "_get_next_scene_prompt")

UA_JOBS = [
    "Delivery Rider", "Night-Shift Nurse", "Freelance Journalist", "Bartender", "Paramedic",
    "Private Investigator", "Car Mechanic", "Junior Lawyer", "Line Cook", "Software Developer",
    "Secondary School Teacher", "Police Officer", "Estate Agent", "University Student",
]
NUA_JOBS = [
    "Market Vendor", "Shop Cashier", "Waiter", "Barista", "Bus Driver", "Taxi Driver", "Security Guard",
    "Cleaner", "Construction Worker", "Office Clerk", "Pharmacist", "Hairdresser", "Postal Worker",
    "Warehouse Worker", "Street Musician", "Retiree",
]
MNUA_JOBS = [
    "Local Business Owner", "City Councillor", "Police Detective", "Hospital Doctor", "Landlord",
    "Newspaper Editor", "Union Leader", "Bank Manager", "Nightclub Owner", "Crime Boss", "Parish Priest",
    "School Principal",
]
JOB_PAGES = {"OCCUPATIONS_UA": UA_JOBS, "OCCUPATIONS_NUA": NUA_JOBS, "OCCUPATIONS_MNUA": MNUA_JOBS}
CITIES = ["New York", "Los Angeles", "Chicago", "London", "Sydney"]

# Matched case-insensitively as whole words (a plural "s" is allowed), so "brick" is not BRIC.
OLD_WORLD_TERMS = [
    "Echodrome", "Yield Zone", "Global Yield", "Workforcetic", "Harmony Pillar", "Harmony Enforcer",
    "ARC Auditor", "BRIC", "Wasp Drone", "Echo-Walker", "Ghosts in the Cloud", "Dead-Hand", "Dampened",
    "Smoothness", "Vigil", "Ashwood", "Dark Medieval", "vampire", "vampiric", "Blood Extraction",
    "Purging Club", "Las Mercedes", "Tenderloin", "Caracas", "San Francisco",
]
# Pieces of the old automatic word swap; matched anywhere inside words.
GARBLED_FRAGMENTS = ["assasviolation", "buviolation", "violationess", "violationg", "occollective", "collectiveure"]
OLD_SKILL_NAMES = ["Blood Extraction", "Neuro-Suppression", "Biomechatronics", "Psychometric Analysis",
                   "Accord Law", "System Knowledge"]
# InterpreterAgent._extract_rag_lock_candidates refuses these unless the lore mentions them (substring match).
EVERYDAY_TECH = ["smartphone", "internet", "wifi", "drone"]
MAGIC_TRIGGERS = ["spell", "fireball", "teleport", "levitat", "mind read", "telepathy", "summon", "magic"]


def find_old_world(text):
    hits = []
    for term in OLD_WORLD_TERMS:
        if re.search(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?:s|es)?(?![a-z0-9])", text.lower()):
            hits.append(term)
    hits += [frag for frag in GARBLED_FRAGMENTS if frag in text.lower()]
    return hits


def entry_text(entry):
    return "\n".join([entry["title"], entry["content"], " ".join(entry["tags"])])


def method_source(path, name):
    source = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} not found in {path}")


@contextlib.contextmanager
def built_store():
    """The real lore store, built from create_lore_entries() in a temporary folder."""
    folder = Path(tempfile.mkdtemp(prefix="lore-distortia-"))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rag = lore.load_all_lore(rag_system=WorldbuildingRAGSystem(folder), clear_first=True)
        yield rag
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def vessel_parser():
    from vessel_selection_system import VesselSelectionSystem
    system = VesselSelectionSystem.__new__(VesselSelectionSystem)
    system.logger = mock.Mock()
    system.rag_system = None
    return system


class BaselineSlotsTests(unittest.TestCase):
    """Nothing recorded from bc92aee is lost."""

    @classmethod
    def setUpClass(cls):
        cls.entries = lore.create_lore_entries()

    def test_every_baseline_module_name_still_exists_and_is_not_empty(self):
        for name, kind in FIXTURE["module_names"].items():
            with self.subTest(name=name):
                self.assertTrue(hasattr(lore, name), f"{name} was removed from realitas_lore.py")
                value = getattr(lore, name)
                if kind == "str":
                    self.assertIsInstance(value, str)
                    self.assertTrue(value.strip(), f"{name} is empty")
                elif kind == "int":
                    self.assertIsInstance(value, int)
                elif kind == "function":
                    self.assertTrue(callable(value))

    def test_all_48_entries_keep_position_category_and_keys(self):
        self.assertEqual(len(self.entries), len(FIXTURE["entries"]))
        for entry, slot in zip(self.entries, FIXTURE["entries"]):
            with self.subTest(position=slot["position"]):
                self.assertEqual(entry["category"].value, slot["category"])
                self.assertEqual(sorted(entry), FIXTURE["entry_keys"])
                self.assertIsInstance(entry["title"], str)
                self.assertTrue(entry["title"].strip())
                self.assertTrue(entry["content"].strip())
                self.assertTrue(entry["tags"] and all(isinstance(t, str) and t.strip() for t in entry["tags"]))
                self.assertIsInstance(entry["importance"], int)

    def test_every_baseline_category_is_still_used(self):
        self.assertEqual(sorted({e["category"].value for e in self.entries}), FIXTURE["categories"])

    def test_titles_are_unique_per_category_so_the_store_keeps_all_48(self):
        # The store merges documents with the same (category, title).
        with built_store() as rag:
            self.assertEqual(len(rag.documents), 48)

    def test_status_and_endowments_pages_are_byte_identical(self):
        for name, text in FIXTURE["byte_identical"].items():
            with self.subTest(name=name):
                self.assertEqual(getattr(lore, name), text)

    def test_fixture_matches_the_bc92aee_source(self):
        commit = FIXTURE["source_commit"]
        # Skip only when the commit is genuinely absent (e.g. a shallow clone); any other git trouble fails.
        present = subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"],
                                 cwd=REPO, capture_output=True, timeout=30)
        if present.returncode != 0:
            self.skipTest(f"commit {commit} is not in this clone")
        source = subprocess.run(
            ["git", "show", f"{commit}:{FIXTURE['source_file']}"],
            cwd=REPO, capture_output=True, text=True, check=True, timeout=30,
        ).stdout
        tree = ast.parse(source)
        names, constants = set(), {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    names.add(target.id)
                    if isinstance(node.value, ast.Constant):
                        constants[target.id] = node.value.value
        self.assertEqual(names, set(FIXTURE["module_names"]))
        for name, text in FIXTURE["byte_identical"].items():
            self.assertEqual(constants[name], text)
        from rag_lock_utils import extract_rag_section_list_items
        self.assertEqual(
            extract_rag_section_list_items(constants["ACTOR_SKILLS_REFERENCE"], header_prefix="SKILLS VOCAB (Mode B)"),
            FIXTURE["skills_vocab"],
        )
        create = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_lore_entries")
        slots = []
        for node in ast.walk(create):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "append" and node.args and isinstance(node.args[0], ast.Dict)):
                fields = dict(zip([k.value for k in node.args[0].keys], node.args[0].values))
                slots.append((node.lineno, sorted(fields), getattr(WorldbuildingCategory, fields["category"].attr).value))
        slots.sort()
        self.assertEqual([s[1] for s in slots], [FIXTURE["entry_keys"]] * len(FIXTURE["entries"]))
        self.assertEqual([s[2] for s in slots], [e["category"] for e in FIXTURE["entries"]])


class DistortiaContentTests(unittest.TestCase):
    """The pages now describe Distortia, plainly."""

    @classmethod
    def setUpClass(cls):
        cls.entries = lore.create_lore_entries()

    def test_no_old_world_term_or_garbled_word_in_any_entry(self):
        for i, entry in enumerate(self.entries):
            with self.subTest(position=i, title=entry["title"]):
                self.assertEqual(find_old_world(entry_text(entry)), [])

    def test_no_old_world_term_in_the_two_rewritten_creator_prompts(self):
        for name in REWRITTEN_PROMPTS:
            with self.subTest(prompt=name):
                self.assertEqual(find_old_world(method_source(CREATOR_FILE, name)), [])

    def test_creator_prompt_no_longer_bans_modern_cities_or_systems(self):
        source = method_source(CREATOR_FILE, "_generate_user_actor_profile")
        self.assertNotIn("Do NOT invent modern/out-of-setting cities", source)
        self.assertNotIn("or modern systems", source)
        self.assertNotIn('"location": "Constantinople"', source)
        self.assertNotIn("Do NOT invent jobs not supported by the RAG context", source)
        self.assertIn('"location": "Chicago"', source)

    def test_creator_prompt_occupation_requirement_is_strict(self):
        # Master Frank chose "only jobs from the list for now": the requirement line must agree with
        # the RAG LOCK sentence and with _coerce_to_allowed, which forces off-list jobs onto the list.
        source = method_source(CREATOR_FILE, "_generate_user_actor_profile")
        lines = [ln.strip() for ln in source.splitlines() if ln.strip().startswith("- Occupation:")]
        self.assertEqual(lines, ["- Occupation: MUST be EXACTLY one of the OCCUPATION OPTIONS above "
                                 "(copy the name exactly). Do NOT invent jobs that are not on the list."])
        self.assertNotIn("not a cage", source)
        self.assertNotIn("strong default", source.lower())

    def test_time_period_is_distortia_2025(self):
        self.assertEqual(lore.TIME_PERIOD, "Distortia, 2025-2025")
        self.assertEqual((lore.TIME_PERIOD_START_YEAR, lore.TIME_PERIOD_END_YEAR), (2025, 2025))
        self.assertTrue(lore.SETTING_TIME_PERIOD.strip().startswith("TIME PERIOD: Distortia, 2025-2025"))
        from worldbuilding_helpers import extract_year_range_from_rag
        with built_store() as rag:
            self.assertEqual(extract_year_range_from_rag(rag), (2025, 2025))

    def test_geography_slot_is_a_short_distortia_page(self):
        structure = [e for e in self.entries if e["category"] == WorldbuildingCategory.WORLD_STRUCTURE]
        self.assertEqual(len(structure), 1)
        self.assertIs(structure[0]["content"], lore.SETTING_GEOGRAPHY)
        self.assertIn("Distortia", lore.SETTING_GEOGRAPHY)
        self.assertIn("2025", lore.SETTING_GEOGRAPHY)

    def test_distortia_is_never_called_a_game(self):
        for i, entry in enumerate(self.entries):
            text = entry_text(entry).lower()
            for m in re.finditer(r"(?<![a-z])games?(?![a-z])", text):
                with self.subTest(position=i):
                    self.assertTrue(text[:m.start()].endswith(("video ", "board ")),
                                    f"'game' used in {entry['title']!r}: …{text[max(0, m.start() - 40):m.end() + 20]}…")

    def test_pages_are_short(self):
        libraries = {WorldbuildingCategory.GOALS_UA, WorldbuildingCategory.GOALS_NUA, WorldbuildingCategory.GOALS_MNUA}
        for entry in self.entries:
            if entry["category"] in libraries:
                continue
            with self.subTest(title=entry["title"]):
                self.assertLess(len(entry["content"]), 5000)

    def test_everyday_tech_exists_and_magic_words_do_not(self):
        everything = "\n".join(e["content"] for e in self.entries).lower()
        for word in EVERYDAY_TECH:
            self.assertIn(word, everything)
        for word in MAGIC_TRIGGERS:
            self.assertNotIn(word, everything)

    def test_skills_page_has_modern_skills_and_items(self):
        for name in OLD_SKILL_NAMES:
            self.assertNotIn(name, lore.ACTOR_SKILLS_REFERENCE)
        from rag_lock_utils import extract_rag_section_list_items
        skills = extract_rag_section_list_items(lore.ACTOR_SKILLS_REFERENCE, header_prefix="SKILLS VOCAB (Mode B)")
        items = extract_rag_section_list_items(lore.ACTOR_SKILLS_REFERENCE, header_prefix="ITEMS VOCAB (Mode B)")
        self.assertEqual(skills, FIXTURE["skills_vocab"])
        self.assertTrue(items)
        for old in ("Torch", "Dagger", "Waterskin", "Scroll", "Longbows", "Crossbows", "Slings", "Woad",
                    "Small wooden cross", "Jeweled box"):
            self.assertNotIn(old, items)

    def test_cities_are_the_five_english_speaking_cities(self):
        with built_store() as rag:
            system = vessel_parser()
            system.rag_system = rag
            self.assertEqual(system._get_allowed_city_names(), CITIES)

    def test_ua_generation_keeps_its_age_range_and_endowment_list(self):
        m = re.search(r"AGE\s*RANGE\s*:\s*(\d{1,3})\s*[-–]\s*(\d{1,3})", lore.UA_GENERATION.replace("**", ""),
                      flags=re.IGNORECASE)
        self.assertEqual((int(m.group(1)), int(m.group(2))), (18, 55))
        self.assertRegex(lore.UA_GENERATION, r"(?i)\bendowments\b")

    def test_common_place_type_keys_stay(self):
        keys = [ln[2:].split(":", 1)[0] for ln in lore.COMMON_PLACE_TYPES.splitlines() if ln.startswith("- ")]
        self.assertEqual(keys, ["street", "market", "food_place", "worship", "water", "stables", "guard_post"])


class JobAndGoalListTests(unittest.TestCase):
    """The job and goal lists parse, through the real parsers, to what was approved."""

    def test_job_pages_have_only_job_lines(self):
        for name in JOB_PAGES:
            with self.subTest(page=name):
                lines = [ln for ln in getattr(lore, name).splitlines() if ln.strip()]
                self.assertFalse(lines[0].lstrip().startswith(("-", "•", "*")), "first line is the heading")
                for ln in lines[1:]:
                    self.assertRegex(ln, r"^- The [^:]+: \S.*$")
                self.assertLessEqual(len(getattr(lore, name)) // 4, 300, "must fit the 300-token lookups")

    def test_vessel_parser_reads_exactly_the_approved_jobs(self):
        parser = vessel_parser()
        for name, jobs in JOB_PAGES.items():
            with self.subTest(page=name):
                self.assertEqual(parser._extract_allowed_occupations_from_text(getattr(lore, name)), jobs)

    def test_real_lookups_return_the_whole_job_list(self):
        # The exact queries and budgets the creator and vessel selection use.
        lookups = [
            (WorldbuildingCategory.UA_OCCUPATIONS, "occupations professions jobs characters social class", 300, UA_JOBS),
            (WorldbuildingCategory.UA_OCCUPATIONS, "blue collar skilled trades occupations manual labor", 500, UA_JOBS),
            (WorldbuildingCategory.NUA_OCCUPATIONS, "common occupations people jobs social class", 300, NUA_JOBS),
            (WorldbuildingCategory.MNUA_OCCUPATIONS, "occupations professions roles social class", 300, MNUA_JOBS),
        ]
        parser = vessel_parser()
        with built_store() as rag:
            for category, query, budget, jobs in lookups:
                with self.subTest(category=category.value, budget=budget):
                    context = rag.get_context_for_llm(query=query, max_tokens=budget, category_filter=category)
                    self.assertNotIn("(excerpt)", context)
                    self.assertEqual(parser._extract_allowed_occupations_from_text(context), jobs)

    def test_goal_libraries_parse_to_ordinary_goals(self):
        from rag_lock_utils import extract_rag_list_items
        for actor_type in ("ua", "nua", "mnua"):
            with self.subTest(actor_type=actor_type):
                # The builder's word lists repeat every 60 lines, and the parser drops repeats.
                goals = extract_rag_list_items(lore._build_explicit_goal_library(actor_type=actor_type, count=200))
                self.assertGreaterEqual(len(goals), 30)
                for goal in goals:
                    self.assertNotIn("empcog", goal.lower())
                    self.assertEqual(find_old_world(goal), [])

    def test_no_empcog_in_any_job_goal_or_faction_page(self):
        pages = ["OCCUPATIONS_UA", "OCCUPATIONS_NUA", "OCCUPATIONS_MNUA", "GOALS_UA_PATTERNS",
                 "GOALS_NUA_PATTERNS", "GOALS_MNUA_PATTERNS", "FACTION_UA", "FACTION_NUA", "FACTION_MNUA"]
        for name in pages:
            with self.subTest(page=name):
                self.assertNotIn("empcog", getattr(lore, name).lower())
        goal_categories = {WorldbuildingCategory.UA_GOALS, WorldbuildingCategory.NUA_GOALS,
                           WorldbuildingCategory.MNUA_GOALS, WorldbuildingCategory.GOALS_UA,
                           WorldbuildingCategory.GOALS_NUA, WorldbuildingCategory.GOALS_MNUA}
        for entry in lore.create_lore_entries():
            if entry["category"] in goal_categories:
                with self.subTest(title=entry["title"]):
                    self.assertNotIn("empcog", entry["content"].lower())

    def test_goal_and_relationship_slots_have_their_own_pages(self):
        own = {
            WorldbuildingCategory.UA_GOALS: lore.GOALS_UA_PATTERNS,
            WorldbuildingCategory.NUA_GOALS: lore.GOALS_NUA_PATTERNS,
            WorldbuildingCategory.MNUA_GOALS: lore.GOALS_MNUA_PATTERNS,
        }
        guides = {lore.UA_GENERATION, lore.NUA_GENERATION, lore.MNUA_GENERATION}
        relationship = {WorldbuildingCategory.RELATIONSHIP_MATRICES, WorldbuildingCategory.NUA_RELATIONSHIP_MATRICES,
                        WorldbuildingCategory.MNUA_RELATIONSHIP_MATRICES}
        for entry in lore.create_lore_entries():
            if entry["category"] in own:
                self.assertEqual(entry["content"], own[entry["category"]])
            if entry["category"] in relationship:
                with self.subTest(title=entry["title"]):
                    for guide in guides:
                        self.assertNotIn(guide.strip(), entry["content"])
                    self.assertNotIn(lore.WORLD_EVENTS_NUA_INTERACTIONS.strip(), entry["content"])

    def test_faction_whitelists_are_plain_kinds_of_group(self):
        from agents.creator_agent import CreatorAgent
        agent = CreatorAgent.__new__(CreatorAgent)
        agent.logger = mock.Mock()
        with built_store() as rag:
            agent.rag_system = rag
            for actor_type in ("ua", "nua", "mnua"):
                with self.subTest(actor_type=actor_type):
                    names = agent._get_explicit_faction_whitelist(actor_type)
                    self.assertGreaterEqual(len(names), 3)
                    for name in names:
                        self.assertEqual(find_old_world(name), [])
                        self.assertNotIn("empcog", name.lower())


class _EmptyClient:
    """Answers every model call with an empty message, so the creator gives up after its retries."""

    def __init__(self):
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        message = SimpleNamespace(content="", reasoning_content=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


class _PageOnlyStore:
    """Answers every lookup in one category with one raw page, and nothing else."""

    def __init__(self, category, page):
        self.category, self.page, self.documents = category, page, {}

    def get_context_for_llm(self, query, max_tokens=1000, category_filter=None, include_related=True):
        return self.page if category_filter == self.category else ""

    def get_by_category(self, category, subcategory=None):
        return []

    def search(self, *args, **kwargs):
        return []


class CreatorJobParserTests(net.SafetyNetCase):
    """The inline job parsers in agents/creator_agent.py read each page as exactly the approved jobs."""

    def creator(self, category, page):
        from agents.creator_agent import CreatorAgent
        agent = CreatorAgent.__new__(CreatorAgent)
        agent.logger = mock.Mock()
        agent.rag_system = _PageOnlyStore(category, page)
        agent.client = _EmptyClient()
        agent.model = net.oc.AI_MODEL
        agent.time_context = None
        agent.key_memories_system = agent.narrative_context_manager = None
        agent.fact_system = agent.mention_system = agent.current_scene = None
        return agent

    def locked_jobs(self, agent):
        self.assertTrue(agent.client.requests, "the creator never reached its model call")
        prompt = "\n".join(m["content"] for m in agent.client.requests[0]["messages"])
        lines = prompt.splitlines()
        start = next(i for i, ln in enumerate(lines)
                     if "must be exactly one of the allowed occupations below" in ln.lower())
        jobs = []
        for ln in lines[start + 1:]:
            if not ln.strip():
                break
            jobs.append(ln.strip()[2:] if ln.strip().startswith("- ") else ln.strip())
        return jobs

    def test_ua_profile_parser(self):
        for name, jobs in JOB_PAGES.items():
            with self.subTest(page=name):
                agent = self.creator(WorldbuildingCategory.UA_OCCUPATIONS, getattr(lore, name))
                with net.quiet(), self.assertRaises(Exception):
                    agent._generate_user_actor_profile()
                self.assertEqual(self.locked_jobs(agent), jobs)

    def test_nua_profile_parser(self):
        agent = self.creator(WorldbuildingCategory.NUA_OCCUPATIONS, lore.OCCUPATIONS_NUA)
        with net.quiet():
            try:
                agent._generate_nua_profile()
            except Exception:
                pass
        self.assertEqual(self.locked_jobs(agent), NUA_JOBS)


if __name__ == "__main__":
    unittest.main()

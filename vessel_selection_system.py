"""
Vessel Selection System for Realitas Neo

Provides three UA character options at simulation start, allowing users to choose
which character they want to play. Characters are generated based on the RAG
worldbuilding system's time period and setting.
"""

import logging
from typing import List, Optional, Dict, Any
from pathlib import Path
import random
from color_utils import Color
from actors import UserActor
from actor_sheet import ActorSheet, SFactors, SFactorType, Item, StatusType

from worldbuilding_helpers import load_generated_cities, register_generated_city
import parallel_calls

# Import internal voice creator for initial memory generation
try:
    from agents.internal_voice_creator_agent import InternalVoiceCreatorAgent
    INTERNAL_VOICE_AVAILABLE = True
except ImportError:
    INTERNAL_VOICE_AVAILABLE = False


class VesselSelectionSystem:
    """Manages UA character selection at simulation start"""
    
    def __init__(self, creator_agent, storage_directory: Path, rag_system=None):
        self.creator_agent = creator_agent
        self.storage_directory = Path(storage_directory)
        self.logger = logging.getLogger(__name__)
        self.rag_system = rag_system  # RAG system for occupation queries
        
        # Store generated character options
        self.generated_options: List[Dict[str, Any]] = []

    def _get_allowed_city_names(self) -> List[str]:
        if not self.rag_system:
            return []

        try:
            from WORLD_BUILDER.worldbuilding_rag import WorldbuildingCategory
            cities_docs = []
            if hasattr(self.rag_system, 'get_by_category'):
                cities_docs = self.rag_system.get_by_category(WorldbuildingCategory.CITIES)

            city_names: List[str] = []
            if cities_docs:
                import re
                for doc in cities_docs:
                    content = getattr(doc, 'content', '') or ''
                    for match in re.finditer(r'^\*\*([^*\n]{2,60})\*\*\s*$', content, flags=re.MULTILINE):
                        name = match.group(1).strip()
                        if name and name not in city_names:
                            city_names.append(name)

            return city_names
        except Exception:
            return []

    def _meets_archetype(self, actor: UserActor, archetype_label: str) -> bool:
        return (self._archetype_s_factors_ok(actor, archetype_label)
                and self._archetype_skills_ok(actor, archetype_label))

    def _archetype_s_factors_ok(self, actor: UserActor, archetype_label: str) -> bool:
        """The S-Factor part of _meets_archetype."""
        try:
            sf = actor.sheet.s_factors
        except Exception:
            return False

        def _sf_int(t: SFactorType) -> int:
            try:
                v = sf.get_factor(t)
                return int(v)
            except Exception:
                return -999

        shadow = _sf_int(SFactorType.SHADOW)
        swift = _sf_int(SFactorType.SWIFTNESS)
        soc = _sf_int(SFactorType.SOCIABILITY)
        sturdy = _sf_int(SFactorType.STURDINESS)
        smarts = _sf_int(SFactorType.SMARTS)

        if min(shadow, swift, soc, sturdy, smarts) < -100:
            return False

        label = (archetype_label or '').strip().lower()
        if 'stealth' in label:
            return not (shadow < 4 or swift < 3 or soc > 2)
        if 'social' in label:
            return not (soc < 4 or shadow > 2)
        # Tough / problem-solver
        return not (sturdy < 4 and smarts < 4)

    def _archetype_skills_ok(self, actor: UserActor, archetype_label: str) -> bool:
        """The skills part of _meets_archetype."""
        try:
            skills = dict(getattr(actor.sheet, 'skills', {}) or {})
        except Exception:
            return False

        def _skill_level(name: str) -> int:
            try:
                return int(skills.get(name, 0) or 0)
            except Exception:
                return 0

        label = (archetype_label or '').strip().lower()
        if 'stealth' in label:
            return max(_skill_level('Stealth'), _skill_level('Perception'), _skill_level('Investigation')) >= 2
        if 'social' in label:
            return max(_skill_level('Barter'), _skill_level('Perception')) >= 2
        # Tough / problem-solver
        return max(_skill_level('Endurance'), _skill_level('Crafting'), _skill_level('Investigation')) >= 2

    def _get_allowed_occupations(self) -> List[str]:
        if not self.rag_system:
            return []

        try:
            from WORLD_BUILDER.worldbuilding_rag import WorldbuildingCategory
            docs = []
            if hasattr(self.rag_system, 'get_by_category'):
                docs = self.rag_system.get_by_category(WorldbuildingCategory.UA_OCCUPATIONS)

            out: List[str] = []
            if docs:
                for doc in docs:
                    content = getattr(doc, 'content', '') or ''
                    for occ in self._extract_allowed_occupations_from_text(content):
                        if occ and occ not in out:
                            out.append(occ)
            return out
        except Exception:
            return []

    def _extract_allowed_occupations_from_text(self, text: str) -> List[str]:
        if not text:
            return []
        try:
            import re

            # STRICT: only accept actual occupation bullets from UA_OCCUPATIONS.
            # Format in lore/RAG is: "- The <Occupation Name>: ..."
            # This prevents category headers like "The Martial Vigil" and prose from Analogical Summary.
            out: List[str] = []
            pattern = re.compile(r'^\s*[-•*]\s*The\s+(.+?)\s*:\s*', re.IGNORECASE)
            for raw in str(text).splitlines():
                m = pattern.match(raw)
                if not m:
                    continue
                candidate = m.group(1).strip()
                candidate = re.sub(r'\([^)]*\)', '', candidate).strip()
                candidate = candidate.rstrip(' .;')
                if candidate and not any(ch.isdigit() for ch in candidate):
                    if candidate not in out:
                        out.append(candidate)
            return out
        except Exception:
            return []

    def _coerce_to_allowed_occupation(self, value: str, allowed: List[str], used_lower: set) -> str:
        if not allowed:
            return (value or "").strip()

        raw = (value or "").strip()
        if not raw:
            for a in allowed:
                if a and a.strip() and a.strip().lower() not in used_lower:
                    return a.strip()
            return allowed[0].strip()

        import re

        raw = raw.splitlines()[0].strip()
        raw = re.sub(r'^\s*occupation\s*:\s*', '', raw, flags=re.IGNORECASE).strip()

        # Only collapse to the quoted inner string when the whole value is essentially quoted.
        # If the allowed occupation itself contains quotes plus extra words (e.g. '"Netzo" Journalist Hunter'),
        # we must preserve the full string for matching.
        m = re.match(r'^\s*"([^"]{2,120})"\s*$', raw)
        if m:
            raw = m.group(1).strip()
        else:
            m = re.match(r"^\s*'([^']{2,120})'\s*$", raw)
            if m:
                raw = m.group(1).strip()

        lowered = raw.lower()
        for a in allowed:
            if a and a.strip().lower() == lowered:
                return a.strip()

        tokens = {t for t in re.split(r'[^a-z0-9]+', lowered) if t}
        best = None
        best_score = -1
        for a in allowed:
            a_s = (a or "").strip()
            if not a_s:
                continue
            a_tokens = {t for t in re.split(r'[^a-z0-9]+', a_s.lower()) if t}
            score = len(tokens & a_tokens)
            if score > best_score:
                best_score = score
                best = a_s

        if best and best_score > 0 and best.lower() not in used_lower:
            return best

        for a in allowed:
            a_s = (a or "").strip()
            if a_s and a_s.lower() not in used_lower:
                return a_s
        return (best or allowed[0]).strip()
    
    def generate_vessel_options(self, num_options: int = 3) -> List[Dict[str, Any]]:
        """
        Generate three different UA character options using the creator agent
        Ensures each character has a DIFFERENT occupation for varied experiences

        Faster start (card #398): one short call first picks a clearly different
        role and city for every option (the cast list); the options are then made
        at the same time, each told its own role and the other options' roles
        (those count as already used). Today's duplicate checks then run in option
        order 1 -> 2 -> 3, and an option that still clashes with an earlier one is
        made again with today's full prompt (the cities and jobs already used).
        Without a usable cast list the options are made at the same time without
        one. REALITAS_PARALLEL_START=0 makes them one after another, each seeing
        the ones before it, with no cast list, as before.
        
        Returns list of character data dictionaries
        """
        vessel_options = []
        used_occupations = set()  # Track occupations to ensure diversity
        used_locations = set()  # Track locations to ensure geographic diversity
        used_factions = set()  # Track factions to ensure diversity
        max_retries_per_option = 5  # More retries to find unique occupations

        year_range = None
        if self.rag_system:
            try:
                from worldbuilding_helpers import extract_year_range_from_rag
                year_range = extract_year_range_from_rag(self.rag_system)
            except Exception:
                year_range = None
        
        # Query RAG for different occupation types to ensure variety
        # Each character gets context from a different query
        occupation_queries = [
            "blue collar skilled trades occupations manual labor",
            "service industry occupations hospitality retail",
            "white collar office occupations professional",
            "creative artistic occupations entertainment",
            "night shift late hours occupations",
            "street level hustler occupations underground"
        ]
        
        # Location grounding (LORE-AGNOSTIC)
        # IMPORTANT: Do not seed the LLM with hardcoded city examples here.
        # We want vessel locations to be chosen strictly from the major cities
        # present in the provided WORLD CONTEXT (RAG/lore).
        location_hints = [
            "Pick a major city explicitly mentioned in the WORLD CONTEXT above.",
            "Pick a DIFFERENT major city explicitly mentioned in the WORLD CONTEXT above.",
            "Pick another DIFFERENT major city explicitly mentioned in the WORLD CONTEXT above."
        ]

        allowed_city_names = self._get_allowed_city_names()
        # Include previously generated cities (canon for this run)
        try:
            for c in load_generated_cities():
                if c and c not in allowed_city_names:
                    allowed_city_names.append(c)
        except Exception:
            pass
        allowed_occupations = self._get_allowed_occupations()
        allowed_city_keywords = [c.lower() for c in allowed_city_names]

        # Faction diversity: use CreatorAgent's explicit faction whitelist when available.
        allowed_factions: List[str] = []
        try:
            if hasattr(self.creator_agent, '_get_explicit_faction_whitelist'):
                allowed_factions = list(self.creator_agent._get_explicit_faction_whitelist('ua') or [])
        except Exception:
            allowed_factions = []
        # Normalize and precompute a non-None list.
        allowed_factions = [f for f in allowed_factions if isinstance(f, str) and f.strip()]
        allowed_non_none_factions = [f for f in allowed_factions if f.strip().lower() != 'none']

        # Preselect faction targets for each vessel option to avoid deterministic "first three" repeats.
        # Use system randomness so runs differ even when other elements are seeded.
        desired_factions: List[Optional[str]] = [None for _ in range(num_options)]
        try:
            if allowed_non_none_factions:
                srng = random.SystemRandom()
                if len(allowed_non_none_factions) >= num_options:
                    picks = list(srng.sample(allowed_non_none_factions, k=num_options))
                else:
                    picks = list(allowed_non_none_factions)
                    srng.shuffle(picks)
                    # If fewer factions than options, allow repeats but randomize order.
                    while len(picks) < num_options:
                        picks.append(srng.choice(allowed_non_none_factions))
                desired_factions = [picks[i] if i < len(picks) else None for i in range(num_options)]
        except Exception:
            desired_factions = [None for _ in range(num_options)]

        archetype_specs = [
            {
                "label": "Stealth-focused runner",
                "requirements": "- Build should feel stealthy/low-profile.\n- Target S-Factors: Shadow >= 4, Swiftness >= 3.\n- Sociability should be <= 2.\n- Key skills should emphasize Stealth/Perception/Investigation.",
            },
            {
                "label": "Social connector",
                "requirements": "- Build should feel people-oriented.\n- Target S-Factors: Sociability >= 4.\n- Shadow should be <= 2.\n- Key skills should emphasize Barter/Persuasion/Perception or other social-adjacent skills.",
            },
            {
                "label": "Tough problem-solver",
                "requirements": "- Build should feel resilient and practical.\n- Target S-Factors: Sturdiness >= 4 OR Smarts >= 4 (pick one and lean into it).\n- Key skills should emphasize Endurance/Crafting/Investigation or similar.",
            },
        ]
        
        def make_option(i, used_occupations, used_locations, used_factions, cast=None):
            """Make option i (0-based) as before card #398. Returns its vessel data, or None if every attempt failed.

            used_occupations, used_locations and used_factions hold the options accepted
            before this one: the prompt and the duplicate checks see them, and this
            option is added to them when it is accepted.

            cast (card #398, idea 1) is this option's line of the cast list: its own role and
            the other two Vessels' roles, made at the same time. The other roles are then in
            the used lists, and the prompt names all three.
            """
            nonlocal allowed_occupations
            self.logger.info(f"Generating character option {i+1}/{num_options}")

            forced_year = None
            if year_range:
                start_year, end_year = year_range
                seed = (hash(("forced_year", i, start_year, end_year)) & 0xFFFFFFFF)
                rng = random.Random(seed)
                forced_year = rng.randint(start_year, end_year)
            
            # Get specific occupation context for this character
            occupation_query = occupation_queries[i % len(occupation_queries)]
            
            if self.rag_system:
                try:
                    from WORLD_BUILDER.worldbuilding_rag import WorldbuildingCategory

                    temporal_context = ""
                    if hasattr(self.rag_system, 'get_context_for_llm'):
                        temporal_context = self.rag_system.get_context_for_llm(
                            query="time period setting year era current date timeline",
                            max_tokens=350,
                            category_filter=WorldbuildingCategory.TEMPORAL
                        )

                    occupation_context = ""
                    if hasattr(self.rag_system, 'get_context_for_llm'):
                        occupation_context = self.rag_system.get_context_for_llm(
                            query=occupation_query,
                            max_tokens=500,
                            category_filter=WorldbuildingCategory.UA_OCCUPATIONS
                        )

                    # Per-option whitelist: always attempt extraction from the local RAG snippet.
                    local_allowed_occupations: List[str] = list(allowed_occupations or [])
                    if occupation_context:
                        try:
                            extracted = self._extract_allowed_occupations_from_text(occupation_context)
                            for o in extracted:
                                if o and o not in local_allowed_occupations:
                                    local_allowed_occupations.append(o)
                        except Exception:
                            pass

                    # If global whitelist extraction failed but local succeeded, keep it for subsequent options too.
                    if not allowed_occupations and local_allowed_occupations:
                        allowed_occupations = list(local_allowed_occupations)

                    ua_generation_context = ""
                    if hasattr(self.rag_system, 'get_context_for_llm'):
                        ua_generation_context = self.rag_system.get_context_for_llm(
                            query="user actor generation player character protagonist names ages skills goals inventory personality",
                            max_tokens=450,
                            category_filter=WorldbuildingCategory.UA_GENERATION
                        )

                    cities_context = ""
                    if hasattr(self.rag_system, 'get_context_for_llm'):
                        cities_context = self.rag_system.get_context_for_llm(
                            query="major cities settlements",
                            max_tokens=700,
                            category_filter=WorldbuildingCategory.CITIES
                        )

                    character_context = "\n\n".join([
                        temporal_context,
                        cities_context,
                        occupation_context,
                        ua_generation_context,
                    ]).strip()
                    self.logger.info(f"Retrieved {len(character_context)} chars for character {i+1} from RAG")
                    
                    # Build context hint from RAG data with location diversity
                    location_hint = location_hints[i % len(location_hints)]
                    used_locations_str = ", ".join(used_locations) if used_locations else "None yet"
                    
                    city_block = ""
                    if allowed_city_names:
                        # Show a limited whitelist to reduce token usage but keep the model anchored.
                        city_lines = "\n".join([f"- {c}" for c in allowed_city_names[:40]])
                        city_block = f"""

**CITY WHITELIST (HARD - copy/paste exactly one):**
{city_lines}
""".rstrip()

                    occ_block = ""
                    if allowed_occupations:
                        remaining = [o for o in allowed_occupations if o.lower() not in used_occupations]
                        seed = (hash((i, occupation_query, tuple(sorted(used_occupations)))) & 0xFFFFFFFF)
                        rng = random.Random(seed)
                        rng.shuffle(remaining)
                        shortlist = remaining[:25] if remaining else allowed_occupations[:25]
                        # The cast list's occupation for this Vessel is always on its shortlist.
                        if cast and cast["role"]["occupation"] in remaining and cast["role"]["occupation"] not in shortlist:
                            shortlist = [cast["role"]["occupation"]] + shortlist[:24]
                        occ_lines = "\n".join([f"- {o}" for o in shortlist])
                        occ_block = f"""

**OCCUPATION WHITELIST (HARD - copy/paste exactly one):**
{occ_lines}
""".rstrip()

                    archetype = archetype_specs[i % len(archetype_specs)]

                    # Faction requirement: prefer a real faction and vary across vessels.
                    faction_req = None
                    try:
                        faction_req = desired_factions[i] if (i < len(desired_factions)) else None
                    except Exception:
                        faction_req = None

                    faction_block = ""
                    if allowed_factions:
                        # Keep short to reduce token usage.
                        fac_lines = "\n".join([f"- {f}" for f in allowed_factions[:40]])
                        faction_block = f"""

**FACTION OPTIONS (RAG-GROUNDED - choose exactly one, copy/paste):**
{fac_lines}
""".rstrip()

                    faction_rule = ""
                    if faction_req:
                        faction_rule = f"""

**FACTION REQUIREMENT (HARD):**
- This vessel MUST have faction exactly: {faction_req}
""".rstrip()
                    elif allowed_non_none_factions:
                        faction_rule = """

**FACTION REQUIREMENT (STRONG PREFERENCE):**
- Prefer choosing a real faction (NOT 'None') unless the character concept absolutely requires being factionless.
""".rstrip()

                    context_hint = f"""Create a character with a realistic occupation based on the world context below.

**WORLD CONTEXT FROM LORE:**
{character_context}
{city_block}
{occ_block}
{faction_block}
{faction_rule}

**LOCATION REQUIREMENT:**
- {location_hint}
- Already used locations: {used_locations_str}
- Choose a DIFFERENT city/location from those already used
- Do NOT invent modern or out-of-setting cities; only use locations explicitly supported by the WORLD CONTEXT

**ARCHETYPE REQUIREMENT (make this vessel feel meaningfully distinct):**
- Archetype: {archetype['label']}
{archetype['requirements']}

**REQUIREMENTS:**
- Choose a SPECIFIC occupation from the context above
- Make it grounded in the world's time period and setting
- Focus on the occupation types described in the context
- Ensure the occupation fits the world's economic and social structure
- If an OCCUPATION WHITELIST is provided above, the occupation MUST be EXACTLY one of those lines (copy/paste).
- If a CITY WHITELIST is provided above, the location MUST be EXACTLY one of those lines (copy/paste).
- Location must follow the LOCATION REQUIREMENT above
""".rstrip()

                    if forced_year is not None:
                        context_hint += f"""

**SIMULATION YEAR (HARD REQUIREMENT):**
- simulation_year MUST be exactly {forced_year}
""".rstrip()
                    
                except Exception as e:
                    self.logger.warning(f"RAG query failed for character {i+1}: {e}. Using fallback.")
                    location_hint = location_hints[i % len(location_hints)]
                    used_locations_str = ", ".join(used_locations) if used_locations else "None yet"
                    context_hint = f"""Create a character with a realistic occupation. Character {i+1} of {num_options} - ensure variety.

**LOCATION REQUIREMENT:**
- {location_hint}
- Already used locations: {used_locations_str}
- Choose a DIFFERENT city/location from those already used
- Do NOT invent modern or out-of-setting cities; only use locations explicitly supported by the WORLD CONTEXT"""

            # If we have a forced year from the worldbuilding TIME PERIOD range, enforce it in ALL prompt paths.
            if forced_year is not None:
                context_hint = (context_hint or "").rstrip()
                context_hint += f"""

**SIMULATION YEAR (HARD REQUIREMENT):**
- simulation_year MUST be exactly {forced_year}
- Do NOT include the year in the location string. Location must be ONLY the city name.
""".rstrip()
            else:
                # Fallback if no RAG system
                location_hint = location_hints[i % len(location_hints)]
                used_locations_str = ", ".join(used_locations) if used_locations else "None yet"
                context_hint = f"""Create a character with a realistic occupation. Character {i+1} of {num_options} - ensure variety.

**LOCATION REQUIREMENT:**
- {location_hint}
- Already used locations: {used_locations_str}
- Choose a DIFFERENT city/location from those already used
- Do NOT invent modern or out-of-setting cities; only use locations explicitly supported by the WORLD CONTEXT"""

            if cast:
                context_hint = (context_hint or "").rstrip() + "\n\n" + self._cast_note(cast)
            
            for retry in range(max_retries_per_option):
                try:
                    # Generate a unique character using the creator agent
                    character_actor = self.creator_agent.generate_user_actor(context=context_hint)

                    if forced_year is not None:
                        try:
                            character_actor.sheet.simulation_year = forced_year
                        except Exception:
                            pass

                    # Sanitize location: some models append the year into the location field.
                    try:
                        loc = getattr(character_actor.sheet, 'location', None)
                        if isinstance(loc, str) and loc:
                            # Examples we want to fix:
                            # - "Prague, 1324"
                            # - "Vienna (1414)"
                            import re
                            cleaned = re.sub(r"\s*[,\(]\s*\d{4}\s*\)?\s*$", "", loc).strip()
                            if cleaned:
                                character_actor.sheet.location = cleaned
                    except Exception:
                        pass

                    try:
                        if local_allowed_occupations and hasattr(character_actor, 'sheet'):
                            character_actor.sheet.occupation = self._coerce_to_allowed_occupation(
                                getattr(character_actor.sheet, 'occupation', ''),
                                local_allowed_occupations,
                                used_occupations,
                            )
                    except Exception:
                        pass
                    
                    # Enforce archetype distinctness (drastically different experiences)
                    try:
                        archetype = archetype_specs[i % len(archetype_specs)]
                        if not self._meets_archetype(character_actor, archetype.get('label', '')):
                            # Faster start (card #398, round 3): when only the S-Factors miss the archetype
                            # (the skills fit), keep this Vessel (its cast-list occupation and city, name and
                            # profile) and make just its S-Factors again, aimed at the archetype's targets.
                            # A skills miss, or aimed S-Factors that still miss, makes the Vessel again as before.
                            aimed = None
                            if (parallel_calls.switch_on()
                                    and self._archetype_skills_ok(character_actor, archetype.get('label', ''))):
                                aimed = self._aim_s_factors_at_archetype(character_actor, archetype)
                            if aimed is not None:
                                character_actor = aimed
                            elif retry < max_retries_per_option - 1:
                                self.logger.info(
                                    f"Vessel {i+1} does not meet archetype '{archetype.get('label', '')}'. Retrying..."
                                )
                                continue
                    except Exception:
                        pass
                    
                    # Check if occupation and location are unique
                    occupation = character_actor.sheet.occupation
                    occupation_lower = occupation.lower()
                    location = character_actor.sheet.location if hasattr(character_actor.sheet, 'location') else "Unknown"
                    location_lower = location.lower()

                    # Faction check: prefer non-None and avoid repeats when possible.
                    faction_val = getattr(character_actor.sheet, 'faction', None) or getattr(character_actor.sheet, 'affiliation', None) or 'None'
                    faction_s = str(faction_val).strip() if faction_val is not None else 'None'
                    faction_l = faction_s.lower()
                    if allowed_factions:
                        # If we enforced a hard faction requirement for this option, require it.
                        if allowed_non_none_factions:
                            try:
                                desired = desired_factions[i] if (i < len(desired_factions)) else None
                            except Exception:
                                desired = None
                            if desired and faction_s != desired and retry < max_retries_per_option - 1:
                                self.logger.info(f"Faction '{faction_s}' did not meet requirement '{desired}'. Retrying...")
                                continue

                        # Avoid repeating the exact same faction across vessel options if alternatives exist.
                        if faction_l != 'none' and faction_l in used_factions and len(allowed_non_none_factions) > len(used_factions):
                            if retry < max_retries_per_option - 1:
                                self.logger.info(f"Faction '{faction_s}' already used. Retrying for diversity...")
                                continue

                    if not allowed_city_keywords:
                        # If we can't extract a city allowlist from RAG, don't block vessel generation.
                        is_allowed_location = True
                    elif location_lower and location_lower != "unknown":
                        is_allowed_location = any(k in location_lower for k in allowed_city_keywords)
                    else:
                        is_allowed_location = False

                    if not is_allowed_location:
                        if retry < max_retries_per_option - 1:
                            self.logger.info(f"Location '{location}' not supported by major city lore. Retrying...")
                            continue

                        # Final attempt: accept and register this as a generated city for the run.
                        try:
                            if location and location_lower and location_lower != 'unknown':
                                # Basic sanity checks: no digits in city name.
                                if not any(ch.isdigit() for ch in location):
                                    register_generated_city(location)
                                    if location not in allowed_city_names:
                                        allowed_city_names.append(location)
                                        allowed_city_keywords.append(location_lower)
                                    is_allowed_location = True
                        except Exception:
                            pass

                    # Check for duplicate or too-similar occupations
                    is_duplicate_occupation = False
                    for used_occ in used_occupations:
                        # Check if occupations share key words (e.g., "DJ" in both)
                        used_words = set(used_occ.lower().split())
                        new_words = set(occupation_lower.split())
                        # If they share significant words, consider it a duplicate
                        if len(used_words & new_words) > 0:
                            is_duplicate_occupation = True
                            break
                    
                    # Check for duplicate locations (exact match or same city)
                    is_duplicate_location = location_lower in used_locations
                    
                    if (is_duplicate_occupation or is_duplicate_location) and retry < max_retries_per_option - 1:
                        if is_duplicate_occupation:
                            self.logger.info(f"Occupation '{occupation}' too similar to existing. Retrying...")
                        if is_duplicate_location:
                            self.logger.info(f"Location '{location}' already used. Retrying...")
                        continue
                    
                    # Accept this character
                    used_occupations.add(occupation_lower)
                    used_locations.add(location_lower)
                    try:
                        if faction_l and faction_l != 'none':
                            used_factions.add(faction_l)
                    except Exception:
                        pass
                    
                    vessel_data = {
                        'actor': character_actor,
                        'name': character_actor.sheet.name,
                        'occupation': character_actor.sheet.occupation,
                        's_factors': {
                            sf.name: character_actor.sheet.s_factors.get_factor(sf)
                            for sf in SFactorType
                        },
                        'skills': dict(character_actor.sheet.skills),
                        'statuses': {
                            st.name: character_actor.sheet.statuses[st].value
                            for st in [StatusType.STAMINA, StatusType.SPIRIT, StatusType.SUPPLY]
                        }
                    }
                    
                    return vessel_data  # Success, move to next option
                    
                except Exception as e:
                    if retry < max_retries_per_option - 1:
                        self.logger.warning(f"Error generating character option {i+1} (attempt {retry+1}/{max_retries_per_option}): {e}")
                        self.logger.info(f"Retrying character option {i+1}...")
                    else:
                        self.logger.error(f"Error generating character option {i+1}: {e}")
            
            self.logger.warning(f"Failed to generate character option {i+1} after {max_retries_per_option} attempts")
            return None

        if not parallel_calls.switch_on():
            # REALITAS_PARALLEL_START=0: one option after another, each seeing the ones before it.
            for i in range(num_options):
                vessel_data = make_option(i, used_occupations, used_locations, used_factions)
                if vessel_data is not None:
                    vessel_options.append(vessel_data)
        else:
            # Idea 1: one short call first picks clearly different roles and cities for all
            # options (the cast list). Each option then knows the other two roles, as if they
            # were already used, so near-copies rarely come back and remakes rarely run.
            cast = self._plan_vessel_cast(
                num_options,
                occupations=list(allowed_occupations or []),
                cities=list(allowed_city_names or []),
                archetypes=[archetype_specs[i % len(archetype_specs)]['label'] for i in range(num_options)],
                factions=list(desired_factions),
            )

            def first_try(i):
                if not cast:
                    # No cast list: the first try sees no other option's city or job.
                    return make_option(i, set(), set(), set())
                others = [role for j, role in enumerate(cast) if j != i]
                return make_option(i, {role["occupation"].lower() for role in others},
                                   {role["city"].lower() for role in others}, set(),
                                   cast={"role": cast[i], "others": others})

            # All options at the same time.
            first_tries = parallel_calls.run_together(
                [lambda i=i: first_try(i) for i in range(num_options)],
                name="vessel-option",
            )
            # Today's duplicate checks, in option order 1 -> 2 -> 3.
            for i, vessel_data in enumerate(first_tries):
                if vessel_data is None:
                    continue  # every attempt failed (logged above): the option is left out, as before
                if self._clashes_with_used(vessel_data, used_occupations, used_locations, used_factions,
                                           allowed_factions, allowed_non_none_factions):
                    self.logger.info(f"Vessel {i+1} clashes with an earlier option. Making it again...")
                    remade = make_option(i, used_occupations, used_locations, used_factions)
                    if remade is not None:
                        vessel_data = remade
                    else:
                        # Every attempt to make it again failed: keep the valid first try (a duplicate
                        # is accepted after the last attempt anyway) rather than lose the option.
                        self.logger.warning(f"Vessel {i+1} could not be made again; keeping its first try")
                        self._mark_used(vessel_data, used_occupations, used_locations, used_factions)
                else:
                    self._mark_used(vessel_data, used_occupations, used_locations, used_factions)
                vessel_options.append(vessel_data)

        self.generated_options = vessel_options
        return vessel_options

    def _plan_vessel_cast(self, num_options: int, *, occupations: List[str], cities: List[str],
                          archetypes: List[str], factions: List[Optional[str]]) -> Optional[List[Dict[str, str]]]:
        """Idea 1 of card #398: one short call picks a clearly different role and city per option.

        Returns [{"occupation", "city"}, ...] in option order, or None (no cast list: the options
        are then made without one, as in the first build of #398) when there is no lore list
        to choose from, no AI client, or the answer is not a usable cast list.
        """
        client = getattr(self.creator_agent, 'client', None)
        if client is None or not (occupations or cities):
            return None
        try:
            from openrouter_config import OpenRouterConfig, RetryConfig, robust_llm_call

            lines = []
            for i in range(num_options):
                faction = factions[i] if i < len(factions) and factions[i] else "any"
                lines.append(f"{i + 1}. {archetypes[i]} (faction: {faction})")
            occupation_block = "\n".join(f"- {o}" for o in occupations[:80]) or "- (choose ones that fit the world)"
            city_block = "\n".join(f"- {c}" for c in cities[:40]) or "- (choose ones that fit the world)"
            prompt = f"""Plan the cast for the start of a reality simulation: {num_options} Vessels (people the User may choose to live as) are about to be written at the same time, and they must be clearly different people.

**THE VESSELS:**
{chr(10).join(lines)}

**OCCUPATIONS (copy/paste exactly one per Vessel):**
{occupation_block}

**CITIES (copy/paste exactly one per Vessel):**
{city_block}

**RULES:**
- Give every Vessel a different occupation that fits its archetype. No two occupations may share a word or be near-copies (for example two kinds of investigator, or two kinds of server).
- Give every Vessel a different city.

Respond with ONLY a JSON object, the Vessels in the order above:
{{"vessels": [{{"occupation": "...", "city": "..."}}]}}"""
            model = getattr(self.creator_agent, 'model', None) or OpenRouterConfig.get_model_for_role("scene_creation")
            with parallel_calls.slot():
                answer = robust_llm_call(
                    client=client,
                    messages=[{"role": "user", "content": prompt}],
                    model=model,
                    temperature=0.9,
                    max_tokens=400,
                    max_retries=RetryConfig.QUICK_MAX_RETRIES,
                    call_name="VESSEL_CAST_LIST"
                )
            cast = self._read_vessel_cast(answer, num_options, occupations, cities)
        except Exception as e:
            self.logger.warning(f"Vessel cast list failed: {e}")
            cast = None
        if cast:
            self.logger.info("Vessel cast list: " + "; ".join(f"{r['occupation']} in {r['city']}" for r in cast))
        else:
            self.logger.warning("No usable Vessel cast list; the options are made without one")
        return cast

    @staticmethod
    def _read_vessel_cast(answer: Optional[str], num_options: int, occupations: List[str],
                          cities: List[str]) -> Optional[List[Dict[str, str]]]:
        """The cast list in the answer, checked like today's duplicate checks; None if it is not usable."""
        from json_utils import extract_and_parse_json

        def norm(text: str) -> str:
            text = " ".join(str(text or "").split()).strip().lower()
            return text[4:] if text.startswith("the ") else text

        data = extract_and_parse_json(answer or "")
        vessels = data.get("vessels") if isinstance(data, dict) else data
        if not isinstance(vessels, list) or len(vessels) < num_options:
            return None
        cast: List[Dict[str, str]] = []
        used_words: List[set] = []
        used_cities = set()
        for entry in vessels[:num_options]:
            if not isinstance(entry, dict):
                return None
            occupation = str(entry.get("occupation") or "").strip()
            city = str(entry.get("city") or "").strip()
            if not occupation or not city:
                return None
            if occupations:
                occupation = next((o for o in occupations if norm(o) == norm(occupation)), None)
                if occupation is None:
                    return None
            if cities:
                city = next((c for c in cities if norm(c) == norm(city)), None)
                if city is None:
                    return None
            words = set(occupation.lower().split())
            if any(words & used for used in used_words) or city.lower() in used_cities:
                return None  # a near-copy inside the cast list itself
            used_words.append(words)
            used_cities.add(city.lower())
            cast.append({"occupation": occupation, "city": city})
        return cast

    def _aim_s_factors_at_archetype(self, actor: UserActor, archetype: Dict[str, str]) -> Optional[UserActor]:
        """Round 3 of card #398: one call for S-Factors aimed at the archetype's targets.

        Returns the same Vessel with only those S-Factors, if they are valid (15 points,
        each 1-5) and meet the archetype; otherwise None (the Vessel is then made again).
        """
        client = getattr(self.creator_agent, 'client', None)
        if client is None:
            return None
        label = archetype.get('label', '')
        try:
            from openrouter_config import OpenRouterConfig, RetryConfig, robust_llm_call

            sheet = actor.sheet
            prompt = f"""You are a character designer for a reality simulation. Set the S-Factors of this Vessel (a person the User may choose to live as) so that they fit the archetype the Vessel was made for.

Character Profile:
- Name: {getattr(sheet, 'name', 'Unknown')}
- Occupation: {getattr(sheet, 'occupation', 'Unknown')}
- Personality: {getattr(sheet, 'personality_traits', {})}
- Goals: {getattr(sheet, 'goals', []) or []}
- Skills: {dict(getattr(sheet, 'skills', {}) or {})}

**ARCHETYPE (the S-Factors MUST meet these targets):**
- Archetype: {label}
{archetype.get('requirements', '')}

**MANDATORY S-FACTOR RULES - FOLLOW EXACTLY:**
1. **TOTAL POINTS: Must equal exactly 15 points across all five S-Factors**
2. **RANGE: Each S-Factor must be between 1-5 (no zeros allowed)**

S-Factor Meanings:
- Swiftness: Speed, agility, reflexes, dexterity
- Sociability: Charisma, leadership, social skills, influence
- Sturdiness: Physical strength, endurance, health, resilience
- Smarts: Intelligence, knowledge, reasoning, problem-solving
- Shadow: Stealth, cunning, deception, subterfuge

Respond with ONLY a valid JSON object with the keys swiftness, sociability, sturdiness, smarts and shadow. Double-check your math and the archetype targets before responding."""
            model = getattr(self.creator_agent, 'model', None) or OpenRouterConfig.get_model_for_role("scene_creation")
            # No parallel_calls.slot() here: this runs inside a counted run_together job, and a second slot could deadlock.
            answer = robust_llm_call(
                client=client,
                messages=[{"role": "user", "content": prompt}],
                model=model,
                temperature=0.2,
                max_tokens=300,
                max_retries=RetryConfig.QUICK_MAX_RETRIES,
                call_name="VESSEL_ARCHETYPE_S_FACTORS"
            )
            values = self._read_s_factors(answer)
            if values is None:
                return None
            aimed = self._with_s_factors(actor, values)
        except Exception as e:
            self.logger.warning(f"Archetype-aimed S-Factors failed: {e}")
            return None
        if not self._meets_archetype(aimed, label):
            return None
        self.logger.info(f"Vessel kept; S-Factors made again for archetype '{label}': {values}")
        return aimed

    @staticmethod
    def _read_s_factors(answer: Optional[str]) -> Optional[Dict[str, int]]:
        """Five S-Factors of 1-5 adding up to 15, from the answer; None if it has none."""
        from json_utils import extract_and_parse_json

        data = extract_and_parse_json(answer or "")
        if not isinstance(data, dict):
            return None
        values: Dict[str, int] = {}
        for factor in SFactorType:
            key = factor.name.lower()
            try:
                value = int(data.get(key))
            except (TypeError, ValueError):
                return None
            if not 1 <= value <= 5:
                return None
            values[key] = value
        return values if sum(values.values()) == 15 else None

    @staticmethod
    def _with_s_factors(actor: UserActor, values: Dict[str, int]) -> UserActor:
        """The same Vessel with other S-Factors: its sheet built again exactly as the creator builds it.

        Everything the creator put on the sheet is kept (name, age, occupation, faction, skills,
        endowments, personality, goals, inventory, city, year, shown endowments); only the
        S-Factors change, so anything the sheet works out from them is worked out again.
        """
        old = actor.sheet
        sheet = ActorSheet(
            name=old.name,
            age=int(getattr(old, 'age', 25) or 25),
            occupation=getattr(old, 'occupation', 'Traveler'),
            faction=getattr(old, 'faction', 'None'),
            s_factors=SFactors(**values),
            skills=dict(getattr(old, 'skills', {}) or {}),
            endowments=dict(getattr(old, 'endowments', {}) or {}),
            personality_traits=getattr(old, 'personality_traits', {}) or {},
            goals=list(getattr(old, 'goals', []) or []),
            inventory=list(getattr(old, 'inventory', []) or []),
            initial_money=None,
            location=getattr(old, 'location', 'Unknown'),
            is_user_actor=True,
            simulation_year=getattr(old, 'simulation_year', None),
        )
        revealed = getattr(old, 'revealed_endowments', None)
        if revealed:
            sheet.revealed_endowments = set(revealed)
        return UserActor(sheet)

    @staticmethod
    def _cast_note(cast: Dict[str, Any]) -> str:
        """The cast-list lines added to an option's prompt: its own role and the other Vessels' roles."""
        role = cast["role"]
        lines = [
            "**CAST LIST (these Vessels are being made at the same time; they must be clearly different people):**",
            f"- This Vessel: {role['occupation']} in {role['city']}",
        ]
        for other in cast["others"]:
            lines.append(f"- Another Vessel: {other['occupation']} in {other['city']}")
        lines.append("- Make this Vessel the role the cast list gives it. Do NOT give it the occupation, "
                     "a similar occupation, or the city of another Vessel.")
        return "\n".join(lines)

    @staticmethod
    def _option_keys(vessel_data: Dict[str, Any]):
        """(occupation, location, faction) of an option, lower-cased as the duplicate checks compare them."""
        sheet = vessel_data['actor'].sheet
        occupation_lower = sheet.occupation.lower()
        location = sheet.location if hasattr(sheet, 'location') else "Unknown"
        location_lower = location.lower()
        faction_val = getattr(sheet, 'faction', None) or getattr(sheet, 'affiliation', None) or 'None'
        faction_s = str(faction_val).strip() if faction_val is not None else 'None'
        return occupation_lower, location_lower, faction_s.lower()

    def _clashes_with_used(self, vessel_data, used_occupations, used_locations, used_factions,
                           allowed_factions, allowed_non_none_factions) -> bool:
        """Today's duplicate checks of an option against the options accepted before it."""
        occupation_lower, location_lower, faction_l = self._option_keys(vessel_data)
        if allowed_factions:
            if faction_l != 'none' and faction_l in used_factions and len(allowed_non_none_factions) > len(used_factions):
                return True
        for used_occ in used_occupations:
            used_words = set(used_occ.lower().split())
            new_words = set(occupation_lower.split())
            if len(used_words & new_words) > 0:
                return True
        return location_lower in used_locations

    def _mark_used(self, vessel_data, used_occupations, used_locations, used_factions) -> None:
        """Record an accepted option, as the accept step of each option always has."""
        occupation_lower, location_lower, faction_l = self._option_keys(vessel_data)
        used_occupations.add(occupation_lower)
        used_locations.add(location_lower)
        if faction_l and faction_l != 'none':
            used_factions.add(faction_l)
    
    def display_vessel_options(self, vessel_options: List[Dict[str, Any]]):
        """Display character options to the user with rich formatting"""
        
        print(f"\n{Color.HEADER}{'═' * 80}{Color.RESET}")
        print(f"{Color.HEADER}                    🎭 VESSEL SELECTION 🎭{Color.RESET}")
        print(f"{Color.HEADER}{'═' * 80}{Color.RESET}\n")
        
        num_options = len(vessel_options)
        vessels_word = "Vessel has" if num_options == 1 else "Vessels have"
        print(f"{Color.INFO}{num_options} {vessels_word} been found.{Color.RESET}")
        print(f"{Color.INFO}Choose which vessel to embody.{Color.RESET}\n")
        
        for idx, vessel_data in enumerate(vessel_options, 1):
            actor = vessel_data['actor']
            
            print(f"{Color.HEADER}{'─' * 80}{Color.RESET}")
            print(f"{Color.SUCCESS}[{idx}] {actor.sheet.name.upper()}{Color.RESET}")
            print(f"{Color.HEADER}{'─' * 80}{Color.RESET}\n")
            
            # Character identity with occupation category hint
            occupation = actor.sheet.occupation
            age = actor.sheet.age if hasattr(actor.sheet, 'age') else 30
            location = actor.sheet.location if hasattr(actor.sheet, 'location') else "Unknown"
            faction = getattr(actor.sheet, 'faction', None) or getattr(actor.sheet, 'affiliation', None) or "None"
            
            # Get this vessel's simulation year (each vessel can have its own year)
            # Only after selection will the chosen year become canonical
            year = actor.sheet.simulation_year if hasattr(actor.sheet, 'simulation_year') and actor.sheet.simulation_year else ActorSheet.get_simulation_year()
            
            print(f"{Color.INFO}Age:{Color.RESET} {age} • {Color.INFO}Location:{Color.RESET} {location}, {year}")
            print(f"{Color.INFO}Occupation:{Color.RESET} {occupation}")
            print(f"{Color.INFO}Faction:{Color.RESET} {faction}")
            
            # Personality
            if hasattr(actor.sheet, 'personality_traits'):
                personality = actor.sheet.personality_traits
                if isinstance(personality, dict):
                    internal = personality.get('internal', 'N/A')
                    external = personality.get('external', 'N/A')
                    print(f"{Color.INFO}Personality:{Color.RESET} {internal} / {external}")
            print()
            
            # S-Factors
            print(f"{Color.INFO}S-Factors:{Color.RESET}")
            from narrative_utils import get_narrative_descriptor
            for s_factor_type in SFactorType:
                value = vessel_data['s_factors'][s_factor_type.name]
                bar = "█" * value + "░" * (5 - value)
                descriptor = get_narrative_descriptor(value)
                print(f"  {s_factor_type.name.capitalize():12} [{bar}] {value} ({descriptor})")
            print()
            
            # Top Skills
            print(f"{Color.INFO}Key Skills:{Color.RESET}")
            sorted_skills = sorted(vessel_data['skills'].items(), key=lambda x: x[1], reverse=True)
            for skill_name, skill_value in sorted_skills[:5]:
                bar = "█" * skill_value + "░" * (5 - skill_value)
                descriptor = get_narrative_descriptor(skill_value)
                print(f"  {skill_name:20} [{bar}] {skill_value} ({descriptor})")
            print()
        
        print(f"{Color.HEADER}{'═' * 80}{Color.RESET}\n")
    
    def get_user_selection(self, vessel_options: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Get user's character selection via input"""
        
        while True:
            try:
                choice = input(f"{Color.INFO}Select your character [1-{len(vessel_options)}]: {Color.RESET}").strip()
                
                if not choice.isdigit():
                    print(f"{Color.ERROR}Please enter a number.{Color.RESET}")
                    continue
                
                choice_idx = int(choice) - 1
                
                if choice_idx < 0 or choice_idx >= len(vessel_options):
                    print(f"{Color.ERROR}Invalid selection. Choose 1-{len(vessel_options)}.{Color.RESET}")
                    continue
                
                selected_vessel = vessel_options[choice_idx]
                
                # Display selection
                print(f"\n{Color.SUCCESS}You have selected: {selected_vessel['name']}{Color.RESET}")
                print(f"{Color.INFO}Occupation: {selected_vessel['occupation']}{Color.RESET}")
                
                return selected_vessel
                    
            except KeyboardInterrupt:
                print(f"\n{Color.ERROR}Selection cancelled.{Color.RESET}")
                raise
            except Exception as e:
                print(f"{Color.ERROR}Error: {e}{Color.RESET}")
                continue
    
    def select_vessel(self) -> UserActor:
        """
        Main character selection flow
        
        Returns the selected UserActor
        """
        print(f"\n{Color.INFO}🎭 Generating character options...{Color.RESET}\n")
        
        # Generate three character options
        vessel_options = self.generate_vessel_options(num_options=3)
        
        if not vessel_options:
            raise RuntimeError("Failed to generate character options")
        
        # Display options
        self.display_vessel_options(vessel_options)
        
        # Get user selection
        selected_vessel = self.get_user_selection(vessel_options)
        
        # Set the canonical simulation year from the selected vessel
        # This is when the year becomes fixed for the entire simulation
        selected_actor = selected_vessel['actor']
        if hasattr(selected_actor.sheet, 'simulation_year') and selected_actor.sheet.simulation_year:
            ActorSheet.set_simulation_year(selected_actor.sheet.simulation_year)
            print(f"\n{Color.INFO}📅 Simulation year set to {selected_actor.sheet.simulation_year}{Color.RESET}")
        
        # Return the selected actor - memories will be created after session naming
        print(f"{Color.SUCCESS}✓ Your vessel awakens: {selected_vessel['name']}{Color.RESET}")
        
        return selected_actor
    
    def create_memories_for_actor(self, actor: UserActor = None, prepared: Optional[Dict[str, Any]] = None):
        """
        Public method to create initial memories for an actor.
        Called after session naming is complete.

        ``prepared`` is prepare_memories_for_actor(actor), read earlier: the faster start
        (card #398) writes the memories in the background and passes only that, so the
        background work never reads the actor sheet while the main thread changes it.
        """
        if prepared is None:
            prepared = self.prepare_memories_for_actor(actor)
        self._create_initial_memories(prepared)
        print(f"{Color.SUCCESS}✓ Ready to begin{Color.RESET}\n")

    def prepare_memories_for_actor(self, actor: UserActor) -> Dict[str, Any]:
        """Everything the initial memories read from the actor sheet, read now.

        The prompts are built here, so the memory writing itself does not touch the sheet.
        A failure is kept and reported by the memory writing, as before.
        """
        try:
            return {
                "actor_name": actor.sheet.name,
                "personality_prompt": self._build_personality_prompt(actor),
                "backstory": self._build_backstory(actor),
                "location": getattr(actor.sheet, 'location', 'Unknown') or 'Character Background',
                "error": None,
            }
        except Exception as e:
            return {"error": e}
    
    def _create_initial_memories(self, prepared: Dict[str, Any]):
        """
        Create initial memories for the selected UA using InternalVoiceCreatorAgent.
        
        This generates 2 memories per category (15 categories = 30 memories) based on
        the actor's personality, backstory, and occupation. Uses RAG to ground memories
        in the worldbuilding context.
        
        Categories: family, job, friends, trauma, achievement, relationship, location,
        childhood, education, loss, hobbies, beliefs, secrets, fears, dreams

        ``prepared`` comes from prepare_memories_for_actor(): this method does not read the actor sheet.
        """
        if not INTERNAL_VOICE_AVAILABLE:
            self.logger.warning("InternalVoiceCreatorAgent not available - skipping initial memory creation")
            return
        
        try:
            if prepared.get("error") is not None:
                raise prepared["error"]
            actor_name = prepared["actor_name"]
            print(f"\n{Color.INFO}🧠 Generating initial memories for {actor_name}...{Color.RESET}")
            
            # Create the internal voice creator agent with RAG for worldbuilding-grounded memories
            voice_creator = InternalVoiceCreatorAgent(
                storage_directory=self.storage_directory,
                rag_system=self.rag_system
            )
            
            # Personality prompt and backstory, built from the actor sheet by prepare_memories_for_actor()
            personality_prompt = prepared["personality_prompt"]
            backstory = prepared["backstory"]
            
            # Generate initial memories
            memories = voice_creator.create_initial_memories(
                actor_name=actor_name,
                personality_prompt=personality_prompt,
                backstory=backstory
            )
            
            if memories:
                # Count total memories created (handle both list and string formats)
                total_memories = 0
                for mems in memories.values():
                    if isinstance(mems, list):
                        total_memories += len(mems)
                    elif mems:  # String or other truthy value counts as 1
                        total_memories += 1
                categories_with_memories = len([c for c, m in memories.items() if m])
                
                print(f"{Color.SUCCESS}✓ Created {total_memories} memories across {categories_with_memories} categories{Color.RESET}")
                
                # Show a sample memory
                for category, mems in memories.items():
                    if mems:
                        # Handle case where mems is a string instead of a list
                        if isinstance(mems, str):
                            sample = mems[:60]
                        elif isinstance(mems, list) and len(mems) > 0:
                            first_mem = mems[0]
                            if isinstance(first_mem, dict):
                                sample = first_mem.get('content', str(first_mem))[:60]
                            else:
                                sample = str(first_mem)[:60]
                        else:
                            continue
                        print(f"{Color.SYSTEM}  Sample ({category}): \"{sample}...\"{Color.RESET}")
                        break
                
                # CRITICAL: Also save to KeyMemoriesSystem for the 'memories' command
                try:
                    from key_memories_system import get_key_memories, MemoryCategory, MemoryImportance
                    key_mem_system = get_key_memories()
                    
                    # Map category names to MemoryCategory enum
                    category_map = {
                        'family': MemoryCategory.RELATIONSHIP,
                        'job': MemoryCategory.DISCOVERY,
                        'friends': MemoryCategory.RELATIONSHIP,
                        'trauma': MemoryCategory.LOSS,
                        'achievement': MemoryCategory.ACHIEVEMENT,
                        'relationship': MemoryCategory.RELATIONSHIP,
                        'location': MemoryCategory.LOCATION,
                        'childhood': MemoryCategory.RELATIONSHIP,
                        'education': MemoryCategory.DISCOVERY,
                        'loss': MemoryCategory.LOSS,
                        'hobbies': MemoryCategory.DISCOVERY,
                        'beliefs': MemoryCategory.DISCOVERY,
                        'secrets': MemoryCategory.DISCOVERY,
                        'fears': MemoryCategory.LOSS,
                        'dreams': MemoryCategory.ACHIEVEMENT
                    }
                    
                    actor_tag = actor_name.lower().replace(" ", "_").replace("'", "").replace('"', '')
                    saved_count = 0
                    
                    for category, mems in memories.items():
                        mem_category = category_map.get(category, MemoryCategory.DISCOVERY)
                        
                        # Normalize mems to a list
                        if isinstance(mems, str):
                            mems_list = [{"content": mems, "emotional_tone": "neutral"}]
                        elif isinstance(mems, list):
                            mems_list = mems
                        else:
                            continue
                        
                        for mem in mems_list:
                            # Handle both dict and string formats
                            if isinstance(mem, dict):
                                content = mem.get('content', '')
                            else:
                                content = str(mem) if mem else ''
                            if content:
                                # Create a title from the first few words
                                title = content[:50].rsplit(' ', 1)[0] + "..." if len(content) > 50 else content
                                
                                # Get emotional tone if available
                                emotional_tone = mem.get('emotional_tone', 'neutral') if isinstance(mem, dict) else 'neutral'
                                
                                # Get actor's location for the memory
                                location = prepared["location"]
                                
                                key_mem_system.create_memory(
                                    title=f"{category.title()}: {title}",
                                    description=content,
                                    full_narrative=content,  # Use content as full narrative for initial memories
                                    category=mem_category,
                                    importance=MemoryImportance.NOTABLE,
                                    location=location,
                                    actors_involved=[actor_name],
                                    tags=[actor_tag, "character_background", category, "initial_memory"],
                                    emotional_tone=emotional_tone
                                )
                                saved_count += 1
                    
                    if saved_count > 0:
                        print(f"{Color.SUCCESS}✓ Saved {saved_count} memories to key memory system{Color.RESET}")
                        
                except Exception as km_error:
                    self.logger.warning(f"Could not save to KeyMemoriesSystem: {km_error}")
            else:
                print(f"{Color.WARNING}⚠️ No memories generated{Color.RESET}")
                
        except Exception as e:
            self.logger.error(f"Failed to create initial memories: {e}")
            print(f"{Color.WARNING}⚠️ Memory generation failed: {e}{Color.RESET}")
    
    def _build_personality_prompt(self, actor: UserActor) -> str:
        """Build a personality prompt from the actor's sheet for memory generation"""
        sheet = actor.sheet
        
        parts = [f"**CHARACTER:** {sheet.name}"]
        
        # Add occupation
        if hasattr(sheet, 'occupation') and sheet.occupation:
            parts.append(f"**OCCUPATION:** {sheet.occupation}")
        
        # Add age
        if hasattr(sheet, 'age') and sheet.age:
            parts.append(f"**AGE:** {sheet.age}")
        
        # Add personality traits
        if hasattr(sheet, 'personality_traits') and sheet.personality_traits:
            internal = sheet.personality_traits.get('internal', '')
            external = sheet.personality_traits.get('external', '')
            if internal:
                parts.append(f"**INTERNAL PERSONALITY:** {internal}")
            if external:
                parts.append(f"**EXTERNAL PERSONALITY:** {external}")
        
        # Add OCEAN if available
        if hasattr(sheet, 'ocean') and sheet.ocean:
            ocean_str = ", ".join(f"{k}: {v}" for k, v in sheet.ocean.items())
            parts.append(f"**OCEAN:** {ocean_str}")
        
        # Add MBTI if available
        if hasattr(sheet, 'mbti') and sheet.mbti:
            parts.append(f"**MBTI:** {sheet.mbti}")
        
        # Add goals
        if hasattr(sheet, 'goals') and sheet.goals:
            goals_str = ", ".join(sheet.goals[:3])
            parts.append(f"**GOALS:** {goals_str}")
        
        return "\n".join(parts)
    
    def _build_backstory(self, actor: UserActor) -> str:
        """Build a backstory summary from available actor information"""
        sheet = actor.sheet
        parts = []
        
        # Add location context
        if hasattr(sheet, 'location') and sheet.location:
            parts.append(f"Lives/works in {sheet.location}.")
        
        # Add occupation context
        if hasattr(sheet, 'occupation') and sheet.occupation:
            parts.append(f"Works as a {sheet.occupation}.")
        
        # Add age context
        if hasattr(sheet, 'age') and sheet.age:
            parts.append(f"Is {sheet.age} years old.")
        
        # Add any existing backstory
        if hasattr(sheet, 'backstory') and sheet.backstory:
            parts.append(sheet.backstory)
        
        # Use simulation year if available, otherwise generic fallback
        if not parts:
            sim_year = ActorSheet.get_simulation_year() if hasattr(ActorSheet, 'get_simulation_year') else None
            if sim_year:
                return f"A person living their life in {sim_year}."
            else:
                return "A person living their everyday life."
        return " ".join(parts)


def create_vessel_selection_system(creator_agent, storage_directory: Path, rag_system=None) -> VesselSelectionSystem:
    """Factory function to create vessel selection system"""
    return VesselSelectionSystem(creator_agent, storage_directory, rag_system)

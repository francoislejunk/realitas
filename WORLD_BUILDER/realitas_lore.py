"""
Realitas Lore - All worldbuilding content for Realitas Neo

EASY EDITING GUIDE:
1. Find the section you want to edit (SETTING, LOCATIONS, OCCUPATIONS, etc.)
2. Edit the content in that section
3. Run: python realitas_lore.py
4. Done!

This file contains ONLY lore content. The RAG system is in worldbuilding_rag.py
"""

from pathlib import Path
from typing import List, Dict, Any
import os
import sys

# Add parent directory to path for standalone execution
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent.parent))

from WORLD_BUILDER.worldbuilding_rag import WorldbuildingCategory, WorldbuildingRAGSystem


def _resolve_storage_path(storage_dir: str = "") -> Path:
    sd = (storage_dir or "").strip()
    if sd:
        return Path(sd)

    env = os.getenv("REALITAS_RAG_STORAGE_DIR", "").strip()
    if env:
        return Path(env)

    return Path("./simulation_data/worldbuilding_rag")


def _build_explicit_goal_library(*, actor_type: str, count: int) -> str:
    actor_type_s = (actor_type or "").strip().lower()
    n = int(count)
    if n <= 0:
        return ""

    if actor_type_s == "ua":
        verbs = [
            "Pay off",
            "Find",
            "Save up",
            "Win back",
            "Get to the bottom of",
            "Help",
            "Recover",
            "Pass",
            "Expose",
            "Get proper care for",
        ]
        focuses = [
            "your credit card debt",
            "a better-paid job",
            "a deposit for a flat",
            "the trust of an old friend",
            "a story nobody else will report",
            "a neighbour in trouble",
            "a stolen phone",
            "an important exam",
            "a landlord who cheats his tenants",
            "a sick parent",
        ]
        locales = [
            "over the next few weeks",
            "this month",
            "before the summer",
            "in the next few days",
            "by the end of the year",
            "this week",
            "before next winter",
            "in the coming months",
            "by next payday",
            "as soon as you can",
        ]
        constraints = [
            "without telling your family",
            "without losing your job",
            "without borrowing more money",
            "without breaking the law",
            "without anyone getting hurt",
            "while keeping your head down",
            "before someone else does",
            "on top of your usual work",
            "with help from people you trust",
            "without making new enemies",
        ]

        lines: List[str] = []
        i = 0
        while len(lines) < n:
            v = verbs[i % len(verbs)]
            f = focuses[(i // 1) % len(focuses)]
            l = locales[(i // 2) % len(locales)]
            c = constraints[(i // 3) % len(constraints)]
            lines.append(f"{v} {f} {l} {c}.")
            i += 1
        return "\n".join([f"- {ln}" for ln in lines[:n]])

    if actor_type_s == "nua":
        verbs = [
            "Keep",
            "Pay",
            "Hold on to",
            "Pay back",
            "Get",
            "Keep",
            "Find",
            "Stay out of",
            "Make",
            "Save",
        ]
        focuses = [
            "the family fed",
            "the rent on time",
            "a steady job",
            "money owed to a relative",
            "a sick child to a doctor",
            "a small business afloat",
            "a cheaper place to live",
            "trouble with the police",
            "a few friends in a new city",
            "enough for a holiday",
        ]
        locales = [
            "this month",
            "over the next few weeks",
            "this week",
            "before the summer",
            "in the coming months",
            "by next payday",
            "by the end of the year",
            "in the next few days",
            "before next winter",
            "as soon as possible",
        ]
        constraints = [
            "without asking for help",
            "despite rising prices",
            "without missing a shift",
            "without taking on more debt",
            "while working long hours",
            "without anyone at work finding out",
            "before the landlord loses patience",
            "on a small wage",
            "while caring for family",
            "without cutting corners",
        ]

        lines: List[str] = []
        i = 0
        while len(lines) < n:
            v = verbs[i % len(verbs)]
            f = focuses[(i // 1) % len(focuses)]
            l = locales[(i // 2) % len(locales)]
            c = constraints[(i // 3) % len(constraints)]
            lines.append(f"{v} {f} {l} {c}.")
            i += 1
        return "\n".join([f"- {ln}" for ln in lines[:n]])

    verbs = [
        "Grow",
        "Win",
        "Close",
        "Protect",
        "Buy",
        "Keep",
        "Get",
        "Collect",
        "Push out",
        "Hold",
    ]
    focuses = [
        "the business",
        "the next local election",
        "an important case",
        "the family's reputation",
        "another property",
        "a scandal out of the papers",
        "a better deal for the workers",
        "a debt that is overdue",
        "a rival in the neighbourhood",
        "the community together",
    ]
    locales = [
        "this year",
        "over the coming months",
        "before the summer",
        "this month",
        "in the next few weeks",
        "before the end of the financial year",
        "this week",
        "before next winter",
        "by the next council meeting",
        "as quickly as possible",
    ]
    constraints = [
        "without drawing press attention",
        "without upsetting important people",
        "while keeping the books clean",
        "without the police getting involved",
        "before a rival makes a move",
        "without losing loyal staff",
        "while staying within the law",
        "without showing weakness",
        "without breaking old promises",
        "without making enemies you cannot afford",
    ]

    lines: List[str] = []
    i = 0
    while len(lines) < n:
        v = verbs[i % len(verbs)]
        f = focuses[(i // 1) % len(focuses)]
        l = locales[(i // 2) % len(locales)]
        c = constraints[(i // 3) % len(constraints)]
        lines.append(f"{v} {f} {l} {c}.")
        i += 1
    return "\n".join([f"- {ln}" for ln in lines[:n]])


# ============================================================================
# SIMULATION CONFIGURATION
# ============================================================================

# Time period for the simulation - describes the era for worldbuilding
# The UA Creator will select a specific year within this period
# That year then becomes the canonical simulation year for everything else
TIME_PERIOD_START_YEAR = 2025
TIME_PERIOD_END_YEAR = 2025
TIME_PERIOD = f"Distortia, {TIME_PERIOD_START_YEAR}-{TIME_PERIOD_END_YEAR}"

# ============================================================================
# SETTING
# ============================================================================

SETTING_TIME_PERIOD = f"""
TIME PERIOD: {TIME_PERIOD}

Distortia is a reality simulation of our own real world in early 2025. Everyday life works the way it really does: people go to work, pay rent, use smartphones and the internet, catch buses, fall in love, argue and get into trouble.

Distortia rules:
- Countries and cities keep their real names and real geography.
- Real public people, organisations and brands appear under a bent but instantly recognisable name (for example Donald Trump becomes David Troump, and Coca-Cola becomes Cookie Cola).
- Technology exists only if it has been shown working at least once in a real lab or public demonstration.
- Strange events, including the rare ability people call EmpCog, exist only as rare cases reported by credible witnesses, at the strength reported, and are never fully explained.
- No invented factions, cities or history. History up to early 2025 is real history.
- Most day-to-day detail is left to common knowledge of real life in early 2025.

NOTE: The specific simulation year is determined by the User Actor's creation and stored in their actor sheet. All other systems should reference the UA's year for temporal consistency.
"""

SETTING_TONE = """
Grounded, realistic and adult. Distortia feels like real life in early 2025: ordinary and busy, sometimes funny, sometimes harsh.
Atmosphere:
- Stakes are personal and concrete: money, work, rent, health, family, friendships, reputation and the law.
- Danger comes from real things: crime, accidents, debt, illness, bad bosses and violent people.
- Most people are decent, tired and busy; few are heroes or villains.
- Technology is ordinary: phones, apps, bank cards and cameras on every street.
- Strange events are rare, reported by credible witnesses, and never fully explained.

"""

SETTING_GEOGRAPHY = """
Distortia geography: the real world of early 2025.

- Every continent, country, city, street and landmark is where it really is, with its real name.
- Weather, seasons, time zones and distances are real: early 2025 is winter in the northern half of the world and summer in the southern half.
- Cities have their real mix of rich and poor districts, suburbs, industrial areas, parks and transport.
- Travel works as it really does: walking, bikes, buses, trains, taxis, cars and planes, with real travel times and costs.
- Use common knowledge of a place; do not invent districts, cities or borders.
"""

SETTING_SUPERNATURAL = """
Distortia is the real world, so almost everything has an ordinary explanation.

- Strange events happen only rarely, and only as cases reported by credible witnesses (doctors, police officers, scientists, sober and trusted people).
- Such an event is shown at exactly the strength it was reported, and it is never fully explained.
- EmpCog is one of these rare cases: a few people are reported to sense other people's feelings and intentions unusually accurately. It is rare, unproven and widely doubted. It is never a job, never a group's default and never an ordinary goal.
- Most people have never seen anything strange and do not believe in it.
- There are no monsters, ghosts, curses or other species.
"""


BEINGS_OVERVIEW = """
Beings of Distortia (early 2025):

**Humans:**
- All the real people of the world, from every country, class, age and background.
- Everyone is an ordinary human being with ordinary needs, habits and limits.

**Animals:**
- Real animals only: pets, strays, pigeons, farm animals and wildlife.

**Machines:**
- Computers, apps, AI chatbots and robots are tools, not people.

**Core Rule for Simulation:**
- Everyone behaves like a real person in early 2025. There are no other species.
"""


FACTIONS_ORGANIZATIONS_OVERVIEW = """
Groups and Organisations in Distortia (early 2025):

- Governments, councils, courts, police forces and armies of the real countries.
- Companies of every size, from corner shops to big corporations (real brands appear under a bent name, such as Cookie Cola).
- Trade unions, churches, mosques, temples, synagogues, charities, sports clubs and neighbourhood groups.
- Criminal gangs and organised crime, as they really operate in each place.
- Newspapers, TV channels, news websites and social media.

**Core Rule for Simulation:**
- Only real kinds of groups exist. Do not invent secret orders, factions or conspiracies.
"""


EXPANSION_SEEDS_OVERVIEW = """
Story Hooks for Distortia (early 2025):

- The landlord announces a big rent increase and the tenants start talking about fighting it. Potential Gain: lower rent, or allies among the neighbours.
- A wallet full of cash turns up on the bus, with an ID card inside. Potential Gain: a reward, a favour owed, or trouble.
- A friend owes money to a loan shark and asks for help. Potential Gain: a loyal friend, or a new enemy.
- A local business offers cash-in-hand work, no questions asked. Potential Gain: money and contacts, with a risk of trouble with the law.
- A neighbour goes missing and the police seem uninterested. Potential Gain: answers, and trust in the neighbourhood.
- An employer cuts corners on safety and a worker gets hurt. Potential Gain: justice, a payout or a new job.
- A sober, trusted witness swears they saw something strange happen nearby. Potential Gain: a mystery to follow, which may well have an ordinary answer.

Core Rule for Simulation:
- Hooks are ordinary early-2025 situations that give a person something to want and pursue: money, safety, respect, love or answers.
"""


# ============================================================================
# LOCATIONS
# ============================================================================

LOCATIONS_URBAN = """
Typical Urban Locations in Distortia (early 2025):

**Daily Life:**
- Apartment blocks, terraced houses, shared flats and hostels.
- Corner shops, supermarkets, launderettes, cafes, takeaways and pubs.
- Bus stops, train and metro stations, taxi ranks and busy high streets.

**Work & Commerce:**
- Offices, shops, restaurants, warehouses, building sites and street markets.
- Banks, cash machines, pawn shops and money transfer shops.

**Public Services:**
- Hospitals, clinics, pharmacies, police stations, courts, schools, universities and libraries.

**Night & Leisure:**
- Bars, nightclubs, cinemas, gyms, parks and sports grounds.
- Quiet back streets, alleys and car parks after dark.
"""

LOCATIONS_SUBURBAN = """
Typical Suburban Locations in Distortia (early 2025):

**Housing:**
- Streets of family houses with small gardens, social housing estates, and gated streets in richer areas.

**Gathering and Commerce:**
- Retail parks, petrol stations, shopping centres, churches, community centres and school gates.

**Edges and Infrastructure:**
- Motorways, ring roads, railway lines, industrial estates, car parks and patches of waste ground.
"""

LOCATIONS_SPECIFIC = """
**Key Locations of Power:**
- Town halls and council offices, where local decisions, licences and planning permission are made.
- Police headquarters and courts.
- Bank branches and the head offices of big companies.
- Newspaper and TV offices.
- The offices of big landlords and property firms.
- Back rooms of bars, gyms or garages where local crime bosses do business.
"""


# ============================================================================
# OCCUPATIONS
# ============================================================================

OCCUPATIONS_UA = """
Jobs a user actor can start with in Distortia (early 2025):
- The Delivery Rider: rides a bike or scooter delivering food orders from an app.
- The Night-Shift Nurse: works nights on a busy hospital ward.
- The Freelance Journalist: chases local stories and sells them to news sites.
- The Bartender: runs the bar in a busy pub or club.
- The Paramedic: answers emergency calls with an ambulance crew.
- The Private Investigator: takes cases the police will not touch.
- The Car Mechanic: repairs cars in a small local garage.
- The Junior Lawyer: handles small cases at a busy law firm.
- The Line Cook: cooks on the line in a restaurant kitchen.
- The Software Developer: writes code for a company or as a freelancer.
- The Secondary School Teacher: teaches teenagers at a local school.
- The Police Officer: patrols the streets and answers emergency calls.
- The Estate Agent: rents out and sells flats and houses.
- The University Student: studies, works part-time and shares a flat.
"""

OCCUPATIONS_MNUA = """
Important recurring people in Distortia (early 2025):
- The Local Business Owner: runs a shop, restaurant or small firm and knows everyone.
- The City Councillor: an elected local politician with favours to trade.
- The Police Detective: investigates serious crimes in the city.
- The Hospital Doctor: a senior doctor at the local hospital.
- The Landlord: owns several flats and houses in the area.
- The Newspaper Editor: decides what the local paper prints.
- The Union Leader: speaks for the workers at a big local employer.
- The Bank Manager: decides who gets a loan.
- The Nightclub Owner: runs a popular club and hears every rumour.
- The Crime Boss: controls a local gang and its rackets.
- The Parish Priest: leads a local church and its community.
- The School Principal: runs a large local school.
"""

OCCUPATIONS_NUA = """
Everyday people in Distortia (early 2025):
- The Market Vendor: sells fruit, clothes or phone cases from a market stall.
- The Shop Cashier: works the till at a supermarket or corner shop.
- The Waiter: serves tables in a cafe or restaurant.
- The Barista: makes coffee in a busy coffee shop.
- The Bus Driver: drives a city bus route.
- The Taxi Driver: drives a cab or works for a ride app.
- The Security Guard: watches a shop, office or building site.
- The Cleaner: cleans offices, homes or hospitals.
- The Construction Worker: works on building sites.
- The Office Clerk: handles paperwork and emails in an office.
- The Pharmacist: runs the counter at a local pharmacy.
- The Hairdresser: cuts hair in a local salon.
- The Postal Worker: sorts and delivers letters and parcels.
- The Warehouse Worker: picks and packs orders in a warehouse.
- The Street Musician: plays for coins on busy streets.
- The Retiree: retired, with time to watch the neighbourhood.
"""

# ============================================================================
# USER ACTOR (UA) GENERATION - The User Character
# ============================================================================

UA_GENERATION = f"""
User Actor Generation Guidelines for Distortia ({TIME_PERIOD})

**ROLE:** The User Actor is the user's character - the protagonist living their own life in Distortia, the real world of early 2025. The UA is an ordinary adult with a job, a home, people they care about and problems to solve.

**NAME CONVENTIONS:**
- Real first and last names that fit the character's country and background.
- No titles or epithets unless the job gives one (Dr, Officer).

**AGE RANGE:** 18-55 years old
- 18-25: Student or early in working life, little money, lots of energy
- 26-40: Established in work, with responsibilities and some savings or debts
- 41-55: Experienced, with family, a career and a past

**STARTING STATUS VALUES:**
- Stamina: 3-4 (Healthy adult)
- Spirit: 2-4 (Coping with ordinary pressures)
- Supply: 2-3 (Paycheck to paycheck, or a little better)

**SKILL DISTRIBUTION:**
- 2-3 skills at level 2-3 (competent in their occupation)
- 1-2 skills at level 1 (secondary abilities)
- Remaining skills at 0 (untrained)
- Skills should reflect occupation and backstory

**SUPER ABILITIES (0-1 typical):**
Most UAs have none. A UA may have 0-1 of these exceptional human talents called "Endowments":
- Physical: Exceptional Strength (lifts and carries more than most people), Exceptional Endurance (keeps going long after others tire)
- Mental: Exceptional Memory (remembers faces and numbers), Exceptional Analysis (spots patterns quickly)
- Social: Exceptional Charisma (people trust them easily), Exceptional Empathy (reads moods well)
- Technical: Exceptional Repair (can fix almost anything), Exceptional Improvisation (makes do with what is at hand)

**PERSONALITY:**
- Internal trait: How they think (Idealist, Cynic, Survivor, Pragmatist, Worrier, Dreamer, Rebel, Protector).
- External trait: How they act (Charmer, Joker, Professional, Loner, Hothead, Peacemaker, Show-off, Mentor).

**INVENTORY (Starting):**
- Everyday things a real person carries
- One or two items tied to their job
- A personal keepsake tied to their past

Examples:
- A smartphone with a cracked screen
- Keys to their flat and a bike lock
- A wallet with a bank card, ID and a little cash
- Work items such as a stethoscope, a press card or a toolkit
- An old photo or a ring that means a lot to them
"""

# ============================================================================
# NON-USER ACTOR (NUA) GENERATION - Sentient beings the player interacts with
# ============================================================================

NUA_GENERATION = f"""
Non-User Actor Generation Guidelines for Distortia ({TIME_PERIOD})

**DEFINITION:** NUAs (Non-User Actors) are ANY sentient beings that are not controlled by the user.
This includes but is NOT limited to:
- **Humans:** The people of the real world in early 2025, of every job, age and background.
- **Animals:** Pets, strays, pigeons, police dogs and other real animals.

**KEY CRITERIA FOR NUA STATUS:**
1. **Intelligence:** Capable of processing information and making decisions
2. **Autonomy:** Can act independently without direct user control
3. **Sentience:** Has subjective experiences, awareness, or consciousness

**ROLE:** NUAs interact with the UA as independent agents with their own goals and motivations.

**NAME CONVENTIONS:**
- Real first and last names that fit the person's country and background.
- Titles only where real life uses them (Dr, Officer, Father, Councillor).

**AGE RANGE:** 18-65+ years (full spectrum of society)
- 18-25: Students, young workers, people starting out
- 26-40: Core workforce, young parents
- 41-55: Experienced workers, managers, business owners
- 56+: Older workers and retirees

**STATUS VALUES (vary by role):**
- Authority figures: Higher Supply (3-5), variable Spirit
- Workers: Stamina 3-4, Supply 2-3, Spirit varies
- Marginalized: Lower across the board (1-2)
- Sympathy toward UA: Starts at 0 (stranger) unless backstory connects them

**SKILL DISTRIBUTION:**
- Should reflect their occupation and role in the story
- Authority figures: Higher bureaucracy, intimidation
- Workers: Physical skills, technical skills
- Specialists: One area of expertise at 3-4

**NUA ARCHETYPES:**
- **The Bureaucrat:** The clerk who knows the rules and the paperwork.
- **The Informant:** The person who hears everything and trades gossip.
- **The Enforcer:** The bouncer, guard or police officer who keeps order.
- **The Sympathizer:** The kind neighbour or volunteer who helps people.
- **The Victim:** Someone in trouble who needs help.
- **The Opportunist:** The hustler always looking for a deal.
- **The True Believer:** The activist or devout person driven by a cause.
- **The Survivor:** The tough, practical person who gets by.

**PERSONALITY COMBINATIONS:**
- Cynical + Professional: Knows system is broken but follows rules
- Idealistic + Assertive: Fights for change, speaks truth to power
- Resigned + Submissive: Broken by system, just survives
- Pragmatic + Friendly: Builds networks, trades favors
- Fearful + Obedient: Terrified of consequences, compliant
- Ambitious + Aggressive: Climbing social ladder, will step on others

**SYMPATHY DYNAMICS:**
- Starts at 0 for strangers
- Can shift based on UA actions (+/- based on help/harm)
- Some NUAs have preset biases (hostile to certain classifications)
- Relationships develop over repeated interactions

**INVENTORY:**
- Appropriate to their role and status: belongings reflect their circumstances
- Authority figures: suits, ID badges, good phones and car keys
- Workers: work clothes, a cheap phone, tools of their trade and a little cash
- Criminals: burner phones, cash, and sometimes a knife

Examples:
- A smartphone, keys and a bank card
- A uniform and a name badge
- A delivery bag or a toolbox
"""

# ============================================================================
# MAJOR NON-USER ACTOR (MNUA) GENERATION - Important recurring characters
# ============================================================================

MNUA_GENERATION = f"""
Major Non-User Actor Generation Guidelines for Distortia ({TIME_PERIOD})

**DEFINITION:** MNUAs (Major Non-User Actors) are important recurring actors who play
significant roles in the UA's life. They have UA-level complexity and depth. They are ordinary people of early 2025 with more money, power, influence or shared history with the UA than most.

**MNUA vs NUA DISTINCTION:**
- **NUA:** Standard NUAs - background actors, one-time interactions, minor roles
- **MNUA:** Major actors - recurring presence, deep backstory, narrative significance. Their power is real-world power: money, position, connections, knowledge or force.

**CREATION PATHWAYS:**
1. **Direct Creation:** Designed as MNUA from the start (antagonists, mentors, key allies)
2. **Graduation:** NUA promoted to MNUA after meeting criteria:
   - 5+ direct interactions with UA
   - 3+ scene appearances
   - Significant relationship change (sympathy +/- 2)
   - At least one significant event involving them

**ENHANCED POINT ALLOCATION:**
- MNUAs receive SAME or MORE creation points than UAs (30+ base points)
- Extra 5 points for enhanced depth
- Can draw from Vessel/UA data pools for richer characterization

**MNUA ARCHETYPES:**
- **The Mentor:** Guides UA, provides wisdom, may have hidden agenda
- **The Rival:** Competes with UA for the same job, money, person or turf
- **The Ally:** Reliable support, shared goals, emotional investment
- **The Antagonist:** Opposes UA, creates obstacles, may be sympathetic
- **The Love Interest:** Romantic potential, emotional stakes, vulnerability
- **The Betrayer:** Trusted figure who turns, creates dramatic tension
- **The Wildcard:** Unpredictable, shifts allegiances, keeps UA guessing

**RECURRING ROLES:**
- ally: Supports UA, provides resources/information
- rival: Competes with UA, creates healthy tension
- mentor: Guides and teaches UA
- antagonist: Opposes UA's goals
- contact: Provides information or access
- dependent: Relies on UA, creates responsibility
- authority: Has power over UA's situation

**TENSION MODIFIERS:**
MNUAs affect difficulty scaling based on their role:
- Antagonist: tension_modifier > 1.0 (increases difficulty)
- Ally: tension_modifier < 1.0 (decreases difficulty)
- Rival: tension_modifier = 1.0-1.2 (slight increase)
- Mentor: tension_modifier = 0.8-1.0 (slight decrease)

**RELATIONSHIP SIGNIFICANCE (0-10):**
- 0-2: Minor recurring character
- 3-5: Moderate importance
- 6-8: Major importance
- 9-10: Central to UA's story

**MNUA-SPECIFIC TRAITS:**
- **Narrative Hook:** What draws them into UA's story repeatedly
- **Unfinished Business:** What keeps their story arc open
- **Character Growth:** How they change over time
- **Secrets:** What they're hiding (revealed over time)
- **Vulnerability:** What can be used against them

**PERSONALITY DEPTH:**
MNUAs should have:
- Clear internal motivation (what drives them)
- Core fear (what they avoid)
- Core desire (what they want most)
- Moral complexity (not purely good or bad)
- Contradictions (internal conflicts)

**S-TRAIT OUTLIERS:**
MNUAs should have 2-3 S-trait outliers (values of 1, 2, 4, or 5) that define their presence:
- Sturdiness outliers: Physical presence (hulking, frail)
- Smart outliers: Mental acuity (brilliant, simple)
- Swiftness outliers: Speed/reflexes (lightning-fast, sluggish)
- Sociability outliers: Social presence (magnetic, withdrawn)
- Shadow outliers: Trustworthiness vibe (sinister, guileless)

**SUPER ABILITIES (0-1 typical):**
- Most MNUAs have none; a few have one exceptional human talent
- Physical: Exceptional Strength, Exceptional Speed, Exceptional Endurance
- Mental: Exceptional Memory, Exceptional Analysis, Exceptional Focus
- Social: Exceptional Charisma, Exceptional Intimidation, Exceptional Deception
- Technical: Exceptional Repair, Exceptional Operation, Exceptional Precision

**INVENTORY:**
- More detailed than standard NUAs
- Signature items that define them
- Items with narrative significance
- Potential plot hooks in their belongings

Examples:
- A car, keys to an office and a second phone
- A ledger, a contract or a USB stick with something to hide
- An expensive watch, or a cheap one they never replace
"""


# ============================================================================
# INANIMATE NON-USER ACTOR (INUA) GENERATION - Objects and interactables
# ============================================================================

INUA_GENERATION = f"""
Inanimate Non-User Actor Generation Guidelines for Distortia ({TIME_PERIOD})

**ROLE:** INUAs are significant inanimate actors that actively influence other actors through physical, environmental, or systemic interactions. In Distortia they are the ordinary objects, machines and hazards of early 2025.

**INUA CATEGORIES:**

**Active Defense Systems:**
- Burglar alarms, CCTV cameras, security doors and keypad locks
- Weapons people really carry: knives, bats, pepper spray, and guns where they are legal or smuggled

**Medical & Biological Apparatus:**
- Defibrillators, first aid kits, medicines and syringes
- Infectious illness such as flu or a stomach bug

**Energy & Power Systems:**
- Exposed wiring, fuse boxes, gas cookers and boilers
- Power cuts that kill the lights, the lifts and the phone signal

**Environmental Hazards:**
- Fire and smoke, floods, ice, heat waves and storms
- Broken glass, wet floors and unlit stairs

**Machinery & Industrial Equipment:**
- Cars, vans, buses and scooters in traffic
- Forklifts, cranes, scaffolding and power tools

**Advanced Hazards:**
- Delivery drones, faulty lifts, automatic doors and anything run by an app that can fail or be hacked

**INUA PROPERTIES:**

**Condition:**
- Functional: Works as intended
- Damaged: Partially working, may fail
- Broken: Non-functional, needs repair
- Corrupted: Works but produces wrong results (especially data)

**Accessibility:**
- Open: Anyone can interact
- Locked: Requires key, code, or clearance
- Restricted: Requires specific authorization
- Hidden: Must be discovered first

**Value/Importance:**
- Common: Easily replaced, low stakes
- Valuable: Worth stealing or protecting
- Critical: Plot-relevant, high stakes
- Dangerous: Can cause harm if misused

**SUPPLEMENT BONUSES:**
INUAs that can be used as tools provide supplement bonuses to actions:
- Basic tools: +1 supplement
- Specialized equipment: +2 supplement
- Advanced/rare items: +3 supplement
- Unique/prototype: +4-5 supplement

**EXAMPLE INUAs:**

*Kitchen Fire*
- Type: Environmental Hazard
- Condition: Active
- Accessibility: Close Proximity
- Function: Spreading flames and thick smoke
- Status Exchange: Burns and smoke reduce Stamina; panic reduces Spirit
- Danger: Serious injury

*Scaffolding Collapse*
- Type: Machinery & Industrial Equipment
- Condition: Damaged
- Accessibility: Open (building site)
- Function: Falling poles and planks
- Status Exchange: Injures anyone below (Stamina loss)
- Danger: Serious injury

*Power Cut*
- Type: Energy & Power System
- Condition: Broken
- Accessibility: Area (whole building)
- Function: Lights, lifts, card machines and wifi stop working
- Status Exchange: Reduces Perception until light is found
- Danger: Low, unless someone is trapped

*Smartphone*
- Type: Equipment
- Condition: Functional
- Accessibility: Locked (passcode)
- Function: Calls, messages, maps, photos and payments
- Supplement: +1 to finding information or calling for help

"""

# ============================================================================
# ACTOR GOAL GENERATION
# ============================================================================

GOALS_UA_PATTERNS = """
User Actor Goal Patterns in Distortia (early 2025):
- Money: Pay off a debt, earn a pay rise, find a better job, save for a deposit.
- Home: Keep the flat, find somewhere better, deal with a bad landlord or neighbour.
- Relationships: Win someone back, find love, mend a family rift, protect a friend.
- Work: Get promoted, prove themselves, expose wrongdoing at work, start a business.
- Justice: Get answers about something that happened, see someone face the law.
- Self: Get healthy, quit a bad habit, pass an exam, start over.

"""
GOALS_NUA_PATTERNS = """
Non-User Actor Goal Patterns in Distortia (early 2025):
- Get by: Pay the rent and bills, keep the job, feed the family.
- Get ahead: A better job, more hours, a small business that grows.
- Look after people: Children, ageing parents, a sick partner, friends in trouble.
- Stay out of trouble: Avoid the police, debt collectors, gangs and gossip.
- Help or hinder the UA: Based on how the UA treats them and what they stand to gain or lose.
"""

GOALS_MNUA_PATTERNS = """
Major Non-User Actor Goal Patterns in Distortia (early 2025):
- Power: Win an election, grow a business, control a neighbourhood or a market.
- Money: Close a big deal, collect what is owed, avoid losses.
- Reputation: Keep a scandal quiet, look good in the press, be respected.
- Control: Keep staff, tenants, members or rivals in line.
- Legacy: Pass something on to their children or community.
- Alliance: Work with useful people, including the UA, when it serves them.
"""

# ============================================================================
# SHARED ACTOR MECHANICS - Status and Skills Reference
# ============================================================================

ACTOR_STATUS_REFERENCE = """
Status Value Guidelines (All Actor Types):

**Stamina (Physical Health):**
- 5: Peak condition, athletic, well-rested
- 3-4: Healthy, normal condition
- 1-2: Tired, minor injuries, poor sleep
- 0 or below: Exhausted, injured, needs medical attention

**Spirit (Mental/Emotional Health):**
- 5: Confident, motivated, emotionally stable
- 3-4: Normal mental state, coping well
- 1-2: Stressed, anxious, emotionally strained
- 0 or below: Depressed, traumatized, breaking down

**Supply (Resources/Money):**
- 5: Wealthy, comfortable, no financial worries
- 3-4: Stable income, can afford necessities
- 1-2: Struggling, paycheck to paycheck
- 0 or below: Destitute, homeless, starving

**Sympathy (Relationships between actors):**
- +5: Deeply trusted, loved, loyal ally
- +3 to +4: Friend, positive relationship
- +1 to +2: Acquaintance, neutral to positive
- 0: Stranger, no relationship
- -1 to -2: Dislike, tension
- -3 to -4: Enemy, hostile
- -5: Hated, will harm if possible
"""

ACTOR_SKILLS_REFERENCE = """
Skill Types for Distortia Actors:

**Physical Skills:**
- Manual Labor: Field work, animal handling, lifting/carrying
- Precision Work: Fine motor tasks, sleight of hand, careful handiwork
- Endurance: Sustained travel, resisting illness, enduring hardship
- Combat/Defense: Melee, self-defence, unarmed attacks/defense

**Technical Skills:**
- Equipment Operation: Driving, cycling, operating vehicles and machines
- Maintenance: Repair, troubleshooting, fixing tools and devices
- Medical: First aid, basic nursing, knowing medicines
- Computing: Using computers and phones, searching online, spreadsheets

**Social Skills:**
- Bureaucracy: Forms and paperwork, dealing with offices and officials, knowing who decides
- Negotiation: Trading goods, haggling, asking for favours
- Intimidation: Asserting dominance, physical coercion/threats
- Empathy: Reading disposition/intent, consoling, offering counsel

**Knowledge Skills:**
- Law: Rights, contracts, police procedure, how courts work
- Science: Basic science, technology and how things work
- Street Smarts: Local gossip, rumours, avoiding danger, knowing the streets
- History: Real history, current affairs, past events

**Specialized Skills:**
- Lab Work: Taking samples, running tests, handling chemicals safely
- Psychology: Understanding behaviour, calming people, spotting manipulation
- Engineering: Building and repairing machines and electronics
- Forensics: Reading a crime scene, fingerprints and digital traces

**Skill Levels:**
- 0: Untrained (default)
- 1: Novice (basic familiarity)
- 2: Competent (can perform reliably)
- 3: Skilled (professional level)
- 4: Expert (exceptional ability)
- 5: Master (among the best)

SKILLS VOCAB (Mode B):
- Investigation
- Perception
- Stealth
- Barter
- Endurance
- Melee
- Crafting

ITEMS VOCAB (Mode B):
- Smartphone
- Wallet
- Keys
- Backpack
- Laptop
- Notebook
- Bank card
- Headphones
- Water bottle
- Umbrella
- First aid kit
- Toolkit
- Bike lock
- Pen
- Phone charger
"""

ACTOR_ENDOWMENTS_REFERENCE = """
Mortal Super Abilities (Exceptional (5) S-traits or Skills):

**Physical Supers:**
- Exceptional Strength: Can lift/move heavy objects beyond normal capacity
- Exceptional Speed: Faster reflexes, quicker movements
- Exceptional Endurance: Can work longer shifts without fatigue
- Exceptional Dexterity: Precise hand-eye coordination

**Mental Supers:**
- Exceptional Memory: Photographic recall, never forgets protocols
- Exceptional Analysis: Spots patterns, solves problems quickly
- Exceptional Focus: Maintains concentration under pressure
- Exceptional Learning: Picks up new skills rapidly

**Social Supers:**
- Exceptional Charisma: Naturally persuasive, people trust them
- Exceptional Intimidation: Commanding pheromonal overload, others defer
- Exceptional Empathy: Reads emotions, provides comfort
- Exceptional Deception: Convincing liar, hides true intentions

**Technical Supers:**
- Exceptional Repair: Can fix almost anything with minimal tools
- Exceptional Operation: Masters complex equipment quickly
- Exceptional Improvisation: Creates solutions from available resources
- Exceptional Precision: Perfect accuracy in technical tasks

**RARITY:** Most actors have 0-1 exceptional S-traits or Skills.
"""


# ============================================================================
# TECHNOLOGY
# ============================================================================

TECHNOLOGY_COMMUNICATION = """
Communication in Distortia (early 2025)

**Phones and Messaging**
- Almost everyone carries a smartphone with calls, texts, mobile data and messaging apps
- The internet is everywhere in cities and patchier in the countryside
- Home wifi, free wifi in cafes, and dead spots where the signal drops
- Real apps and platforms appear under bent names, the way Coca-Cola becomes Cookie Cola

**Public Information**
- News websites, TV and radio news, local papers and social media feeds
- Gossip, rumours and viral videos spread fast and are often wrong

**Surveillance**
- CCTV cameras on streets, in shops, on buses and on doorbells
- Police can request phone records and camera footage
- Card payments and phones leave a trail

**Physical Communication**
- Letters, parcels, notes pushed under doors and posters on walls
"""

TECHNOLOGY_COMPUTING = """
Computers and Data in Distortia (early 2025)

**Everyday Computing**
- Laptops, tablets and smartphones run everyday life, from banking and shopping to maps, work and dating
- AI chatbots exist and are widely used for writing and questions, and they often make mistakes
- Online accounts get hacked, scams arrive by text and email, and passwords get stolen

**Records and Data**
- Governments, banks, employers and hospitals keep records on everyone
- Companies collect data about what people buy and watch
- Getting hold of someone else's records usually needs a password, an insider or a court order

**What Does Not Exist**
- Only technology shown working in a real lab or public demonstration exists
- No machines that read thoughts, no time travel, no robots that pass for humans
"""

TECHNOLOGY_ENTERTAINMENT = """
Entertainment and Leisure in Distortia (early 2025)

**At Home**
- Streaming TV and films, music apps, video games and scrolling social media

**Going Out**
- Pubs, bars, clubs, restaurants, cinemas, concerts and festivals
- Football, basketball and other sports, watched live or in a bar

**Hobbies and Habits**
- Gyms, running, cooking, reading and dating apps
- Betting shops, online gambling and the lottery
"""


# ============================================================================
# CULTURE
# ============================================================================

CULTURE_MUSIC_SCENE = """
Everyday Atmosphere in Distortia (early 2025):

**Environmental Soundscape:**
- Traffic, sirens, buses braking, phones ringing and buzzing
- Music from passing cars, shops and headphones
- Building work, dogs barking, people arguing or laughing

**Worker Culture:**
- Early starts, long shifts, cigarette and coffee breaks
- Group chats, gossip about the boss, drinks on payday

**Social Rituals:**
- Birthdays, weddings, funerals, religious services and public holidays
- Family meals, watching the match, nights out

**Off the Books:**
- Cash-in-hand work and goods that "fell off the back of a lorry"
- Small-time drug dealing and illegal betting
"""

CULTURE_EVERYDAY_ITEMS = """
What People Carry in Distortia (early 2025):

**Essentials:**
- Smartphone, keys, wallet or purse, bank cards and a little cash

**Communication:**
- Phone chargers, earbuds, notebooks and pens

**Work Items:**
- Laptops, uniforms, ID badges, tools and delivery bags

**Personal:**
- Photos, jewellery, cigarettes or vapes, medicines

**Contraband:**
- Drugs, stolen goods, fake IDs and knives
"""

CULTURE_DIALOGUE_STYLE = """
How People Talk in Distortia (early 2025):

**Everyday Speech:**
- Plain, modern speech in the local language, with local slang and accents.
- People swear, joke, interrupt each other and talk about money, work, family and the news.

**Officials and Bosses:**
- "Can I see some ID?" "Sign here, please." "Your payment is overdue." "I'll need that by Friday."

**Street Talk:**
- Short, guarded and full of local slang; people rarely tell strangers exactly what they mean.

**Rules:**
- No old-fashioned or fantasy language, and no invented jargon.
"""


# ============================================================================
# SOCIAL ISSUES
# ============================================================================

ISSUES_ECONOMIC = """
Everyday Money in Distortia (early 2025):

**Making a Living:**
- Most people work for wages, often in more than one job; many do shifts, app-based gig work or cash-in-hand side jobs.
- Prices for food, rent and energy rose fast in recent years, and for many people wages have not kept up.

**Housing:**
- Rent takes a big share of income; deposits, bills and landlords are constant worries.
- Buying a home is out of reach for many young people in big cities.

**Debt:**
- Credit cards, overdrafts, buy-now-pay-later and loans from family are common; loan sharks prey on the desperate.

**Things to Want and Pursue:**
- A pay rise, a better job, paying off debt, saving a deposit, starting a small business, a holiday, helping family.
"""

ISSUES_DRUGS_CRIME = """
Crime and Trouble in Distortia (early 2025):

**Street Crime:**
- Phone snatching, pickpocketing, shoplifting, bike theft, burglary and car crime.
- Fights outside bars, muggings, and knife crime in some areas.

**Drugs:**
- Cannabis, cocaine and pills are sold by local dealers; addiction and debt follow.

**Scams and Fraud:**
- Phone and text scams, fake websites, card fraud and identity theft.

**Organised Crime:**
- Gangs control drug supply, protection rackets, illegal loans and parts of the nightlife.

**Police and Courts:**
- Police are stretched; many crimes are never solved, and a few officers are corrupt.
"""


# ============================================================================
# NARRATIVE GUIDELINES
# ============================================================================

NARRATIVE_SCENE_CREATION = """
Guidelines for Creating Distortia Scenes:

**Technological Reality:**
- Real early-2025 technology only: smartphones, apps, bank cards, CCTV, cars, buses and laptops.

**Sensory Details:**
- Traffic noise, glowing phone screens, takeaway smells, rain on pavements, cheap coffee, crowded buses.

**Social Context:**
- People are busy, distracted by their phones and mostly minding their own business.
- Strangers are wary; friends and family talk openly.

**Economic Reality:**
- Prices, wages, rent and debt shape what people can do.

**Temporal Authenticity:**
- It is early 2025 in the real world: use real places and the real news of the time, with bent names for real public people and brands.
"""

NARRATIVE_TONE = """
How to Narrate Distortia:

**Tone:** Grounded and realistic, adult, sometimes warm and funny, sometimes harsh.
**Perspective:** Close to the user's character, in second person and present tense.
**Pacing:** Quiet everyday moments, broken up by sudden trouble.
**Language:** Plain modern language, concrete details, no fantasy words or invented jargon.
**Themes:** Getting by, ambition, love, loyalty, money, crime and second chances.
**Atmosphere:** Real streets, real weather, real people.
**Strange Events:** Rare, reported by credible witnesses, never fully explained.
"""


# ============================================================================
# FACTIONS
# ============================================================================

# FACTION_UA: Factions for regular UAs
FACTION_UA = """
Factions a user actor might belong to (optional; most people use None):
- Trade Union: a workers' union at their job or in their trade.
- Neighbourhood Group: local residents who organise, complain and help each other.
- Church Congregation: a local church, mosque, temple or synagogue community.
- Sports Club: a local football, boxing or running club.
- Political Party: ordinary members of a real political party (under its bent name).
- Volunteer Group: a food bank, charity or community project.
"""

# FACTION_NUA: Factions for regular NUAs
FACTION_NUA = """
Factions common people might belong to (optional; most people use None):
- Trade Union: workers organised at their workplace.
- Neighbourhood Group: residents of the same street or estate.
- Church Congregation: a local religious community.
- Sports Club: a local club and its supporters.
- Local Gang: young people who hang around together and sometimes break the law.
- Professional Association: people of the same trade, such as taxi drivers or market traders.
"""

# FACTION_MNUA: Factions for Major NUAs
FACTION_MNUA = """
Factions important people might belong to or lead (optional):
- Local Council: elected councillors and their officials.
- Police Force: the city police and its detectives.
- Business Association: local business owners who lobby together.
- Trade Union: a union and its leaders.
- Organised Crime Group: a gang that runs drugs, loans or protection.
- Press: newspapers, TV and news websites.
- Religious Community: a church, mosque, temple or synagogue and its leaders.
"""


# ============================================================================
# CITIES
# ============================================================================

CITIES_MAJOR = """
# Default Cities of Distortia (early 2025)
Any real city exists in Distortia. These are the default starting cities; each is the real city as it is in early 2025.

**New York**
- United States. Huge, fast and expensive; the subway, yellow cabs and five boroughs.

**Los Angeles**
- United States. Spread out and car-dependent; the film industry, sunshine and traffic.

**Chicago**
- United States. On Lake Michigan, with cold winters, the L trains and strong neighbourhoods.

**London**
- United Kingdom. The Tube, red buses, high rents and people from every country.

**Sydney**
- Australia. The harbour, beaches and high rents; summer in January and February.
"""


# ============================================================================
# ENVIRONMENTAL HAZARDS
# ============================================================================

ENVIRONMENTAL_HAZARDS_BY_LOCATION = """
Environmental hazards vary by location type. When generating hazard events, match the hazard to the setting:

**INDUSTRIAL/MECHANICAL LOCATIONS:**
- Factories and warehouses - forklifts, conveyor belts, falling stock
- Kitchens - hot oil, knives, gas burners, slippery floors
- Garages and workshops - car jacks, power tools, fumes

**STRUCTURAL/CONSTRUCTION:**
- Building sites - scaffolding, open trenches, falling materials
- Old buildings - rotten floors, broken stairs, loose wiring
- Lifts and escalators - breakdowns, trapped passengers

**MARITIME/OFFSHORE:**
- Rivers, canals and harbours - cold water, strong currents, slippery edges
- Ferries and boats - rough crossings, falls overboard

**WEATHER/NATURAL:**
- Ice and snow, heat waves, storms, floods and fog

**URBAN/BUILDING:**
- Busy roads - traffic, cyclists, e-scooters
- Crowds - crushes, pickpockets, fights
- Power cuts - dark stairwells, dead lifts, no phone signal
- Kitchen and electrical fires

**VEHICLES/TRANSPORT:**
- Car crashes, buses braking hard, bike and scooter accidents
- Trains and metro - platform gaps, delays, crowding
"""

HAZARD_EVENT_GUIDELINES = """
Guidelines for generating environmental hazard events:

**NARRATIVE STYLE:**
- Write from the observer's PERCEPTUAL perspective (what they see, hear, feel)
- Use visceral, immediate language - present tense
- Include sensory details: sounds (grinding, shrieking, crashing), sights (sparks, dust, movement), smells (smoke, oil, ozone)
- Keep descriptions brief but impactful (2-3 sentences)

**HAZARD SEVERITY:**
- Minor (severity 1): Near-miss, warning sign, close call - no actual harm
- Moderate (severity 2): Glancing blow, minor injury, equipment damage
- Serious (severity 3): Direct hit, significant injury, major damage
- Critical (severity 4): Life-threatening, catastrophic failure

**VICTIM SELECTION:**
- Prefer NUAs as victims for drama without forcing user response
- User as victim should be rare and require immediate response
- Consider NUA occupation and position in scene
- Multiple victims possible for major events

**EXAMPLE NARRATIVES:**

*Scaffolding collapse (severity 2, victim: construction worker):*
"A metal pole clangs loose from the scaffolding three floors up. You see it bounce off a plank and strike a worker in a hi-vis vest on the shoulder, knocking him to his knees as dust and grit rain down around him."

*Kitchen fire (severity 3, victim: line cook):*
"A pan of oil flashes into flame with a deep whoomph. The line cook jerks back, shouting, his sleeve already smoking, as black smoke rolls across the ceiling and the fire alarm starts to shriek."

*Ice on the pavement (severity 1, victim: pedestrian):*
"A woman with a shopping bag hits a patch of black ice and her feet slide out from under her. She grabs a lamppost just in time, oranges rolling into the gutter."

*Scooter crash (severity 2, victim: delivery rider):*
"A car door swings open into the bike lane. The delivery rider swerves, clips it with his handlebar and goes down hard on the wet tarmac, his food bag skidding across the road."
"""


# ============================================================================
# WORLD EVENTS (NUA INTERACTIONS & AMBIENT)
# ============================================================================

WORLD_EVENTS_NUA_INTERACTIONS = """
NUA-to-NUA interactions that occur independently, observable by the user:

**INTERACTION TYPES BY RELATIONSHIP:**

*Friendly (sympathy +2 or higher):*
- Sharing food, drinks
- Laughing together, telling jokes
- Helping with tasks, covering for each other
- Quiet conversation, checking in on each other
- Physical comfort - pat on back, handshake, embrace

*Neutral (sympathy -1 to +1):*
- Polite greetings and nods
- Exchanging documents, packages or phone numbers
- Small talk about work, the weather or the news
- Haggling over a price or a favour
- Acknowledging a boss, officer or official

*Hostile (sympathy -2 or lower):*
- Shouting insults and threats
- Shoving, grabbing a collar, squaring up
- Snide remarks and veiled threats
- Challenging someone's authority in public
- A fight that may escalate


**OBSERVATION PERSPECTIVE:**
- User observes from a distance
- Catch snippets of dialogue, not full conversations
- Focus on gestures (jabbing a finger, rolling eyes, squared shoulders) or physical signs (face turning red, body trembling)
- Noticing emotional tenor such as anger, glee, panic, or shudders
- Noticing physical details like sweat, a flushed face or shaking hands
- User cannot hear whispered conversations
- User notices emotional tenor, not specific words

**EXAMPLE NARRATIVES:**

*Friendly interaction:*
"You watch as Marco throws an arm around Dee's shoulders outside the shop. She laughs, shoves him off, and hands him one of the two coffees she is carrying."

*Hostile interaction:*
"Across the street, a man in a tracksuit jabs a finger into a cab driver's chest. 'You nearly hit my kid!' he shouts. The driver's face goes red and he steps out of the car, fists clenched."

*Neutral interaction:*
"A courier holds out a parcel and a phone for a signature. The receptionist scribbles on the screen without looking up, mutters 'thanks', and goes back to her call."
"""

WORLD_EVENTS_AMBIENT = """
Ambient world events that create atmosphere and make the world feel alive:

**ENVIRONMENTAL AMBIANCE:**
- Weather changes: Cold wind, drizzle, snow, or fog rolling in
- Light changes: Streetlights flickering on, shop signs glowing, sun breaking through clouds
- Temperature shifts: A cold draught from an open door, warm air from a cafe or a bus heater
- Sounds: Traffic, sirens in the distance, music from a passing car

**ANIMAL/NATURE:**
- Birds: Pigeons, gulls, crows on the bins
- Insects: Flies around the bins, a wasp at a window
- Vermin: Rats by the rubbish bags, mice in old buildings
- Plants: Wet leaves on the pavement, weeds in the cracks, a park after the rain

**HUMAN ACTIVITY (BACKGROUND):**
- Distant conversations, nervous laughter, or loud arguments
- Footsteps echoing (heavy/careless), slow methodical movement
- Buses pulling in, car horns, scooters weaving through traffic
- Work sounds: Drilling, hammering, a delivery van unloading

**INSTITUTIONAL/URBAN:**
- An announcement over a station speaker
- Church bells, or a call to prayer from a nearby mosque
- A police car rolling slowly past
- Phones buzzing with the same news alert

**SENSORY DETAILS:**
- Smells: Exhaust fumes, fried food, coffee, wet concrete, cheap perfume
- Textures: Cold metal handrails, sticky bar tables, rough brick walls
- Tastes: Burnt coffee, chips with too much salt, a cold energy drink

**EXAMPLE NARRATIVES:**

*Weather shift:*
"The wind picks up suddenly, sharp and cold, sending a crisp packet skittering along the gutter. A few people pull up their hoods as the first drops of rain start to fall."

*Background activity:*
"You hear a bus hiss to a stop down the road, followed by a burst of chatter as people climb off. Somewhere above, a window slams shut."

*Sensory atmosphere:*
"The air smells of frying onions from the kebab shop and wet pavement. The door of the corner shop is propped open with a crate, and a radio plays inside."
"""

# ============================================================================
# RELATIONSHIP DYNAMICS
# ============================================================================

RELATIONSHIP_DYNAMICS = """
Relationships and Social Dynamics in Distortia (early 2025):

- Family, friends, coworkers, neighbours and exes are the relationships that matter most.
- Trust is earned slowly and lost fast; favours create obligations.
- Money, jobs, housing and love cause most conflicts.
- Officials, police and bosses have power over ordinary people, and most people are careful around them.
- Groups such as unions, churches, gangs and clubs look after their own and distrust outsiders.
"""

NUA_RELATIONSHIP_DYNAMICS = """
Relationship Dynamics for Everyday People (NUA):

- Strangers start neutral (sympathy 0): polite but guarded.
- Help, a fair deal or a shared joke builds sympathy; rudeness, threats or cheating lower it.
- People side with family, friends and coworkers before strangers.
- Workers are careful around bosses, police and officials, and loyal to people who treat them fairly.
- Gossip travels: how the UA treats one person reaches their friends.
"""

MNUA_RELATIONSHIP_DYNAMICS = """
Relationship Dynamics for Important People (MNUA):

- Important people judge others by usefulness, loyalty and discretion.
- They remember favours and grudges for a long time.
- Allies expect something back; rivals look for leverage such as debts, secrets or scandals.
- They protect their reputation, money and position before almost anything else.
- Relationships with them change slowly, through repeated dealings over many scenes.
"""

COMMON_PLACE_TYPES = """
COMMON PLACE TYPES (ASSUMED TO EXIST):

- street: street, road, outside, exit, leave, lane, alley
- market: market, bazaar, stalls, square, plaza, shops, supermarket
- food_place: cafe, restaurant, takeaway, pub, diner, canteen, kitchen, meal, food, eat
- worship: church, mosque, synagogue, temple, chapel, cathedral
- water: fountain, water, river, canal
- stables: stable, stables, horses, riding school
- guard_post: police station, guard, security desk, checkpoint
"""

# ============================================================================
# LORE ENTRY GENERATION
# ============================================================================

def create_lore_entries() -> List[Dict[str, Any]]:
    """Generate lore entries from the content sections above."""
    
    entries = []
    
    # SETTING entries
    entries.append({
        "title": f"Distortia Timeline ({TIME_PERIOD})",
        "content": SETTING_TIME_PERIOD,
        "category": WorldbuildingCategory.TEMPORAL,
        "tags": ["2025", "distortia", "early_2025", "modern", "real_world", "timeline"],
        "importance": 9
    })
    
    entries.append({
        "title": "World Tone - Grounded Everyday Realism",
        "content": SETTING_TONE,
        "category": WorldbuildingCategory.NARRATION_STYLE_TONE,
        "tags": ["tone", "realistic", "grounded", "everyday", "adult", "modern"],
        "importance": 9
    })
    
    entries.append({
        "title": "Distortia Geography - The Real World of Early 2025",
        "content": SETTING_GEOGRAPHY,
        "category": WorldbuildingCategory.WORLD_STRUCTURE,
        "tags": ["geography", "real_world", "countries", "cities", "travel", "weather"],
        "importance": 8
    })
    
    entries.append({
        "title": "Strange Events - Rare, Witnessed, Unexplained",
        "content": SETTING_SUPERNATURAL,
        "category": WorldbuildingCategory.SUPERNATURAL,
        "tags": ["strange_events", "rare", "witnesses", "unexplained", "empcog"],
        "importance": 10
    })

    entries.append({
        "title": "Beings of Distortia",
        "content": BEINGS_OVERVIEW,
        "category": WorldbuildingCategory.BEINGS,
        "tags": ["beings", "humans", "animals", "people", "real_world"],
        "importance": 10
    })

    entries.append({
        "title": "Groups & Organisations - Real Kinds Only",
        "content": FACTIONS_ORGANIZATIONS_OVERVIEW,
        "category": WorldbuildingCategory.FACTIONS_ORGANIZATIONS,
        "tags": ["factions", "organizations", "government", "police", "companies", "unions", "gangs"],
        "importance": 9
    })

    entries.append({
        "title": "Story Hooks - Everyday Distortia",
        "content": EXPANSION_SEEDS_OVERVIEW,
        "category": WorldbuildingCategory.EXPANSION_SEEDS,
        "tags": ["expansion", "hooks", "plot", "seeds", "everyday", "goals"],
        "importance": 7
    })

    
    # LOCATIONS entries
    entries.append({
        "title": "Urban Locations - Distortia Cities",
        "content": LOCATIONS_URBAN,
        "category": WorldbuildingCategory.PLACES,
        "tags": ["urban", "cities", "locations", "streets", "shops", "transport"],
        "importance": 9
    })
    
    entries.append({
        "title": "Suburban Locations",
        "content": LOCATIONS_SUBURBAN,
        "category": WorldbuildingCategory.PLACES,
        "tags": ["suburban", "housing", "retail_parks", "estates", "roads"],
        "importance": 7
    })
    
    entries.append({
        "title": "Key Locations - Local Power",
        "content": LOCATIONS_SPECIFIC,
        "category": WorldbuildingCategory.PLACES,
        "tags": ["locations", "council", "police", "banks", "press", "landlords"],
        "importance": 8
    })
    
    entries.append({
        "title": "Common Place Types (Assumed to Exist)",
        "content": COMMON_PLACE_TYPES,
        "category": WorldbuildingCategory.CIVILIZATION,
        "tags": ["common_places", "travel", "locations", "assumptions", "grounding"],
        "importance": 9
    })
    
    # OCCUPATIONS entries
    entries.append({
        "title": "Occupations (UA) - Player-Facing Options",
        "content": OCCUPATIONS_UA,
        "category": WorldbuildingCategory.UA_OCCUPATIONS,
        "tags": ["occupations", "ua", "user_actor", "player", "archetypes"],
        "importance": 8
    })
    
    entries.append({
        "title": "Occupations (NUA) - Common NPC Roles",
        "content": OCCUPATIONS_NUA,
        "category": WorldbuildingCategory.NUA_OCCUPATIONS,
        "tags": ["occupations", "nua", "npc", "common", "archetypes"],
        "importance": 8
    })
    
    entries.append({
        "title": "Occupations (MNUA) - Major NPC Roles",
        "content": OCCUPATIONS_MNUA,
        "category": WorldbuildingCategory.MNUA_OCCUPATIONS,
        "tags": ["occupations", "mnua", "major_npc", "recurring", "archetypes"],
        "importance": 8
    })
    
    # USER ACTOR (UA) GENERATION
    entries.append({
        "title": "User Actor Generation Guidelines",
        "content": UA_GENERATION,
        "category": WorldbuildingCategory.UA_GENERATION,
        "tags": ["ua_generation", "player_character", "protagonist", "names", "skills", "goals", "inventory"],
        "importance": 10
    })
    
    entries.append({
        "title": "Goals (UA) - Player Goal Patterns",
        "content": GOALS_UA_PATTERNS,
        "category": WorldbuildingCategory.UA_GOALS,
        "tags": ["goals", "ua", "user_actor", "player", "motivation"],
        "importance": 9
    })

    entries.append({
        "title": "Goals (UA) - Explicit Goal Library",
        "content": _build_explicit_goal_library(actor_type="ua", count=200),
        "category": WorldbuildingCategory.GOALS_UA,
        "tags": ["goals", "ua", "user_actor", "player", "explicit", "whitelist"],
        "importance": 10
    })
    
    # NON-USER ACTOR (NUA) GENERATION
    entries.append({
        "title": "Non-User Actor Generation Guidelines",
        "content": NUA_GENERATION,
        "category": WorldbuildingCategory.NUA_GENERATION,
        "tags": ["nua_generation", "npc", "archetypes", "sympathy", "personality", "occupations"],
        "importance": 10
    })
    
    entries.append({
        "title": "Goals (NUA) - NPC Goal Patterns",
        "content": GOALS_NUA_PATTERNS,
        "category": WorldbuildingCategory.NUA_GOALS,
        "tags": ["goals", "nua", "npc", "motivation", "daily_routine"],
        "importance": 9
    })

    entries.append({
        "title": "Goals (NUA) - Explicit Goal Library",
        "content": _build_explicit_goal_library(actor_type="nua", count=200),
        "category": WorldbuildingCategory.GOALS_NUA,
        "tags": ["goals", "nua", "npc", "explicit", "whitelist"],
        "importance": 10
    })
    
    # MAJOR NON-USER ACTOR (MNUA) GENERATION
    entries.append({
        "title": "Major Non-User Actor Generation Guidelines",
        "content": MNUA_GENERATION,
        "category": WorldbuildingCategory.MNUA_GENERATION,
        "tags": ["mnua_generation", "major_npc", "recurring", "antagonist", "ally", "mentor", "rival", "tension", "graduation"],
        "importance": 10
    })
    
    entries.append({
        "title": "Goals (MNUA) - Major NPC Goal Patterns",
        "content": GOALS_MNUA_PATTERNS,
        "category": WorldbuildingCategory.MNUA_GOALS,
        "tags": ["goals", "mnua", "major_npc", "recurring", "motivation"],
        "importance": 9
    })

    entries.append({
        "title": "Goals (MNUA) - Explicit Goal Library",
        "content": _build_explicit_goal_library(actor_type="mnua", count=200),
        "category": WorldbuildingCategory.GOALS_MNUA,
        "tags": ["goals", "mnua", "major_npc", "explicit", "whitelist"],
        "importance": 10
    })
    
    # INANIMATE NON-USER ACTOR (INUA) GENERATION
    entries.append({
        "title": "Inanimate Non-User Actor Generation Guidelines",
        "content": INUA_GENERATION,
        "category": WorldbuildingCategory.INUA_GENERATION,
        "tags": ["inua_generation", "objects", "documents", "equipment", "environmental", "supplement_bonus"],
        "importance": 10
    })
    
    # SHARED ACTOR MECHANICS
    entries.append({
        "title": "Actor Status Reference",
        "content": ACTOR_STATUS_REFERENCE,
        "category": WorldbuildingCategory.MECHANICS,
        "tags": ["status", "stamina", "spirit", "supply", "sympathy", "all_actors"],
        "importance": 10
    })
    
    entries.append({
        "title": "Actor Skills Reference",
        "content": ACTOR_SKILLS_REFERENCE,
        "category": WorldbuildingCategory.MECHANICS,
        "tags": ["skills", "physical", "technical", "social", "knowledge", "specialized", "all_actors"],
        "importance": 10
    })
    
    entries.append({
        "title": "Actor Endowments Reference",
        "content": ACTOR_ENDOWMENTS_REFERENCE,
        "category": WorldbuildingCategory.MECHANICS,
        "tags": ["endowments", "exceptional_talents", "physical", "mental", "social", "technical", "all_actors"],
        "importance": 10
    })
    
    # TECHNOLOGY entries
    entries.append({
        "title": "Communication & Surveillance",
        "content": TECHNOLOGY_COMMUNICATION,
        "category": WorldbuildingCategory.CIVILIZATION,
        "tags": ["communication", "smartphones", "messaging", "internet", "cctv", "surveillance"],
        "importance": 10
    })
    
    entries.append({
        "title": "Computers & Data",
        "content": TECHNOLOGY_COMPUTING,
        "category": WorldbuildingCategory.CIVILIZATION,
        "tags": ["computers", "data", "ai_chatbots", "records", "scams", "hacking"],
        "importance": 10
    })
    
    entries.append({
        "title": "Entertainment & Leisure",
        "content": TECHNOLOGY_ENTERTAINMENT,
        "category": WorldbuildingCategory.CIVILIZATION,
        "tags": ["entertainment", "streaming", "sport", "nightlife", "hobbies"],
        "importance": 7
    })
    
    # CULTURE entries
    entries.append({
        "title": "Everyday Atmosphere & Social Rituals",
        "content": CULTURE_MUSIC_SCENE,
        "category": WorldbuildingCategory.CULTURE,
        "tags": ["culture", "soundscape", "rituals", "work_culture", "nightlife"],
        "importance": 9
    })
    
    entries.append({
        "title": "Everyday Items & Equipment",
        "content": CULTURE_EVERYDAY_ITEMS,
        "category": WorldbuildingCategory.CULTURE,
        "tags": ["items", "inventory", "phones", "wallets", "work_items"],
        "importance": 8
    })
    
    entries.append({
        "title": "Distortia Dialogue & Speech",
        "content": CULTURE_DIALOGUE_STYLE,
        "category": WorldbuildingCategory.NARRATION_STYLE_TONE,
        "tags": ["dialogue", "speech", "slang", "everyday_language"],
        "importance": 8
    })
    
    # SOCIAL ISSUES entries
    entries.append({
        "title": "Everyday Money - Jobs, Rent & Debt",
        "content": ISSUES_ECONOMIC,
        "category": WorldbuildingCategory.CONFLICT_GENERATORS,
        "tags": ["economy", "money", "jobs", "rent", "prices", "debt", "side_jobs"],
        "importance": 9
    })
    
    entries.append({
        "title": "Everyday Crime & Trouble",
        "content": ISSUES_DRUGS_CRIME,
        "category": WorldbuildingCategory.CONFLICT_GENERATORS,
        "tags": ["crime", "street_crime", "drugs", "fraud", "gangs", "police"],
        "importance": 9
    })
    
    # NARRATIVE entries
    entries.append({
        "title": "Distortia Scene Creation Guidelines",
        "content": NARRATIVE_SCENE_CREATION,
        "category": WorldbuildingCategory.NARRATION_STYLE_TONE,
        "tags": ["scene_creation", "guidelines", "realism", "sensory_details", "modern"],
        "importance": 9
    })
    
    entries.append({
        "title": "Distortia Narrative Style",
        "content": NARRATIVE_TONE,
        "category": WorldbuildingCategory.NARRATION_STYLE_TONE,
        "tags": ["narration", "grounded", "realistic", "second_person", "modern"],
        "importance": 9
    })
    
    # FACTIONS entries
    entries.append({
        "title": "Factions (UA) - Groups a User Actor May Belong To",
        "content": FACTION_UA,
        "category": WorldbuildingCategory.FACTION_UA,
        "tags": ["faction", "groups", "player", "UA", "user_actor"],
        "importance": 9
    })
    
    entries.append({
        "title": "Factions - Common NPCs (NUA)",
        "content": FACTION_NUA,
        "category": WorldbuildingCategory.FACTION_NUA,
        "tags": ["faction", "groups", "npc", "NUA", "common"],
        "importance": 8
    })
    
    entries.append({
        "title": "Factions - Major NPCs (MNUA)",
        "content": FACTION_MNUA,
        "category": WorldbuildingCategory.FACTION_MNUA,
        "tags": ["faction", "groups", "npc", "MNUA", "major", "recurring"],
        "importance": 8
    })
    
    # CITIES entries
    entries.append({
        "title": "Default Cities of Distortia",
        "content": CITIES_MAJOR,
        "category": WorldbuildingCategory.CITIES,
        "tags": ["cities", "real_cities", "new_york", "london", "sydney", "defaults"],
        "importance": 9
    })
    
    # ENVIRONMENTAL HAZARDS entries
    entries.append({
        "title": "Environmental Hazards by Location Type",
        "content": ENVIRONMENTAL_HAZARDS_BY_LOCATION,
        "category": WorldbuildingCategory.ENVIRONMENTAL_HAZARDS,
        "tags": ["hazards", "dangers", "environment", "accidents", "machinery", "weather", "structural"],
        "importance": 9
    })
    
    entries.append({
        "title": "Hazard Event Generation Guidelines",
        "content": HAZARD_EVENT_GUIDELINES,
        "category": WorldbuildingCategory.ENVIRONMENTAL_HAZARDS,
        "tags": ["hazards", "events", "generation", "narrative", "perceptual"],
        "importance": 9
    })
    
    # WORLD EVENTS entries
    entries.append({
        "title": "NUA Interaction Patterns",
        "content": WORLD_EVENTS_NUA_INTERACTIONS,
        "category": WorldbuildingCategory.WORLD_EVENTS,
        "tags": ["nua", "interactions", "social", "conflict", "cooperation", "ambient"],
        "importance": 9
    })

    entries.append({
        "title": "Relationship Matrices & Social Dynamics",
        "content": RELATIONSHIP_DYNAMICS,
        "category": WorldbuildingCategory.RELATIONSHIP_MATRICES,
        "tags": ["relationships", "sympathy", "social_dynamics", "factions", "hostility", "alliances"],
        "importance": 9
    })

    entries.append({
        "title": "Relationship Matrices (NUA) - Social Dynamics for Common NPCs",
        "content": NUA_RELATIONSHIP_DYNAMICS,
        "category": WorldbuildingCategory.NUA_RELATIONSHIP_MATRICES,
        "tags": ["relationships", "sympathy", "social_dynamics", "nua", "npc", "hostility", "alliances"],
        "importance": 9
    })

    entries.append({
        "title": "Relationship Matrices (MNUA) - Social Dynamics for Major NPCs",
        "content": MNUA_RELATIONSHIP_DYNAMICS,
        "category": WorldbuildingCategory.MNUA_RELATIONSHIP_MATRICES,
        "tags": ["relationships", "sympathy", "social_dynamics", "mnua", "major_npc", "hostility", "alliances"],
        "importance": 9
    })
    
    entries.append({
        "title": "Ambient World Events",
        "content": WORLD_EVENTS_AMBIENT,
        "category": WorldbuildingCategory.WORLD_EVENTS,
        "tags": ["ambient", "background", "atmosphere", "living_world", "sensory"],
        "importance": 8
    })
    
    return entries


# ============================================================================
# RAG SYSTEM INTEGRATION
# ============================================================================

def load_all_lore(rag_system: WorldbuildingRAGSystem = None, clear_first: bool = False):
    """Load all lore entries into the RAG system"""
    
    if rag_system is None:
        storage_path = _resolve_storage_path()
        rag_system = WorldbuildingRAGSystem(storage_path)
    
    if clear_first:
        print("🗑️  Clearing existing lore first...")
        rag_system.clear_all()
    
    # Generate entries from content sections
    lore_entries = create_lore_entries()
    
    print(f"📥 Loading {len(lore_entries)} lore entries into RAG system...")
    
    for entry in lore_entries:
        rag_system.add_document(
            title=entry["title"],
            content=entry["content"],
            category=entry["category"],
            tags=entry.get("tags", []),
            importance=entry.get("importance", 5),
            subcategory=entry.get("subcategory", None),
            related_docs=entry.get("related_docs", [])
        )
    
    print(f"✅ Successfully loaded {len(lore_entries)} lore entries!")
    print(f"📊 Total documents in RAG: {len(rag_system.documents)}")
    print(f"💾 Storage location: {rag_system.storage_directory}")
    
    return rag_system


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--add", action="store_true")
    parser.add_argument("--storage-dir", type=str, default="")
    args = parser.parse_args()

    storage_path = _resolve_storage_path(args.storage_dir)
    rag_system = WorldbuildingRAGSystem(storage_path)

    if args.add:
        print("➕ ADD MODE: Adding to existing lore...")
        rag = load_all_lore(rag_system=rag_system, clear_first=False)
    else:
        print("🔄 DEFAULT MODE: Replacing all lore...")
        rag = load_all_lore(rag_system=rag_system, clear_first=True)
    
    # Test search
    print("\n" + "="*60)
    print("Testing RAG system with sample search...")
    print("="*60)
    
    results = rag.search("What groups and organisations exist in Distortia?", top_k=3)
    
    if results:
        for i, (doc, score) in enumerate(results, 1):
            print(f"\n[Result {i}] {doc.title}")
            print(f"Category: {doc.category.value}")
            print(f"Relevance: {score:.3f}")
            print(f"Content: {doc.content[:200]}...")
    
    print("\n" + "="*60)
    print("✅ Distortia lore loaded successfully!")
    print("="*60)
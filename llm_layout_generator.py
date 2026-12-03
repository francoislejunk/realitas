"""
LLM-Based Layout Generator

Uses a vision-capable LLM to generate realistic room layouts based on:
1. Scene description and context
2. Concrete examples of good layouts
3. Interior design principles

This replaces the purely algorithmic layout_generator.py with intelligent
spatial understanding.
"""

import json
import math
import random
import base64
import os
from typing import Dict, List, Tuple, Optional, Any
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from openrouter_config import OpenRouterConfig, RetryConfig, robust_llm_call

from spatial_context_system import DEFAULT_MAP_WIDTH, DEFAULT_MAP_HEIGHT


# ═══════════════════════════════════════════════════════════════════════════════
# EXTERIOR LOCATION DETECTION (shared utility function)
# ═══════════════════════════════════════════════════════════════════════════════

EXTERIOR_KEYWORDS = [
    'street', 'alley', 'road', 'avenue', 'boulevard', 'lane',
    'rooftop', 'roof', 'terrace', 'balcony',
    'park', 'plaza', 'square', 'courtyard', 'garden',
    'parking', 'lot', 'garage',  # outdoor parking
    'dock', 'pier', 'wharf', 'harbor',
    'market', 'bazaar',  # outdoor markets
    'exterior', 'outside', 'outdoor'
]

def is_exterior_location(location_name: str, location_type: str = "") -> bool:
    """
    Detect if a location is an exterior/outdoor space.
    
    This is the canonical function for exterior detection - use this everywhere.
    
    Args:
        location_name: Name of the location (e.g., "Main Street", "Back Alley")
        location_type: Optional type hint (e.g., "exterior", "interior")
    
    Returns:
        True if the location is outdoors, False if indoors
    """
    name_lower = location_name.lower() if location_name else ""
    type_lower = location_type.lower() if location_type else ""
    
    # Check location type first
    if type_lower in ['exterior', 'outdoor', 'street', 'alley']:
        return True
    
    # Check location name for keywords
    for keyword in EXTERIOR_KEYWORDS:
        if keyword in name_lower:
            return True
    
    return False


# ═══════════════════════════════════════════════════════════════════════════════
# REFERENCE IMAGES FOR VISION-BASED LAYOUT GENERATION
# ═══════════════════════════════════════════════════════════════════════════════

# Directory for reference layout images
REFERENCE_IMAGES_DIR = Path(__file__).parent / "layout_references"

def get_reference_images() -> List[Dict]:
    """
    Load reference layout images for vision-based generation.
    
    Returns list of dicts with 'type', 'image_url' for OpenAI vision format.
    Images should be in the layout_references/ directory.
    """
    images = []
    
    if not REFERENCE_IMAGES_DIR.exists():
        # Create directory and return empty (will use text examples)
        REFERENCE_IMAGES_DIR.mkdir(exist_ok=True)
        return images
    
    # Supported image formats
    supported_formats = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
    
    for img_path in REFERENCE_IMAGES_DIR.iterdir():
        if img_path.suffix.lower() in supported_formats:
            try:
                with open(img_path, 'rb') as f:
                    img_data = base64.b64encode(f.read()).decode('utf-8')
                
                # Determine media type
                media_type = {
                    '.png': 'image/png',
                    '.jpg': 'image/jpeg',
                    '.jpeg': 'image/jpeg',
                    '.gif': 'image/gif',
                    '.webp': 'image/webp'
                }.get(img_path.suffix.lower(), 'image/png')
                
                images.append({
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{media_type};base64,{img_data}",
                        "detail": "low"  # Use low detail to save tokens
                    }
                })
                print(f"[LLM_LAYOUT] Loaded reference image: {img_path.name}")
                
            except Exception as e:
                print(f"[LLM_LAYOUT] Failed to load {img_path.name}: {e}")
    
    return images


# ═══════════════════════════════════════════════════════════════════════════════
# DATA STRUCTURES (compatible with existing layout_generator.py)
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class GeneratedRoom:
    """A generated room with position and connections"""
    room_id: str
    name: str
    x: float
    y: float
    width: float
    height: float
    connections: List[str] = field(default_factory=list)
    door_positions: List[Tuple[float, float]] = field(default_factory=list)
    
    @property
    def center(self) -> Tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)
    
    @property
    def polygon(self) -> List[Tuple[float, float]]:
        return [
            (self.x, self.y),
            (self.x + self.width, self.y),
            (self.x + self.width, self.y + self.height),
            (self.x, self.y + self.height)
        ]


@dataclass
class GeneratedWall:
    """A wall segment"""
    wall_id: str
    start: Tuple[float, float]
    end: Tuple[float, float]
    room_a: str
    room_b: Optional[str]
    has_door: bool = False
    door_position: float = 0.5


@dataclass
class GeneratedObstacle:
    """A furniture/obstacle piece"""
    obstacle_id: str
    name: str
    x: float
    y: float
    width: float
    height: float
    obstacle_type: str = "furniture"


@dataclass
class GeneratedLayout:
    """Complete generated layout"""
    width: float
    height: float
    rooms: Dict[str, GeneratedRoom] = field(default_factory=dict)
    walls: List[GeneratedWall] = field(default_factory=list)
    obstacles: List[GeneratedObstacle] = field(default_factory=list)
    
    def get_zone_polygons(self) -> Dict[str, List[Tuple[float, float]]]:
        return {room_id: room.polygon for room_id, room in self.rooms.items()}
    
    def get_door_positions(self) -> List[Tuple[float, float]]:
        positions = []
        for wall in self.walls:
            if wall.has_door:
                dx = wall.end[0] - wall.start[0]
                dy = wall.end[1] - wall.start[1]
                door_x = wall.start[0] + dx * wall.door_position
                door_y = wall.start[1] + dy * wall.door_position
                positions.append((door_x, door_y))
        return positions


# ═══════════════════════════════════════════════════════════════════════════════
# LAYOUT EXAMPLES - Concrete examples for the LLM to learn from
# ═══════════════════════════════════════════════════════════════════════════════

def layout_rules(width: float, height: float) -> Dict[str, float]:
    """The numbers the map prompt states for a space of this size (card #27).

    clearance is the edge margin and size_cap the 25% cap that _build_layout
    applies to furniture; clearance is rounded up and size_cap down, so the
    parser's edge margin and 25% cap never move or shrink an answer that
    follows the prompt (it still adjusts wall items and per-type sizes).
    """
    min_dim = max(1.0, min(float(width), float(height)))
    return {
        "clearance": math.ceil(round(max(0.8, min(4.0, min_dim * 0.10)) * 10, 6)) / 10,
        "wall_band": round(max(1.2, min(6.0, min_dim * 0.18)), 1),
        "door_space": round(max(1.5, min(6.0, min_dim * 0.22)), 1),
        "size_cap": math.floor(round(max(1.0, min_dim * 0.25) * 10, 6)) / 10,
    }


def _num(value: float) -> str:
    """A number as the prompt writes it: 12.0 -> '12', 2.25 -> '2.25'."""
    return f"{float(value):.2f}".rstrip("0").rstrip(".")


# Every example uses its own example room (or area) of this size, in metres.
# The prompt says so and gives that room's rule numbers, and every example
# follows every rule the prompt states (tests/test_layout_prompt_rules.py).
EXAMPLE_ROOM = (12, 10)

LAYOUT_EXAMPLES = """
## EXAMPLE 1: Audit Office (example room 12 x 10 m)
Scene: "A cramped audit office with fluorescent lighting"

```json
{
  "rooms": [
    {"id": "office", "name": "Audit Office", "x": 0, "y": 0, "width": 12, "height": 10}
  ],
  "walls": [
    {"id": "top_wall", "start": [0, 0], "end": [12, 0], "has_door": false},
    {"id": "bottom_wall", "start": [0, 10], "end": [12, 10], "has_door": true, "door_position": 0.5},
    {"id": "left_wall", "start": [0, 0], "end": [0, 10], "has_door": false},
    {"id": "right_wall", "start": [12, 0], "end": [12, 10], "has_door": false}
  ],
  "furniture": [
    {"name": "Window", "x": 5, "y": 0, "width": 2, "height": 0.2, "type": "window"},
    {"name": "Desk", "x": 8.5, "y": 1, "width": 2.4, "height": 1.2, "type": "furniture"},
    {"name": "Office Chair", "x": 9.2, "y": 2.5, "width": 0.7, "height": 0.7, "type": "furniture"},
    {"name": "Filing Cabinet", "x": 1, "y": 1, "width": 1.2, "height": 0.8, "type": "furniture"},
    {"name": "Filing Cabinet", "x": 2.4, "y": 1, "width": 1.2, "height": 0.8, "type": "furniture"},
    {"name": "Bookshelf", "x": 1, "y": 3.5, "width": 1.2, "height": 2, "type": "furniture"},
    {"name": "Visitor Chair", "x": 8, "y": 4, "width": 0.7, "height": 0.7, "type": "furniture"},
    {"name": "Waste Bin", "x": 7.6, "y": 1, "width": 0.6, "height": 0.6, "type": "decoration"},
    {"name": "Potted Plant", "x": 10.2, "y": 8.2, "width": 0.6, "height": 0.6, "type": "decoration"},
    {"name": "Coat Rack", "x": 1, "y": 8.2, "width": 0.6, "height": 0.6, "type": "decoration"}
  ]
}
```

Key principles applied:
- Desk against the top wall, chair at the desk, visitor chair facing it
- Filing cabinets and bookshelf along the left wall
- Window on the top wall line; door in the bottom wall with open floor around it
- Plant and coat rack in corners

## EXAMPLE 2: Diner (example room 12 x 10 m, two rooms)
Scene: "A classic diner with a counter, booths and a kitchen behind a wall"

```json
{
  "rooms": [
    {"id": "dining", "name": "Dining Area", "x": 0, "y": 0, "width": 8, "height": 10},
    {"id": "kitchen", "name": "Kitchen", "x": 8, "y": 0, "width": 4, "height": 10}
  ],
  "walls": [
    {"id": "top_wall", "start": [0, 0], "end": [12, 0], "has_door": false},
    {"id": "bottom_wall", "start": [0, 10], "end": [12, 10], "has_door": true, "door_position": 0.25},
    {"id": "left_wall", "start": [0, 0], "end": [0, 10], "has_door": false},
    {"id": "right_wall", "start": [12, 0], "end": [12, 10], "has_door": false},
    {"id": "kitchen_wall", "start": [8, 0], "end": [8, 10], "has_door": true, "door_position": 0.5}
  ],
  "furniture": [
    {"name": "Window", "x": 0, "y": 7, "width": 0.2, "height": 1.5, "type": "window"},
    {"name": "Counter", "x": 4, "y": 1, "width": 2.5, "height": 0.8, "type": "furniture"},
    {"name": "Counter Stool", "x": 4.4, "y": 2.2, "width": 0.6, "height": 0.6, "type": "furniture"},
    {"name": "Counter Stool", "x": 5.4, "y": 2.2, "width": 0.6, "height": 0.6, "type": "furniture"},
    {"name": "Booth", "x": 1, "y": 1, "width": 1.6, "height": 1.2, "type": "furniture"},
    {"name": "Booth", "x": 1, "y": 3, "width": 1.6, "height": 1.2, "type": "furniture"},
    {"name": "Booth", "x": 1, "y": 5, "width": 1.6, "height": 1.2, "type": "furniture"},
    {"name": "Jukebox", "x": 6.8, "y": 8.2, "width": 0.8, "height": 0.8, "type": "equipment"},
    {"name": "Sink", "x": 8.2, "y": 1, "width": 1, "height": 0.7, "type": "equipment"},
    {"name": "Stove", "x": 9.5, "y": 1, "width": 1.2, "height": 0.8, "type": "equipment"},
    {"name": "Fridge", "x": 9.8, "y": 7.6, "width": 1, "height": 0.9, "type": "equipment"}
  ]
}
```

Key principles applied:
- The two rooms together cover the whole 12 x 10 m; the kitchen wall runs along their shared edge
- Counter against the top wall, stools in front of it
- Booths along the left wall, window on the left wall line
- Open floor around the front door and the kitchen door
"""

# ═══════════════════════════════════════════════════════════════════════════════
# EXTERIOR LAYOUT EXAMPLES (Streets, Alleys, Outdoor Areas)
# ═══════════════════════════════════════════════════════════════════════════════

EXTERIOR_LAYOUT_EXAMPLES = """
## EXAMPLE 1: Back Alley (example area 20 x 10 m)
Scene: "A narrow back alley between two buildings, dimly lit with scattered debris"

```json
{
  "rooms": [
    {"id": "alley", "name": "Back Alley", "x": 0, "y": 0, "width": 20, "height": 10}
  ],
  "walls": [
    {"id": "building_top", "start": [0, 0], "end": [20, 0], "has_door": true, "door_position": 0.3},
    {"id": "building_bottom", "start": [0, 10], "end": [20, 10], "has_door": true, "door_position": 0.7}
  ],
  "furniture": [
    {"name": "Window", "x": 9, "y": 9.8, "width": 1.5, "height": 0.2, "type": "window"},
    {"name": "Dumpster", "x": 1.5, "y": 1, "width": 2, "height": 1.2, "type": "container"},
    {"name": "Trash Bags", "x": 3.8, "y": 1, "width": 1, "height": 0.8, "type": "debris"},
    {"name": "Fire Escape Ladder", "x": 9, "y": 1, "width": 0.6, "height": 2, "type": "structure"},
    {"name": "Manhole Cover", "x": 8, "y": 4.4, "width": 0.8, "height": 0.8, "type": "terrain"},
    {"name": "Puddle", "x": 11, "y": 4.5, "width": 1.5, "height": 1, "type": "terrain"},
    {"name": "Streetlight", "x": 5, "y": 8.2, "width": 0.6, "height": 0.6, "type": "lighting"},
    {"name": "Wooden Crates", "x": 16, "y": 7.8, "width": 1.2, "height": 1, "type": "container"},
    {"name": "Cardboard Boxes", "x": 17.6, "y": 7.6, "width": 1, "height": 0.8, "type": "debris"}
  ]
}
```

Key principles applied:
- Walls are the two building facades on the top and bottom lines; the ends of the alley are open
- Dumpster, bags and crates along the facades
- Clear lane down the middle
- Window on the bottom facade line

## EXAMPLE 2: Rooftop (example area 12 x 10 m)
Scene: "A flat rooftop with HVAC machines and a water tank"

```json
{
  "rooms": [
    {"id": "rooftop", "name": "Rooftop", "x": 0, "y": 0, "width": 12, "height": 10}
  ],
  "walls": [
    {"id": "parapet_top", "start": [0, 0], "end": [12, 0], "has_door": false},
    {"id": "parapet_bottom", "start": [0, 10], "end": [12, 10], "has_door": false},
    {"id": "parapet_left", "start": [0, 0], "end": [0, 10], "has_door": false},
    {"id": "parapet_right", "start": [12, 0], "end": [12, 10], "has_door": false}
  ],
  "furniture": [
    {"name": "Stairwell Hut", "x": 1, "y": 1, "width": 2, "height": 2, "type": "structure"},
    {"name": "Pigeon Coop", "x": 4.5, "y": 1, "width": 2, "height": 1, "type": "structure"},
    {"name": "HVAC Unit", "x": 8.6, "y": 1, "width": 2.4, "height": 1.6, "type": "equipment"},
    {"name": "Antenna", "x": 10.2, "y": 4.5, "width": 0.6, "height": 0.6, "type": "equipment"},
    {"name": "Tarp-Covered Crates", "x": 5, "y": 4.5, "width": 1.2, "height": 1, "type": "container"},
    {"name": "HVAC Unit", "x": 8.6, "y": 7, "width": 2, "height": 2, "type": "equipment"},
    {"name": "Water Tank", "x": 1, "y": 6.6, "width": 2.4, "height": 2.4, "type": "structure"},
    {"name": "Vent Shaft", "x": 5, "y": 8, "width": 0.8, "height": 0.8, "type": "equipment"}
  ]
}
```

Key principles applied:
- Low parapet walls on all four lines, no doors; the stairwell hut is the way in
- HVAC machines and the water tank in corners
- Open middle for movement
"""

# ═══════════════════════════════════════════════════════════════════════════════
# EXTERIOR DESIGN PRINCIPLES
# ═══════════════════════════════════════════════════════════════════════════════

EXTERIOR_DESIGN_PRINCIPLES = """
## EXTERIOR LAYOUT PRINCIPLES FOR REALISTIC OUTDOOR SPACES
- Street furniture (lamps, benches, hydrants) runs along the building facades
- Trash, crates and puddles are scattered naturally, not in rows
- Large items (dumpsters, vehicles, structures) act as landmarks
- Objects never block the main lane entirely

Typical outdoor elements:
- **Lighting**: Streetlights, neon signs, building lights
- **Urban debris**: Trash bags, cardboard, puddles, broken items
- **Structures**: Fire escapes, phone booths, newsstands, bus stops
- **Vehicles**: Parked cars, motorcycles, delivery trucks
- **Terrain**: Puddles, grates, manhole covers, curbs
"""


# ═══════════════════════════════════════════════════════════════════════════════
# INTERIOR DESIGN PRINCIPLES
# ═══════════════════════════════════════════════════════════════════════════════

DESIGN_PRINCIPLES = """
## INTERIOR DESIGN PRINCIPLES FOR REALISTIC LAYOUTS
- **Against Walls**: Large furniture (beds, desks, wardrobes, counters) stands against walls
- **Functional Groupings**: Related items together (bed + nightstands, desk + chair)
- **Activity Zones**: Group furniture by function and spread the groups over the room
- **Corner Usage**: Corners are good for storage, plants, lamps, waste bins

Common mistakes to avoid:
- ❌ Large furniture standing alone in the middle of the room
- ❌ Blocking the entrance/door
- ❌ Items overlapping each other
- ❌ No clear walking paths
- ❌ Everything in a straight line
- ❌ Empty corners
"""


# ═══════════════════════════════════════════════════════════════════════════════
# LLM LAYOUT GENERATOR
# ═══════════════════════════════════════════════════════════════════════════════

# The map call's own max_tokens (card #27). The thinking room (ai_thinking.py)
# is added on top, so 20,000 are sent with AI_THINKING unset. At 4000 (8000
# sent) the thinking used the whole limit in 2 of 3 live starts and left an
# empty answer. The limit is also the ceiling: billing is per token used.
LAYOUT_ANSWER_LIMIT = 16000

class LLMLayoutGenerator:
    """
    Uses an LLM to generate realistic room layouts.
    
    The LLM receives:
    1. Scene description and context
    2. Concrete examples of good layouts
    3. Interior design principles
    4. Output format specification
    
    And returns a structured JSON layout.
    """
    
    def __init__(self, width: float = DEFAULT_MAP_WIDTH, height: float = DEFAULT_MAP_HEIGHT, use_vision: bool = True):
        self.width = width
        self.height = height
        self.client = OpenRouterConfig.create_client()
        self.use_vision = use_vision
        
        # Use role-based model selection for layout generation
        # This allows easy configuration changes in openrouter_config.py
        self.model = OpenRouterConfig.get_model_for_role("layout_generation")
        
        # Load reference images for vision-based generation
        self.reference_images = []
        if use_vision:
            self.reference_images = get_reference_images()
            if self.reference_images:
                print(f"[LLM_LAYOUT] Loaded {len(self.reference_images)} reference images for vision")
        
        print(f"[LLM_LAYOUT] Initialized with model: {self.model} (vision: {use_vision and len(self.reference_images) > 0})")
    
    def generate(self, 
                 scene_description: str,
                 location_name: str,
                 location_type: str = "interior",
                 zone_names: List[str] = None) -> GeneratedLayout:
        """
        Generate a layout using LLM.
        
        Args:
            scene_description: Narrative description of the space
            location_name: Name of the location
            location_type: Type (interior, exterior, etc.)
            zone_names: Optional list of zone/room names
            
        Returns:
            GeneratedLayout with rooms, walls, and furniture
        """
        # Detect exterior vs interior
        is_exterior = self._is_exterior_location(location_name, location_type)
        if is_exterior:
            print(f"[LLM_LAYOUT] 🌆 EXTERIOR location detected: {location_name}")
        else:
            print(f"[LLM_LAYOUT] 🏠 INTERIOR location: {location_name}")
        
        prompt = self._build_prompt(scene_description, location_name, location_type, zone_names)
        
        try:
            # Build message content - with or without images
            if self.use_vision and self.reference_images:
                # Vision-based: include reference images
                content = self._build_vision_content(prompt)
                messages = [{"role": "user", "content": content}]
            else:
                # Text-only
                messages = [{"role": "user", "content": prompt}]
            
            response = robust_llm_call(
                client=self.client,
                messages=messages,
                model=self.model,
                temperature=0.3,  # Lower for more consistent layouts
                max_tokens=LAYOUT_ANSWER_LIMIT,
                max_retries=3,
                call_name="LAYOUT_GENERATION"
            )
            
            # Parse the JSON response
            layout_data = self._parse_response(response)
            
            # Convert to GeneratedLayout
            return self._build_layout(layout_data)
            
        except Exception as e:
            print(f"[LLM_LAYOUT] Error generating layout: {e}")
            # Fall back to simple layout
            return self._fallback_layout(location_name)
    
    def _is_exterior_location(self, location_name: str, location_type: str) -> bool:
        """Detect if this is an exterior/outdoor location. Uses shared utility function."""
        return is_exterior_location(location_name, location_type)
    
    def _build_prompt(self, 
                      scene_description: str,
                      location_name: str,
                      location_type: str,
                      zone_names: List[str]) -> str:
        """Build the prompt for layout generation."""
        
        zones_str = ""
        if zone_names:
            zones_str = f"\nZones/Areas to include: {', '.join(zone_names)}"
        
        # Detect if this is an exterior location
        is_exterior = self._is_exterior_location(location_name, location_type)
        
        if is_exterior:
            return self._build_exterior_prompt(scene_description, location_name, location_type, zones_str)
        else:
            return self._build_interior_prompt(scene_description, location_name, location_type, zones_str)
    
    def _build_interior_prompt(self, scene_description: str, location_name: str, 
                                location_type: str, zones_str: str) -> str:
        """Build prompt for interior locations."""
        w, h = _num(self.width), _num(self.height)
        rules = layout_rules(self.width, self.height)
        m, band, door, cap = rules["clearance"], rules["wall_band"], rules["door_space"], rules["size_cap"]
        x_max, y_max = float(self.width) - m, float(self.height) - m
        return f"""You are an interior designer and spatial layout expert. Generate a realistic room layout for a simulation.

## LOCATION DETAILS
- **Name**: {location_name}
- **Type**: {location_type}
- **Size**: {w} m x {h} m
- **Description**: {scene_description}
{zones_str}

{self._coordinates_text()}

## RULES FOR YOUR ROOM
These rules use your room's own numbers, and all of them can be met at the same time.
1. **ROOMS**: A single room is x 0, y 0, width {w}, height {h}. Several rooms (zones) together cover exactly 0 to {w} in x and 0 to {h} in y, without overlapping.
2. **WALLS**: Each wall is a straight line from "start" to "end". Outer walls lie on the four wall lines above; an inner wall runs along the edge two rooms share. A door is set on a wall with "has_door": true and "door_position" from 0 to 1 (the fraction of the way from "start" to "end").
3. **CLEARANCE (furniture only)**: Every furniture item lies fully inside {_num(m)} to {_num(x_max)} in x and {_num(m)} to {_num(y_max)} in y: x >= {_num(m)}, x + width <= {_num(x_max)}, y >= {_num(m)}, y + height <= {_num(y_max)}. No furniture crosses an inner wall.
4. **DOORS AND WINDOWS sit ON a wall line**. A door is normally set on its wall (rule 2). If you also list a door, gate or window as an item, one side of it lies on the wall line: x = 0, x + width = {w}, y = 0 or y + height = {h}. Door, gate and window items are exempt from the clearance (rule 3), against-a-wall (rule 5) and door-space (rule 6) rules. Doors are about 1.0 m wide and 0.2-0.6 m deep; windows are 0.2 m deep.
5. **AGAINST A WALL** means as close as the clearance allows. Wall furniture (desks, beds, shelves, counters, wardrobes) has one side within {_num(band)} m of the clearance line: x <= {_num(m + band)}, x + width >= {_num(x_max - band)}, y <= {_num(m + band)} or y + height >= {_num(y_max - band)}.
6. **DOOR SPACE (furniture only; door, gate and window items are exempt)**: Keep at least {_num(door)} m of open floor around every door: no furniture closer than {_num(door)} m to the middle of a door.
7. **SIZES (meters)**: No item is wider or deeper than {_num(cap)} m (a quarter of the room's shorter side); where a range below goes above {_num(cap)} m, stop at {_num(cap)} m. A range gives the item's longer side.
   - Debris (bones, rubble, broken stone): usually 1-3m, rarely up to 4m (never room-filling)
   - Small items (chairs, crates, bins, stools): 0.6-1.5m
   - Medium items (tables, desks, terminals, cabinets): 1.2-3.0m
   - Large items (beds, counters, shelves, racks): 2.0-4.5m
8. **NO OVERLAP**: Furniture must NOT overlap (check positions AND sizes - an item at x = 2 with width 1.5 covers x = 2 to 3.5).
9. **PATHS**: Leave a clear walking path from each door to the key areas and between furniture groups.
10. **COUNT**: Include 6-10 furniture pieces for a lived-in feel (doors and windows do not count). Use fewer if the room cannot fit them under these rules; rule 11 comes first.
11. **INCLUDE ALL OBJECTS MENTIONED IN THE SCENE DESCRIPTION** - this is the most important rule! If the mentioned objects cannot all fit under these rules, keep every mentioned object at the smallest size in its range, never larger than the size cap in rule 7, and drop unmentioned ones.

{DESIGN_PRINCIPLES}

{self._examples_intro("room")}
{LAYOUT_EXAMPLES}

## YOUR TASK
Generate a realistic layout for "{location_name}" based on the description. 

**CRITICAL: EXTRACT OBJECTS FROM SCENE DESCRIPTION**
The scene description mentions specific objects, furniture, and environmental details. You MUST:
1. **IDENTIFY** all concrete objects mentioned in the description (terminals, desks, storage, equipment, etc.)
2. **INCLUDE** these specific objects in your furniture list - don't just use generic furniture
3. **MATCH** the scene's atmosphere - if it mentions "cramped back office", make it feel cramped with appropriate furniture density

For example, if the description mentions:
- "audit terminal" → Include "Audit Terminal" as furniture
- "refrigerated storage drawer" → Include "Refrigerated Storage Unit" as furniture  
- "HEM canisters" → Include "HEM Canister Rack" or "Discarded HEM Canisters" as furniture
- "biometric lock" → The storage unit should exist for the lock to be on

**OUTPUT FORMAT:**
Return ONLY valid JSON in this exact format (the numbers shown are for your room):
```json
{{
  "rooms": [
    {{"id": "room_id", "name": "Room Name", "x": 0, "y": 0, "width": {w}, "height": {h}}}
  ],
  "walls": [
    {{"id": "top_wall", "start": [0, 0], "end": [{w}, 0], "has_door": false}},
    {{"id": "bottom_wall", "start": [0, {h}], "end": [{w}, {h}], "has_door": true, "door_position": 0.5}},
    {{"id": "left_wall", "start": [0, 0], "end": [0, {h}], "has_door": false}},
    {{"id": "right_wall", "start": [{w}, 0], "end": [{w}, {h}], "has_door": false}}
  ],
  "furniture": [
    {{"name": "Item Name", "x": {_num(m)}, "y": {_num(m)}, "width": {_num(min(1.2, cap))}, "height": {_num(min(0.8, cap))}, "type": "furniture"}}
  ]
}}
```

Generate the layout now:"""

    def _coordinates_text(self) -> str:
        """The one statement of scale and coordinates, in this space's own numbers."""
        w, h = _num(self.width), _num(self.height)
        return f"""## COORDINATES (the only scale for your answer)
- This space is {w} m wide (x) and {h} m deep (y). 1 unit = 1 meter; every number in your answer uses this scale.
- (0, 0) is the top-left corner; x grows to the right, y grows downward.
- The outer walls are exactly the lines x = 0 (left), x = {w} (right), y = 0 (top) and y = {h} (bottom).
- In "rooms" and "furniture", x and y are the TOP-LEFT corner of the rectangle; it covers x to x + width and y to y + height."""

    def _examples_intro(self, space: str) -> str:
        """Says the examples have their own size and must not be copied."""
        rules = layout_rules(*EXAMPLE_ROOM)
        if space == "room":
            numbers = (f"the clearance is {_num(rules['clearance'])} m, the wall band {_num(rules['wall_band'])} m, "
                       f"the door space {_num(rules['door_space'])} m and the size cap {_num(rules['size_cap'])} m")
        else:
            numbers = f"the clearance is {_num(rules['clearance'])} m and the size cap {_num(rules['size_cap'])} m"
        return f"""## EXAMPLE LAYOUTS (example spaces, NOT your {space})
Each example has its own size, given in its title; all of them have a shorter side of {_num(min(EXAMPLE_ROOM))} m, so for them {numbers}. They follow every rule above with those numbers. Your {space} is {_num(self.width)} m x {_num(self.height)} m: take every number from the rules for your {space} and never copy the examples' coordinates."""

    def _build_exterior_prompt(self, scene_description: str, location_name: str,
                                location_type: str, zones_str: str) -> str:
        """Build prompt for exterior/outdoor locations."""
        w, h = _num(self.width), _num(self.height)
        rules = layout_rules(self.width, self.height)
        m, cap = rules["clearance"], rules["size_cap"]
        x_max, y_max = float(self.width) - m, float(self.height) - m
        return f"""You are an urban planner and outdoor space designer. Generate a realistic EXTERIOR layout for a simulation.

## LOCATION DETAILS
- **Name**: {location_name}
- **Type**: {location_type} (OUTDOOR/EXTERIOR)
- **Size**: {w} m x {h} m
- **Description**: {scene_description}
{zones_str}

{self._coordinates_text()}

## RULES FOR YOUR AREA
These rules use your area's own numbers, and all of them can be met at the same time.
1. **AREAS**: A single area is x 0, y 0, width {w}, height {h}. Several areas (zones) together cover exactly 0 to {w} in x and 0 to {h} in y, without overlapping.
2. **THIS IS AN OUTDOOR SPACE - NOT AN ENCLOSED ROOM:** Walls are BUILDING FACADES or boundaries. Each wall is a straight line from "start" to "end" on one of the four wall lines above; an open side has no wall.
   - For streets/alleys: walls on 2 opposite sides only (left and right OR top and bottom)
   - For rooftops: low parapet walls on all 4 sides
   - For parks/plazas: minimal or NO walls
   A door in a facade is set with "has_door": true and "door_position" from 0 to 1 (the fraction of the way from "start" to "end").
3. **CLEARANCE (outdoor objects only)**: Every object in "furniture" lies fully inside {_num(m)} to {_num(x_max)} in x and {_num(m)} to {_num(y_max)} in y: x >= {_num(m)}, x + width <= {_num(x_max)}, y >= {_num(m)}, y + height <= {_num(y_max)}.
4. **DOORS AND WINDOWS sit ON a wall line**. If you list a door, gate or window as an item, one side of it lies on the wall line: x = 0, x + width = {w}, y = 0 or y + height = {h}. Door, gate and window items are exempt from the clearance (rule 3) and placement (rule 7) rules.
5. **SIZES (meters)**: No object is wider or deeper than {_num(cap)} m (a quarter of the area's shorter side); where a range below goes above {_num(cap)} m, stop at {_num(cap)} m. A range gives the item's longer side.
   - Small items (trash cans, hydrants, lamps): 0.6-1.5m
   - Medium items (benches, crates, phone booths): 1.0-2.5m
   - Large items (dumpsters, vehicles, structures): 2.0-5.0m
6. Objects must NOT overlap (check positions and sizes)
7. **OUTDOOR ELEMENT PLACEMENT:**
   - DUMPSTERS, CRATES, DEBRIS → Along building walls/edges
   - STREETLIGHTS, BENCHES, HYDRANTS → Along sidewalk areas (near the facades)
   - VEHICLES → Parked at the side of the road or in parking areas, not across the main lane
   - PUDDLES, MANHOLES, GRATES → Scattered in walkable areas
   - Keep a clear lane through the middle for foot/vehicle traffic
8. Include 6-12 outdoor elements for a realistic urban feel (doors, gates and windows do not count); use fewer if the area cannot fit them under these rules

{EXTERIOR_DESIGN_PRINCIPLES}

{self._examples_intro("area")}
{EXTERIOR_LAYOUT_EXAMPLES}

## YOUR TASK
Generate a realistic OUTDOOR layout for "{location_name}" based on the description.

**OUTPUT FORMAT:**
Return ONLY valid JSON in this exact format (the numbers shown are for your area):
```json
{{
  "rooms": [
    {{"id": "area_id", "name": "Area Name", "x": 0, "y": 0, "width": {w}, "height": {h}}}
  ],
  "walls": [
    {{"id": "facade_top", "start": [0, 0], "end": [{w}, 0], "has_door": true, "door_position": 0.5}}
  ],
  "furniture": [
    {{"name": "Dumpster", "x": {_num(m)}, "y": {_num(m)}, "width": {_num(min(2.0, cap))}, "height": {_num(min(1.2, cap))}, "type": "container"}}
  ]
}}
```

Generate the EXTERIOR layout now:"""
    
    def _build_vision_content(self, text_prompt: str) -> List[Dict]:
        """
        Build vision-enabled content with reference images.
        
        Returns a list of content items for the OpenAI vision API format:
        [
            {"type": "text", "text": "..."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}},
            ...
        ]
        """
        content = []
        
        # Add instruction about the reference images
        intro = """I'm providing reference images of GOOD room layouts. They show style only: their scale and coordinates are not your room's, so take every number from the text below. Study these examples:
- Notice how furniture is placed AGAINST WALLS, not floating in the center
- Notice clear PATHWAYS from doors to key areas
- Notice FUNCTIONAL GROUPINGS (desk+chair, bed+nightstand)
- Notice how CORNERS are used for storage/decoration

After studying these examples, generate a layout following the same principles.

"""
        
        # Add reference images first
        for img in self.reference_images:
            content.append(img)
        
        # Add the main prompt with intro
        content.append({
            "type": "text",
            "text": intro + text_prompt
        })
        
        return content
    
    def _parse_response(self, response: str) -> Dict:
        """Parse the LLM response to extract JSON."""
        import re
        
        # Try to find JSON in the response
        json_match = re.search(r'```json\s*(.*?)\s*```', response, re.DOTALL)
        if json_match:
            json_str = json_match.group(1)
        else:
            # Try to find raw JSON
            json_match = re.search(r'\{.*\}', response, re.DOTALL)
            if json_match:
                json_str = json_match.group(0)
            else:
                raise ValueError("No JSON found in response")
        
        return json.loads(json_str)
    
    def _build_layout(self, data: Dict) -> GeneratedLayout:
        """Convert parsed JSON to GeneratedLayout."""
        layout = GeneratedLayout(width=self.width, height=self.height)
        
        # Add rooms
        for room_data in data.get("rooms", []):
            room = GeneratedRoom(
                room_id=room_data.get("id", f"room_{len(layout.rooms)+1}"),
                name=room_data.get("name", "Room"),
                x=float(room_data.get("x", 10)),
                y=float(room_data.get("y", 10)),
                width=float(room_data.get("width", self.width - 20)),
                height=float(room_data.get("height", self.height - 20))
            )
            layout.rooms[room.room_id] = room
        
        # If no rooms, create a default one
        if not layout.rooms:
            layout.rooms["main"] = GeneratedRoom(
                room_id="main",
                name="Main Area",
                x=10, y=10,
                width=self.width - 20,
                height=self.height - 20
            )
        
        # Add walls
        for wall_data in data.get("walls", []):
            start = wall_data.get("start", [10, 10])
            end = wall_data.get("end", [self.width - 10, 10])
            
            wall = GeneratedWall(
                wall_id=wall_data.get("id", f"wall_{len(layout.walls)+1}"),
                start=(float(start[0]), float(start[1])),
                end=(float(end[0]), float(end[1])),
                room_a=list(layout.rooms.keys())[0] if layout.rooms else "main",
                room_b=None,
                has_door=wall_data.get("has_door", False),
                door_position=float(wall_data.get("door_position", 0.5))
            )
            layout.walls.append(wall)
        
        # Add default walls if none provided
        if not layout.walls:
            layout.walls = self._create_default_walls(layout)
        
        # Add furniture/obstacles with validation
        for i, furn_data in enumerate(data.get("furniture", [])):
            # Get raw values
            x = float(furn_data.get("x", 50))
            y = float(furn_data.get("y", 50))
            width = float(furn_data.get("width", 15))
            height = float(furn_data.get("height", 15))

            ftype = str(furn_data.get("type", "") or "").lower()
            fname = str(furn_data.get("name", "") or "").lower()

            min_dim = max(1.0, min(float(self.width), float(self.height)))
            frac_cap = max(1.0, min_dim * 0.25)

            min_w = 0.6
            min_h = 0.6
            max_w = frac_cap
            max_h = frac_cap

            if ftype in ["door", "portal", "exit", "entrance"] or any(k in fname for k in ["door", "gate", "exit", "entrance", "hatch", "trapdoor"]):
                min_w, min_h = 0.8, 0.2
                max_w, max_h = min(frac_cap, 1.6), min(frac_cap, 0.8)
            elif ftype in ["debris", "rubble"] or any(k in fname for k in ["bone", "bones", "rubble", "debris", "wreckage", "blocks", "collapsed"]):
                min_w, min_h = 0.8, 0.8
                max_w, max_h = min(frac_cap, 4.0), min(frac_cap, 4.0)
            elif any(k in fname for k in ["chair", "stool", "crate", "barrel", "bin", "box"]):
                min_w, min_h = 0.6, 0.6
                max_w, max_h = min(frac_cap, 1.8), min(frac_cap, 1.8)
            elif any(k in fname for k in ["bed", "bunk", "cot"]):
                min_w, min_h = 1.8, 0.8
                max_w, max_h = min(frac_cap, 3.2), min(frac_cap, 2.2)
            elif any(k in fname for k in ["table", "desk", "terminal", "console", "cabinet", "shelf", "counter", "workbench"]):
                min_w, min_h = 1.2, 0.8
                max_w, max_h = min(frac_cap, 4.5), min(frac_cap, 3.0)

            width = max(min_w, min(width, max_w))
            height = max(min_h, min(height, max_h))
            
            # Clamp positions to stay within walls (with margin for the furniture size)
            margin = max(0.8, min(4.0, min_dim * 0.10))
            max_x = max(margin, float(self.width) - margin - width)
            max_y = max(margin, float(self.height) - margin - height)
            x = max(margin, min(x, max_x))
            y = max(margin, min(y, max_y))
            
            obs = GeneratedObstacle(
                obstacle_id=f"obs_{i+1}",
                name=furn_data.get("name", "Furniture"),
                x=x,
                y=y,
                width=width,
                height=height,
                obstacle_type=furn_data.get("type", "furniture")
            )
            layout.obstacles.append(obs)
        
        return layout
    
    def _create_default_walls(self, layout: GeneratedLayout) -> List[GeneratedWall]:
        """Create default walls around the room."""
        room = list(layout.rooms.values())[0] if layout.rooms else None
        if not room:
            return []
        
        walls = []
        # North wall (top)
        walls.append(GeneratedWall(
            wall_id="wall_north",
            start=(room.x, room.y + room.height),
            end=(room.x + room.width, room.y + room.height),
            room_a=room.room_id,
            room_b=None,
            has_door=False
        ))
        # South wall (bottom) with door
        walls.append(GeneratedWall(
            wall_id="wall_south",
            start=(room.x, room.y),
            end=(room.x + room.width, room.y),
            room_a=room.room_id,
            room_b=None,
            has_door=True,
            door_position=0.5
        ))
        # East wall (right)
        walls.append(GeneratedWall(
            wall_id="wall_east",
            start=(room.x + room.width, room.y),
            end=(room.x + room.width, room.y + room.height),
            room_a=room.room_id,
            room_b=None,
            has_door=False
        ))
        # West wall (left)
        walls.append(GeneratedWall(
            wall_id="wall_west",
            start=(room.x, room.y),
            end=(room.x, room.y + room.height),
            room_a=room.room_id,
            room_b=None,
            has_door=False
        ))
        
        return walls
    
    def _fallback_layout(self, location_name: str) -> GeneratedLayout:
        """Create a simple fallback layout if LLM fails."""
        layout = GeneratedLayout(width=self.width, height=self.height)
        
        # Single room
        room = GeneratedRoom(
            room_id="main",
            name=location_name,
            x=10, y=10,
            width=self.width - 20,
            height=self.height - 20
        )
        layout.rooms["main"] = room
        
        # Default walls
        layout.walls = self._create_default_walls(layout)
        
        # Basic furniture based on common patterns
        furniture = [
            ("Desk", 180, 150, 40, 25),
            ("Chair", 165, 135, 12, 12),
            ("Filing Cabinet", 30, 160, 20, 15),
            ("Bookshelf", 30, 80, 20, 50),
            ("Visitor Chair", 140, 100, 12, 12),
            ("Plant", 220, 170, 10, 10),
            ("Waste Bin", 200, 130, 8, 8),
        ]
        
        for i, (name, x, y, w, h) in enumerate(furniture):
            layout.obstacles.append(GeneratedObstacle(
                obstacle_id=f"obs_{i+1}",
                name=name,
                x=x, y=y,
                width=w, height=h,
                obstacle_type="furniture"
            ))
        
        return layout


# ═══════════════════════════════════════════════════════════════════════════════
# CONVENIENCE FUNCTION (drop-in replacement for layout_generator.py)
# ═══════════════════════════════════════════════════════════════════════════════

def generate_layout_for_location_llm(
    zone_names: List[str],
    width: float,
    height: float,
    location_type: str = "interior",
    location_name: str = "Location",
    scene_description: str = ""
) -> GeneratedLayout:
    """
    Generate a layout using LLM (drop-in replacement for generate_layout_for_location).
    
    Args:
        zone_names: List of zone/room names
        width: Location width
        height: Location height
        location_type: Type of location
        location_name: Display name
        scene_description: Narrative description
        
    Returns:
        GeneratedLayout with rooms, walls, and furniture
    """
    generator = LLMLayoutGenerator(width=width, height=height)
    
    # Build description from zone names if not provided
    if not scene_description:
        scene_description = f"A {location_type} space called '{location_name}' containing: {', '.join(zone_names)}"
    
    return generator.generate(
        scene_description=scene_description,
        location_name=location_name,
        location_type=location_type,
        zone_names=zone_names
    )


# ═══════════════════════════════════════════════════════════════════════════════
# TEST
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("Testing LLM Layout Generator...")
    
    # Test with an audit cubicle
    layout = generate_layout_for_location_llm(
        zone_names=["Audit Cubicle"],
        width=DEFAULT_MAP_WIDTH,
        height=DEFAULT_MAP_HEIGHT,
        location_type="office",
        location_name="Audit Cubicle",
        scene_description="A cramped audit cubicle with fluorescent lighting, stacks of paperwork, and a single frosted-glass partition separating it from the hallway."
    )
    
    print(f"\nGenerated layout: {layout.width}x{layout.height}")
    print(f"Rooms: {len(layout.rooms)}")
    for room_id, room in layout.rooms.items():
        print(f"  {room_id}: {room.name} at ({room.x:.1f}, {room.y:.1f}) size {room.width:.1f}x{room.height:.1f}")
    
    print(f"\nWalls: {len(layout.walls)}")
    for wall in layout.walls:
        door_str = " [DOOR]" if wall.has_door else ""
        print(f"  {wall.wall_id}: ({wall.start[0]:.0f},{wall.start[1]:.0f}) -> ({wall.end[0]:.0f},{wall.end[1]:.0f}){door_str}")
    
    print(f"\nFurniture: {len(layout.obstacles)}")
    for obs in layout.obstacles:
        print(f"  {obs.name}: ({obs.x:.0f}, {obs.y:.0f}) size {obs.width:.0f}x{obs.height:.0f}")
    
    print("\n✅ LLM Layout generator test complete!")

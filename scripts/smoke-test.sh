#!/usr/bin/env bash
set -euo pipefail

export SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-dummy}"
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"

python -m pytest test_imports_quick.py test_world_exporter.py test_seed_dev_context.py
python -m pytest -p no:cacheprovider tests/test_replay*.py
node tests/server-contract.test.js
python -m pytest -p no:cacheprovider tests/test_safety_net_*.py
python -m pytest -p no:cacheprovider tests/test_live_timing*.py
python -m pytest -p no:cacheprovider tests/test_lore_distortia*.py
python -m pytest -p no:cacheprovider tests/test_ai_room_and_thinking.py
python -m pytest -p no:cacheprovider tests/test_web_story_window.py
python -m pytest -p no:cacheprovider tests/test_faster_start.py

"""Distortia web story window (card #394): the Narrative window on a web page.

Distortia is a reality simulation. This package shows its story stream, map
strip and typing box in a browser, fed by the same display protocol the pygame
window uses (pygame_narrative_display.py), plus Frank's private box with the
AI's requests, thinking and answers. See docs/web-story-window.md.
"""
import os

# pygame_narrative_display imports pygame when it is installed; keep its greeting out of the logs.
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

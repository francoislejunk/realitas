"""Runs inside the simulation process started by the web runner (web/runner.py).

The same start path as the replay tool's child (replay/_child.py), without its
pins: keep .env out (the AI key comes from the server's environment only),
attach the display, route input, then run the entry script with runpy.

The display: pygame_narrative_display's own client is pointed at the web
Bridge, which speaks the window's protocol. A client with a port and no
subprocess counts as running (NarrativeDisplayClient.is_running), so every
send_*(), get_input_from_display() and make_input_func() call in the simulation
reaches the page unchanged. start_narrative_display() is replaced for this
process only, so it keeps that client instead of opening a pygame window.

Input: input() is routed through get_input_from_display() as well, so prompts
the simulation asks in the terminal (such as the vessel choice) come to the
page's typing box. The prompt and the answer are echoed like a terminal would,
for the terminal tail in Frank's private box.

The map strip: the spatial map runs headless (suppress_own_window=True), the
existing mode in which auto_sync_map() sends map_state to the display. With
--no-map, pygame is blocked like in the replay tool and the strip stays empty.
"""
from __future__ import annotations

import argparse
import builtins
import io
import runpy
import sys
from pathlib import Path


def _neutralise_dotenv() -> None:
    """The simulation calls load_dotenv(override=True); on the server the key comes from the environment."""
    try:
        import dotenv
        import dotenv.main
    except ImportError:
        return

    def load_dotenv(*args, **kwargs):
        return False

    dotenv.load_dotenv = load_dotenv
    dotenv.main.load_dotenv = load_dotenv


def attach_display(port: int):
    """Point pygame_narrative_display's client at the Bridge on ``port``. Returns the module."""
    import pygame_narrative_display as display

    client = display.NarrativeDisplayClient()
    client._port = port   # no subprocess: a client with a port counts as running
    display._client = client
    display.start_narrative_display = lambda: True
    return display


def make_web_input(display):
    """input() for the simulation: asks the page, echoes like a terminal."""
    asking = []

    def web_input(prompt=""):
        if asking:  # the display client falls back to input() when the Bridge is gone
            raise EOFError("the web page's bridge is not reachable")
        prompt = "" if prompt is None else str(prompt)
        out = sys.stdout
        if prompt:
            # A whole line, so the terminal tail shows the prompt before Frank answers it.
            out.write(prompt + "\n")
            try:
                out.flush()
            except Exception:
                pass
        asking.append(True)
        try:
            answer = display.get_input_from_display(prompt)
        finally:
            asking.pop()
        if answer is None:
            raise EOFError("the web page's display is not attached")
        out.write(answer + "\n")
        try:
            out.flush()
        except Exception:
            pass
        return answer

    return web_input


def start_map_strip() -> bool:
    try:
        import pygame_spatial_map
        return bool(pygame_spatial_map.start_pygame_map(suppress_own_window=True))
    except Exception as exc:
        print(f"[web] map strip not available: {type(exc).__name__}: {exc}")
        return False


def _parse(argv):
    parser = argparse.ArgumentParser(prog="python3 -m web.sim_child")
    parser.add_argument("--bridge-port", type=int, required=True)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--no-map", action="store_true")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _parse(argv)
    entry = Path(args.entry).resolve()
    if args.no_map:
        sys.modules["pygame"] = None
        sys.modules["pygame.gfxdraw"] = None
    _neutralise_dotenv()
    display = attach_display(args.bridge_port)
    if not args.no_map:
        start_map_strip()
    sys.stdin = io.StringIO("")
    builtins.input = make_web_input(display)
    sys.argv = [str(entry)]
    runpy.run_path(str(entry), run_name="__main__")


if __name__ == "__main__":
    main()

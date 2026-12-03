"""The web page's side of the Narrative window protocol.

pygame_narrative_display.py runs the Narrative window as a display server that
the simulation talks to over newline-delimited JSON on a loopback TCP socket:

    simulation -> display : {"type": "scene"|"narrator"|..., "text": "..."}
    simulation -> display : {"type": "separator"} / {"type": "vessel_name", "name": "..."}
    simulation -> display : {"type": "map_state", "state": {...}} / {"type": "stop"}
    simulation -> display : {"type": "input_request", "prompt": "..."}   (connection stays open)
    display -> simulation : {"type": "input", "text": "..."}             (on that connection)

Bridge is a display server for that same protocol that keeps what the window
would show (the story stream, the map strip, the vessel name and the waiting
input request) for the web page instead of drawing it. It follows
NarrativeDisplayServer._handle_message and its Enter key handling, so the
simulation and its display client need no change.

theme() hands the page the window's own colours and sizes, read from
pygame_narrative_display, so the page cannot drift from the window.
"""
from __future__ import annotations

import json
import socket
import threading
from typing import Optional

import pygame_narrative_display as narrative
from pygame_narrative_display import MAX_MSGS, MessageType

MESSAGE_TYPES = {member.value for member in MessageType}
READ_TIMEOUT = 5.0
MAX_LINE = 4 * 1024 * 1024

# Stands for the vessel's first name, or "You" (NarrativeDisplayServer._make_block).
VESSEL = "{vessel}"
LABELS = {
    MessageType.SCENE.value: "Perception",
    MessageType.NARRATOR.value: "Perception",
    MessageType.PERCEPTUAL.value: "Perception",
    MessageType.INTERNAL_VOICE.value: "Inner Voice",
    MessageType.IV_VOICE.value: "Inner Voice",
    MessageType.IV_UA.value: VESSEL,
    MessageType.PROMPT.value: VESSEL,
    MessageType.USER_INPUT.value: VESSEL,
    MessageType.SYSTEM.value: None,
    MessageType.SEPARATOR.value: None,
}
# Colours the window writes inline instead of naming (pygame_narrative_display.py line in brackets).
INLINE_COLORS = {
    "map_placeholder": (160, 150, 130),   # [440] "[ Awaiting map data... ]"
    "map_location": (80, 70, 55),         # [451] location name
    "map_obstacle": (140, 100, 70),       # [483]
    "map_actor_name": (30, 30, 30),       # [500]
    "waiting": (85, 195, 115),            # [520, 526] dot and "Your turn, ..."
    "dot_idle": (55, 50, 80),             # [520]
    "prompt_idle": (60, 56, 88),          # [600] the ">" while nothing is asked
}
ACTOR_COLORS = {                          # [486-491]
    "ua": (50, 150, 80),
    "nua": (70, 130, 200),
    "mnua": (220, 180, 50),
    "inua": (140, 100, 70),
}
ACTOR_COLOR_OTHER = (100, 100, 100)       # [495]
CHROME = ("BG_COLOR", "BG_HEADER", "BG_INPUT", "CHROME_LINE", "TITLE_COLOR", "STATUS_COLOR",
          "BORDER_IDLE", "BORDER_ACTIVE", "BAR_BG", "BAR_FG", "MAP_BG", "MAP_FLOOR", "MAP_WALL", "MAP_DIVIDER")
SIZES = ("DEFAULT_W", "HEADER_H", "INPUT_H", "SCROLLBAR_W", "PAD", "ACCENT_W", "ACCENT_MARG", "ACCENT_PAD",
         "MSG_PAD_Y", "MSG_GAP", "LINE_GAP", "FONT_BODY", "FONT_LABEL", "FONT_INPUT", "FONT_TITLE",
         "MAP_H", "DIVIDER_H", "MAP_PAD")
FONTS = ["Consolas", "Courier New", "Lucida Console", "DejaVu Sans Mono", "Liberation Mono", "Courier"]


def rgb(color) -> Optional[str]:
    return None if color is None else "rgb({}, {}, {})".format(*color)


def theme() -> dict:
    """The Narrative window's look: colours per message type, chrome, sizes and fonts."""
    types = {}
    for member in MessageType:
        types[member.value] = {
            "color": rgb(narrative.TYPE_COLORS[member]),
            "accent": rgb(narrative.ACCENT_COLORS.get(member)),
            "tint": rgb(narrative.BG_TINTS.get(member)),
            "label": LABELS.get(member.value),
        }
    return {
        "types": types,
        "chrome": {name: rgb(getattr(narrative, name)) for name in CHROME},
        "inline": {name: rgb(color) for name, color in INLINE_COLORS.items()},
        "actors": {name: rgb(color) for name, color in ACTOR_COLORS.items()},
        "actor_other": rgb(ACTOR_COLOR_OTHER),
        "sizes": {name: getattr(narrative, name) for name in SIZES},
        "fonts": FONTS,
        "vessel_marker": VESSEL,
        "max_messages": MAX_MSGS,
    }


class Bridge:
    """A display server for the simulation; the web page reads it through snapshot() and answer()."""

    def __init__(self, max_messages: int = MAX_MSGS):
        self.max_messages = max_messages
        self._cond = threading.Condition()
        self._messages = []          # [{"seq", "type", "text"}], oldest first
        self._seq = 0
        self._version = 0            # moves on with every change the page may want to see
        self._epoch = 0              # moves on when the stream starts over (a new run)
        self._map_state = {}
        self._vessel_name = ""
        self._pending = None         # (request_id, connection, prompt) while the simulation waits
        self._request_ids = 0
        self._sock = None
        self._thread = None
        self.port = 0
        self._append(MessageType.SEPARATOR.value, "")  # the window starts with one separator too

    # -- the socket side ----------------------------------------------------------------

    def start(self) -> int:
        """Listen on 127.0.0.1 only, on a port the OS chooses. Returns the port."""
        if self._sock is not None:
            return self.port
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(16)
        self._sock = server
        self.port = server.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, name="web-story-bridge", daemon=True)
        self._thread.start()
        return self.port

    def close(self) -> None:
        server, self._sock = self._sock, None
        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        with self._cond:
            self._drop_pending()
            self._changed()

    def _accept_loop(self) -> None:
        # One connection at a time, in the order they arrive: the display client sends
        # every message on its own connection, so this keeps the simulation's order.
        server = self._sock
        while self._sock is server and server is not None:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            try:
                self._serve(conn)
            except Exception:
                try:
                    conn.close()
                except OSError:
                    pass

    def _serve(self, conn: socket.socket) -> None:
        conn.settimeout(READ_TIMEOUT)
        buffer = b""
        keep_open = False
        try:
            while True:
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    try:
                        message = json.loads(line.decode("utf-8"))
                    except ValueError:
                        continue
                    if isinstance(message, dict) and self.handle(message, conn):
                        keep_open = True
                        return
                if len(buffer) > MAX_LINE:
                    return
                try:
                    chunk = conn.recv(65536)
                except (socket.timeout, OSError):
                    return
                if not chunk:
                    return
                buffer += chunk
        finally:
            if not keep_open:
                try:
                    conn.close()
                except OSError:
                    pass

    # -- what the window does with each message ------------------------------------------

    def handle(self, message: dict, conn=None) -> bool:
        """Apply one protocol message. True when ``conn`` now waits for the typed answer."""
        kind = message.get("type", "narrator")
        with self._cond:
            if kind == "vessel_name":
                self._vessel_name = str(message.get("name", "") or "")
            elif kind == "map_state":
                state = message.get("state", {})
                self._map_state = state if isinstance(state, dict) else {}
            elif kind == "input_request":
                if conn is None:
                    return False
                self._drop_pending()
                self._request_ids += 1
                self._pending = (self._request_ids, conn, str(message.get("prompt", "") or ""))
                self._changed()
                return True
            elif kind == "separator":
                self._append(MessageType.SEPARATOR.value, "")
            elif kind == "stop":
                self._drop_pending()
            else:
                kind = kind if kind in MESSAGE_TYPES else MessageType.NARRATOR.value
                text = message.get("text", "")
                if not isinstance(text, str):
                    text = str(text)
                if not text:
                    return False
                self._append(kind, text)
            self._changed()
        return False

    def answer(self, request_id, text: str) -> bool:
        """Hand typed text to the waiting input request, exactly once.

        False when nothing waits or ``request_id`` is not the request that waits.
        """
        with self._cond:
            if self._pending is None or self._pending[0] != request_id:
                return False
            _, conn, _ = self._pending
            self._pending = None
            text = str(text).strip()      # the window strips what was typed, too
            if text:
                self._append(MessageType.USER_INPUT.value, text)
            self._changed()
        try:
            conn.sendall((json.dumps({"type": "input", "text": text}) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
        return True

    def reset(self) -> None:
        """Start an empty stream for a new run."""
        with self._cond:
            self._drop_pending()
            self._messages = []
            self._map_state = {}
            self._vessel_name = ""
            self._epoch += 1
            self._append(MessageType.SEPARATOR.value, "")
            self._changed()

    def touch(self) -> None:
        """Wake the page: something outside the stream changed (the run started or ended)."""
        with self._cond:
            self._changed()

    # -- what the page reads -------------------------------------------------------------

    @property
    def version(self) -> int:
        with self._cond:
            return self._version

    def wait(self, version: int, timeout: float) -> int:
        """Block until something changed after ``version`` or ``timeout`` seconds passed."""
        with self._cond:
            if timeout > 0:
                self._cond.wait_for(lambda: self._version != version, timeout=timeout)
            return self._version

    def snapshot(self, after: int = 0, epoch: Optional[int] = None) -> dict:
        with self._cond:
            if epoch != self._epoch:
                after = 0
            waiting = self._pending is not None
            return {
                "epoch": self._epoch,
                "version": self._version,
                "messages": [dict(m) for m in self._messages if m["seq"] > after],
                "last_seq": self._seq,
                "map_state": self._map_state,
                "vessel_name": self._vessel_name,
                "waiting": waiting,
                "request_id": self._pending[0] if waiting else None,
            }

    @property
    def waiting(self) -> bool:
        with self._cond:
            return self._pending is not None

    # -- helpers (call with the lock held) ---------------------------------------------

    def _append(self, kind: str, text: str) -> None:
        self._seq += 1
        self._messages.append({"seq": self._seq, "type": kind, "text": text})
        if len(self._messages) > self.max_messages:
            self._messages = self._messages[-self.max_messages:]

    def _changed(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _drop_pending(self) -> None:
        if self._pending is not None:
            _, conn, _ = self._pending
            self._pending = None
            try:
                conn.close()
            except OSError:
                pass

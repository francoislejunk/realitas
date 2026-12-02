"""Guard network access during a run.

REPLAY: every connection or name lookup stops the run at once and names the
calling line, so "replay made zero network calls" is enforced, not hoped for.

RECORD: the network is allowed only inside the model-call door's real API call
(``allowed()`` is true there). Any other connection rejects the recording,
because a replay could not reproduce it.

LIVE: as RECORD; any other connection stops the run, because its time and cost
would not be measured.
"""
from __future__ import annotations

import socket
from typing import Callable, Optional

from . import EXIT_NETWORK
from .calls import CallerFinder, format_caller

SOCKET_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
MODULE_FUNCTIONS = ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex")


def install(fatal: Callable[[int, str], None], callers: CallerFinder, *, mode: str,
            allowed: Optional[Callable[[], bool]] = None) -> None:
    def guard(what: str, real):
        def guarded(*args, **kwargs):
            if allowed is not None and allowed():
                return real(*args, **kwargs)
            caller = format_caller(callers.find())
            if mode == "replay":
                fatal(EXIT_NETWORK, (
                    f"REPLAY STOPPED: the code tried to use the network ({what}) from {caller}. "
                    "Replay must answer everything from the recording."
                ))
            elif mode == "live":
                fatal(EXIT_NETWORK, (
                    f"LIVE RUN STOPPED: the code used the network outside a model call ({what}) from {caller}. "
                    "Its time and cost would not be measured."
                ))
            else:
                fatal(EXIT_NETWORK, (
                    f"RECORD REJECTED: the code used the network outside a model call ({what}) from {caller}. "
                    "A replay could not reproduce that."
                ))
            raise OSError("network blocked by the replay tool")

        guarded.__name__ = getattr(real, "__name__", what)
        return guarded

    for name in SOCKET_METHODS:
        real = getattr(socket.socket, name, None)
        if real is not None:
            setattr(socket.socket, name, guard(f"socket.{name}", real))
    for name in MODULE_FUNCTIONS:
        real = getattr(socket, name, None)
        if real is not None:
            setattr(socket, name, guard(f"socket.{name}", real))

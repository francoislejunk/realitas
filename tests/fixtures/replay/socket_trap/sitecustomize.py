"""Independent socket trap for the replay tests.

Put this folder on the child's import path (REPLAY_CHILD_PYTHONPATH) and Python
loads it at start-up, before the replay tool. Every attempt to open a network
connection is written to SOCKET_ATTEMPTS.log in the working directory and
refused, so a test can check that a replay reached the socket layer zero times.
"""
import os
import socket


def _trap(what):
    def refuse(*args, **kwargs):
        with open(os.path.join(os.getcwd(), "SOCKET_ATTEMPTS.log"), "a", encoding="utf-8") as log:
            log.write(f"{what} {args[1:2] if what.startswith('socket.socket') else args[:1]}\n")
        raise OSError(f"blocked by the test socket trap ({what})")

    return refuse


socket.socket.connect = _trap("socket.socket.connect")
socket.socket.connect_ex = _trap("socket.socket.connect_ex")
socket.create_connection = _trap("socket.create_connection")
socket.getaddrinfo = _trap("socket.getaddrinfo")

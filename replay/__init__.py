"""Record a Realitas run once, then replay it offline with identical results.

RECORD runs the simulation for real and saves every model call (request and
full answer) together with the pinned seed, clock and ids. REPLAY runs the same
scripted inputs with no network: every model call is answered from the
recording, so two replays of one recording produce byte-identical output. If
the code asks a model call that differs from the recording, replay stops at
once and names the call number, the calling file:line and the first differing
field.

LIVE plays a walk against the real model and times every turn without saving
a recording (replay/live.py).

Usage is described in docs/replay.md and docs/live-timing.md. Entry point: ``python3 -m replay``.
"""

EXIT_OK = 0
EXIT_SETUP = 2
EXIT_MISMATCH = 3
EXIT_EXTRA_CALL = 4
EXIT_MISSING_CALL = 5
EXIT_NETWORK = 6
EXIT_INPUTS = 7
EXIT_REJECTED = 8
EXIT_SECRET = 9
EXIT_OUTCOME = 10
EXIT_TIMEOUT = 11
EXIT_INTERRUPTED = 130  # the shell's usual code for Ctrl-C

EXIT_MEANING = {
    EXIT_OK: "ok",
    EXIT_SETUP: "setup problem (see message above)",
    EXIT_MISMATCH: "a model request differs from the recording",
    EXIT_EXTRA_CALL: "the code made more model calls than the recording holds",
    EXIT_MISSING_CALL: "the code made fewer model calls than the recording holds",
    EXIT_NETWORK: "the code tried to use the network during replay",
    EXIT_INPUTS: "the scripted inputs did not line up with the run",
    EXIT_REJECTED: "the recording is rejected (a model call failed or the files are invalid)",
    EXIT_SECRET: "refused to save a secret-looking string",
    EXIT_OUTCOME: "the run ended differently from the recorded run",
    EXIT_TIMEOUT: "the live run was stopped by --max-seconds",
    EXIT_INTERRUPTED: "the live run was interrupted (Ctrl-C)",
}

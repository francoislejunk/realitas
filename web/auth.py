"""Sign-in for the web page, the same design as Frank's Canon Pass Board.

- One user for now (Master Frank), created with ``python3 -m web.admin``; no sign-up.
- Password: argon2 (argon2-cffi PasswordHasher, argon2id). The raw password is never stored.
- Session: a random token in the cookie; only its sha256 is stored, in the
  sessions table with revoked_at. Logout revokes it.
- Cookie realitas_session: HttpOnly, Secure, SameSite=Strict, Path=/; Max-Age
  315360000 (about 10 years) with "stay signed in", otherwise a browser-session
  cookie whose session ends on the server after 12 hours.
- CSRF: one random csrf_token per session, stored with it, returned by login and
  /api/me, and required in X-CSRF-Token on every request that is not a GET.
- Throttling: after 5 wrong passwords within 15 minutes for an email or a client
  address, sign-in is refused for 15 minutes.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

COOKIE_NAME = "realitas_session"
STAY_SIGNED_IN_SECONDS = 315360000
SESSION_SECONDS = 12 * 3600
THROTTLE_FAILURES = 5
THROTTLE_WINDOW = 15 * 60
THROTTLE_LOCK = 15 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    token_sha256 TEXT NOT NULL UNIQUE,
    csrf_token TEXT NOT NULL,
    stay_signed_in INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS login_locks (
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    locked_until REAL NOT NULL,
    PRIMARY KEY (kind, value)
);
"""


def token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normal_email(email: str) -> str:
    return str(email or "").strip().lower()


def csrf_ok(sent: Optional[str], expected: str) -> bool:
    return hmac.compare_digest(str(sent or "").encode("utf-8"), str(expected).encode("utf-8"))


class Throttled(Exception):
    """Too many wrong passwords: sign-in is refused for a while."""


class Store:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time, hasher: Optional[PasswordHasher] = None):
        self.path = Path(path)
        self.clock = clock
        self.hasher = hasher or PasswordHasher()
        self._dummy_hash = None
        self._lock = threading.Lock()
        self._create_private()
        with closing(self._connect()) as db, db:
            db.executescript(SCHEMA)

    def _create_private(self) -> None:
        """Create the folder (0700) and the database file (0600) when they do not exist yet."""
        folder = self.path.parent
        if not folder.exists():
            folder.mkdir(parents=True, mode=0o700)
            os.chmod(folder, 0o700)
        if not self.path.exists():
            os.close(os.open(str(self.path), os.O_CREAT | os.O_WRONLY, 0o600))
            os.chmod(self.path, 0o600)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # -- users ------------------------------------------------------------------------

    def set_password(self, email: str, password: str) -> bool:
        """Create the user or change the password. True when the user was created."""
        email = normal_email(email)
        if not email or "@" not in email:
            raise ValueError("an email address is needed")
        if not password:
            raise ValueError("an empty password is refused")
        hashed = self.hasher.hash(password)
        now = self.clock()
        with closing(self._connect()) as db, db:
            row = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                db.execute("INSERT INTO users (email, password_hash, created_at, updated_at) VALUES (?, ?, ?, ?)",
                           (email, hashed, now, now))
                return True
            db.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (hashed, now, row["id"]))
            return False

    def _verify(self, stored_hash: Optional[str], password: str) -> bool:
        if stored_hash is None:
            # Unknown email: verify against a throwaway hash so it takes as long as a real check.
            if self._dummy_hash is None:
                self._dummy_hash = self.hasher.hash(secrets.token_urlsafe(16))
            stored_hash = self._dummy_hash
            try:
                self.hasher.verify(stored_hash, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                pass
            return False
        try:
            return self.hasher.verify(stored_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    # -- sign-in ----------------------------------------------------------------------

    def login(self, email: str, password: str, *, stay_signed_in: bool, client_ip: str) -> Optional[dict]:
        """A new session for a right password, None for a wrong one. Raises Throttled.

        The returned dict holds the raw token for the cookie; only its sha256 is stored."""
        email = normal_email(email)
        keys = [("email", email), ("ip", str(client_ip or "unknown"))]
        with self._lock:
            now = self.clock()
            if self._locked(keys, now):
                raise Throttled("too many wrong passwords; try again later")
            with closing(self._connect()) as db:
                row = db.execute("SELECT id, email, password_hash FROM users WHERE email = ?", (email,)).fetchone()
            if not self._verify(row["password_hash"] if row else None, str(password or "")):
                self._fail(keys, now)
                return None
            with closing(self._connect()) as db, db:
                for kind, value in keys:
                    db.execute("DELETE FROM login_failures WHERE kind = ? AND value = ?", (kind, value))
            return self._new_session(row["id"], row["email"], stay_signed_in, now)

    def _locked(self, keys, now: float) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM login_locks WHERE locked_until <= ?", (now,))   # expired locks
            for kind, value in keys:
                row = db.execute("SELECT locked_until FROM login_locks WHERE kind = ? AND value = ?",
                                 (kind, value)).fetchone()
                if row is not None and row["locked_until"] > now:
                    return True
        return False

    def _fail(self, keys, now: float) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM login_failures WHERE at < ?", (now - THROTTLE_WINDOW,))
            for kind, value in keys:
                db.execute("INSERT INTO login_failures (kind, value, at) VALUES (?, ?, ?)", (kind, value, now))
                (count,) = db.execute("SELECT COUNT(*) FROM login_failures WHERE kind = ? AND value = ? AND at >= ?",
                                      (kind, value, now - THROTTLE_WINDOW)).fetchone()
                if count >= THROTTLE_FAILURES:
                    db.execute("INSERT OR REPLACE INTO login_locks (kind, value, locked_until) VALUES (?, ?, ?)",
                               (kind, value, now + THROTTLE_LOCK))
                    db.execute("DELETE FROM login_failures WHERE kind = ? AND value = ?", (kind, value))

    def _new_session(self, user_id: int, email: str, stay_signed_in: bool, now: float) -> dict:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        lifetime = STAY_SIGNED_IN_SECONDS if stay_signed_in else SESSION_SECONDS
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO sessions (user_id, token_sha256, csrf_token, stay_signed_in, created_at, expires_at,"
                " last_seen_at, revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (user_id, token_sha256(token), csrf, 1 if stay_signed_in else 0, now, now + lifetime, now))
        return {"token": token, "csrf_token": csrf, "email": email, "stay_signed_in": bool(stay_signed_in)}

    # -- sessions -------------------------------------------------------------------------

    def session(self, token: Optional[str]) -> Optional[dict]:
        """The live session for a cookie token, or None (unknown, revoked or expired)."""
        if not token:
            return None
        now = self.clock()
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT s.id, s.csrf_token, s.expires_at, s.revoked_at, s.stay_signed_in, u.email"
                " FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_sha256 = ?",
                (token_sha256(token),)).fetchone()
            if row is None or row["revoked_at"] is not None or row["expires_at"] <= now:
                return None
            db.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
        return {"id": row["id"], "email": row["email"], "csrf_token": row["csrf_token"],
                "stay_signed_in": bool(row["stay_signed_in"])}

    def revoke(self, session_id: int) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                       (self.clock(), session_id))

    def revoke_all(self) -> int:
        with closing(self._connect()) as db, db:
            return db.execute("UPDATE sessions SET revoked_at = ? WHERE revoked_at IS NULL",
                              (self.clock(),)).rowcount

"""Set Frank's web sign-in, or sign every device out. Run on the server by Carmack.

    printf '%s' "$PASSWORD" | python3 -m web.admin set-password --email E --password-stdin
    python3 -m web.admin revoke-all

The password is read from standard input only (piped, e.g. from Bitwarden), and
is never echoed, printed or logged. set-password creates the user or changes
its password. The database is $REALITAS_WEB_DB, else web_data/realitas_web.sqlite3.
There is no sign-up page and no other way to add a user.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

MIN_PASSWORD = 12


def _db(args) -> Path:
    if args.db:
        return Path(args.db)
    configured = os.environ.get("REALITAS_WEB_DB", "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / "web_data" / "realitas_web.sqlite3"  # web/app.py DEFAULT_DB


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m web.admin")
    parser.add_argument("--db", help="sign-in database (default $REALITAS_WEB_DB or web_data/realitas_web.sqlite3)")
    commands = parser.add_subparsers(dest="command", required=True)
    setter = commands.add_parser("set-password", help="create the user or change its password")
    setter.add_argument("--email", required=True)
    setter.add_argument("--password-stdin", action="store_true", required=True,
                        help="read the password from standard input (the only way to give it)")
    commands.add_parser("revoke-all", help="sign every device out")
    return parser


def main(argv=None, stdin=None, stdout=None) -> int:
    args = build_parser().parse_args(argv)
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    from .auth import Store

    store = Store(_db(args))
    if args.command == "revoke-all":
        count = store.revoke_all()
        stdout.write(f"signed out {count} session(s)\n")
        return 0
    password = stdin.read()
    if password.endswith("\n"):
        password = password[:-1]
    if password.endswith("\r"):
        password = password[:-1]
    if len(password) < MIN_PASSWORD:
        stdout.write(f"refused: the password must have at least {MIN_PASSWORD} characters\n")
        return 2
    created = store.set_password(args.email, password)
    stdout.write(("created" if created else "updated") + " the sign-in for the given email\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

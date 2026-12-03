"""The web page and its API (FastAPI).

Public: GET / (the page; it shows the sign-in form until a session exists),
GET /static/..., GET /health and POST /api/login. Every other route needs a
valid session cookie, and every request that is not a GET also needs the
session's CSRF token in X-CSRF-Token (see web/auth.py).

Money safety: no GET changes anything. A simulation starts only from
POST /api/start with the typed word "start", one at a time; a turn moves on
only from POST /api/input answering the request the simulation is waiting on,
once.
"""
from __future__ import annotations

import ipaddress
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth
from .bridge import Bridge, theme
from .runner import KeyMissing, Runner, RunnerBusy
from .thinking import ThinkingBox

WEB_DIR = Path(__file__).resolve().parent
REPO_ROOT = WEB_DIR.parent
STATIC_DIR = WEB_DIR / "static"
DEFAULT_DB = REPO_ROOT / "web_data" / "realitas_web.sqlite3"
DEFAULT_LOG_DIR = REPO_ROOT / "logs" / "ai_thinking"
START_WORD = "start"
MAX_TEXT = 4000
MAX_WAIT = 25.0
PUBLIC_PATHS = ("/", "/health", "/api/login")

SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class LoginBody(BaseModel):
    email: str = ""
    password: str = ""
    stay_signed_in: bool = False


class StartBody(BaseModel):
    text: str = ""


class InputBody(BaseModel):
    request_id: int
    text: str = ""


def client_ip(request: Request) -> str:
    """The address nginx passes on in X-Forwarded-For.

    nginx (proxy_add_x_forwarded_for) and the Cloudflare tunnel each add the address
    they saw; anything to the left may come from the browser. So the rightmost entry
    that is not a loopback address of this server's own proxies is used."""
    forwarded = request.headers.get("x-forwarded-for", "")
    for part in reversed([p.strip() for p in forwarded.split(",") if p.strip()]):
        try:
            if ipaddress.ip_address(part).is_loopback:
                continue
        except ValueError:
            continue
        return part
    return request.client.host if request.client else "unknown"


def _set_session_cookie(response, token: str, stay_signed_in: bool) -> None:
    response.set_cookie(auth.COOKIE_NAME, token, max_age=auth.STAY_SIGNED_IN_SECONDS if stay_signed_in else None,
                        path="/", secure=True, httponly=True, samesite="strict")


def create_app(*, db_path: Path = DEFAULT_DB, log_dir: Path = DEFAULT_LOG_DIR, bridge: Optional[Bridge] = None,
               runner: Optional[Runner] = None, store: Optional[auth.Store] = None,
               thinking: Optional[ThinkingBox] = None, app_version: Optional[str] = None,
               clock=time.time) -> FastAPI:
    bridge = bridge or Bridge()
    bridge.start()
    runner = runner or Runner(bridge)
    store = store or auth.Store(db_path)
    thinking = thinking or ThinkingBox(log_dir, scanner=runner.scanner)
    app_version = app_version or os.environ.get("REALITAS_VERSION", "dev")

    @asynccontextmanager
    async def lifespan(app):
        yield
        try:
            runner.stop()
        finally:
            bridge.close()

    app = FastAPI(title="Realitas", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.bridge, app.state.runner, app.state.store, app.state.thinking = bridge, runner, store, thinking
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def session(request: Request) -> dict:
        found = store.session(request.cookies.get(auth.COOKIE_NAME))
        if found is None:
            raise HTTPException(status_code=401, detail="not signed in")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if not auth.csrf_ok(request.headers.get("x-csrf-token"), found["csrf_token"]):
                raise HTTPException(status_code=403, detail="missing or wrong CSRF token")
        return found

    # -- public -----------------------------------------------------------------------------

    @app.get("/")
    def page():
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health():
        return JSONResponse({"ok": True, "service": "realitas", "version": app_version},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/login")
    def login(body: LoginBody, request: Request):
        try:
            made = store.login(body.email, body.password, stay_signed_in=body.stay_signed_in,
                               client_ip=client_ip(request))
        except auth.Throttled:
            raise HTTPException(status_code=429, detail="too many wrong passwords; try again in 15 minutes")
        if made is None:
            raise HTTPException(status_code=401, detail="wrong email or password")
        response = JSONResponse({"email": made["email"], "csrf_token": made["csrf_token"]})
        _set_session_cookie(response, made["token"], made["stay_signed_in"])
        return response

    # -- signed in --------------------------------------------------------------------------

    @app.get("/api/me")
    def me(current: dict = Depends(session)):
        return {"email": current["email"], "csrf_token": current["csrf_token"]}

    @app.post("/api/logout")
    def logout(current: dict = Depends(session)):
        store.revoke(current["id"])
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(auth.COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
        return response

    @app.get("/api/theme")
    def get_theme(current: dict = Depends(session)):
        return theme()

    @app.get("/api/story")
    def story(after: int = 0, epoch: Optional[int] = None, version: Optional[int] = None, wait: float = 0.0,
              current: dict = Depends(session)):
        if version is not None and wait > 0:
            bridge.wait(version, min(max(wait, 0.0), MAX_WAIT))
        snapshot = bridge.snapshot(after=after, epoch=epoch)
        snapshot["run"] = runner.status()
        return snapshot

    @app.post("/api/start")
    def start(body: StartBody, current: dict = Depends(session)):
        if body.text.strip().lower() != START_WORD:
            raise HTTPException(status_code=400, detail=f"type {START_WORD} to begin a run")
        try:
            return {"run": runner.start()}
        except RunnerBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except KeyMissing:
            raise HTTPException(status_code=503, detail="the AI key is not set on the server")

    @app.post("/api/input")
    def give_input(body: InputBody, current: dict = Depends(session)):
        if len(body.text) > MAX_TEXT:
            raise HTTPException(status_code=400, detail="too long")
        if not bridge.answer(body.request_id, body.text):
            raise HTTPException(status_code=409, detail="the simulation is not waiting for this input")
        runner.note_input()
        return {"accepted": True}

    @app.post("/api/stop")
    def stop(current: dict = Depends(session)):
        return {"stopped": runner.stop(), "run": runner.status()}

    @app.get("/api/thinking")
    def private_calls(after: int = 0, current: dict = Depends(session)):
        run = runner.run_window()
        return thinking.calls(pid=run["pid"], started_at=run["started_at"], ended_at=run["ended_at"], now=clock(),
                              inputs=run["inputs"], after=after)

    @app.get("/api/terminal")
    def terminal(after: int = 0, current: dict = Depends(session)):
        return runner.tail(after)

    return app


def create_app_from_env() -> FastAPI:
    db = os.environ.get("REALITAS_WEB_DB", "").strip()
    return create_app(db_path=Path(db) if db else DEFAULT_DB)

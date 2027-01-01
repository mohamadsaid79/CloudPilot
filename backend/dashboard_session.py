"""Local single-worker dashboard. Store only an opaque session ID in the browser."""
from collections import deque
from pathlib import Path
from time import monotonic
import secrets

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, FileResponse
from starlette.datastructures import MutableHeaders

HOST = "127.0.0.1:8080"
ORIGIN = "http://" + HOST
COOKIE = "cp_dashboard_session"
TTL = 8 * 3600
ROOT = Path(__file__).resolve().parents[1]
router = APIRouter(include_in_schema=False)
_sessions = {}
_failures = deque()


def config():
    return dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)


def valid(request):
    sid = request.cookies.get(COOKIE)
    return _sessions.get(sid, 0) > monotonic()


def verify_admin(request: Request):
    if not valid(request):
        raise HTTPException(401, "Sign in again")


class DashboardGate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        path = scope["path"]
        async def secure(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["cache-control"] = "no-store"
                headers["x-frame-options"] = "DENY"
                headers["referrer-policy"] = "no-referrer"
                headers["x-content-type-options"] = "nosniff"
                headers["content-security-policy"] = "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            await send(message)

        if not req.client or req.client.host != "127.0.0.1" or req.headers.get("host") != HOST:
            response = JSONResponse({"detail": "Use " + ORIGIN}, 403)
        elif req.method not in ("GET", "HEAD") and (
            req.headers.get("origin") != ORIGIN or req.headers.get("x-cloudpilot") != "dashboard"
        ):
            response = JSONResponse({"detail": "Invalid request origin"}, 403)
        elif path in ("/", "/index.html"):
            response = RedirectResponse("/api/dashboard", 303)
        elif path in ("/login.html", "/login.js", "/style.css", "/status.js", "/traffic.js",
                      "/diagnostics.js", "/healing.js",
                      "/vm-controls.js", "/instances.js", "/pools.js", "/settings.js", "/api/session/login") or valid(req):
            return await self.app(scope, receive, secure)
        elif path == "/api/dashboard":
            response = RedirectResponse("/login.html", 303)
        else:
            response = JSONResponse({"detail": "Sign in required"}, 401)
        await response(scope, receive, secure)


@router.get("/api/dashboard")
async def dashboard():
    return FileResponse(ROOT / "frontend" / "index.html")


@router.post("/api/session/login")
async def login(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "JSON required")
    try:
        data = await request.json()
    except ValueError:
        data = {}
    supplied = data.get("token") if isinstance(data, dict) else None
    expected = config().get("CLOUDPILOT_ADMIN_TOKEN")
    if not expected or len(expected) < 32:
        raise HTTPException(503, "Configure CLOUDPILOT_ADMIN_TOKEN first")
    now = monotonic()
    while _failures and _failures[0] <= now - 60:
        _failures.popleft()
    if len(_failures) >= 5:
        raise HTTPException(429, "Wait a minute before trying again")
    if not isinstance(supplied, str) or not secrets.compare_digest(
        supplied.encode("utf-8", "replace"), expected.encode("utf-8")
    ):
        _failures.append(now)
        raise HTTPException(401, "Invalid admin token")
    _failures.clear()
    for old, expiry in list(_sessions.items()):
        if expiry <= now or old == request.cookies.get(COOKIE):
            _sessions.pop(old, None)
    sid = secrets.token_urlsafe(32)
    _sessions[sid] = now + TTL
    response = JSONResponse({"signed_in": True})
    # Local HTTP only. Avoid sending the cookie to the lab's /health and / pages.
    response.set_cookie(COOKIE, sid, path="/api", httponly=True, samesite="strict")
    return response


@router.get("/api/session")
async def session():
    return {"live": config().get("CLOUDPILOT_CONTROL_MODE") == "live"}


@router.post("/api/session/logout")
async def logout(request: Request):
    _sessions.pop(request.cookies.get(COOKIE), None)
    response = JSONResponse({"signed_in": False})
    response.delete_cookie(COOKIE, path="/api")
    return response

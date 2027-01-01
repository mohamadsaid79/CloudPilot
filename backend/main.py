"""Observe Nova inventory and optional local HAProxy statistics."""

import asyncio
import json
import os
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend import nova, telegram_alerts, ssh_trust
from backend import dashboard_session
from backend import instances, healing_dashboard
from backend import pools, onboarding, console_password
from backend import console
from backend.guarded_controls import router as guarded_router
from backend.traffic import Listeners
from backend.history import Store

INTERVAL = 5
TIMEOUT = 8
MAX_AGE = INTERVAL + TIMEOUT + 2


def snapshot(state, servers=None, duration=None):
    return {
        "source": "openstack",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "state": state,
        "servers": servers,
        "latency_ms": duration,
        "demo_url": os.getenv("DEMO_URL") or None,
    }


async def monitor(state):
    # Never queue additional SDK requests while a previous call is still blocked.
    pending = None
    try:
        while True:
            started = monotonic()
            # Discard late results. Only a fresh request may clear an outage.
            if pending is not None and pending.done():
                await asyncio.gather(pending, return_exceptions=True)
                pending = None
            row = snapshot("disconnected")
            try:
                if pending is None:
                    pending = asyncio.create_task(asyncio.to_thread(nova.servers))
                    # wait() leaves the worker alive on timeout without creating
                    # a shielded future whose late exception could go unobserved.
                    done, _ = await asyncio.wait({pending}, timeout=TIMEOUT)
                    if done:
                        finished, pending = pending, None
                        result = finished.result()
                        elapsed = round((monotonic() - started) * 1000)
                        row = snapshot("connected", result["servers"], elapsed)
            except HTTPException as exc:
                if exc.status_code == 502:
                    row = snapshot("unauthorized")
                elif exc.detail == "OpenStack credentials not configured":
                    row = snapshot("unconfigured")
                else:
                    row = snapshot("disconnected")
            except asyncio.TimeoutError:
                row = snapshot("disconnected")
            async with state.changed:
                state.history.append(row)
                state.updated = monotonic()
                state.version += 1
                state.frame = "retry: 1500\ndata: " + json.dumps(list(state.history)) + "\n\n"
                state.changed.notify_all()
            await asyncio.to_thread(state.store.save, "nova", list(state.history))
            await asyncio.sleep(max(0.5, INTERVAL - (monotonic() - started)))
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@asynccontextmanager
async def lifespan(app):
    state = app.state
    state.store = Store()
    state.history = deque(state.store.load("nova", []), maxlen=60)
    onboarding.restore(state.store)
    state.version = 0
    state.updated = 0
    state.changed = asyncio.Condition()
    state.traffic = Listeners(state.store)
    state.alerts = telegram_alerts.Alerts(state.store)
    tasks = [asyncio.create_task(monitor(state)), asyncio.create_task(state.alerts.worker(state))]
    tasks.append(asyncio.create_task(ssh_trust.monitor(state)))
    from backend import self_healing
    tasks.append(asyncio.create_task(self_healing.worker(state)))
    primary = state.traffic.monitors["original"]
    if primary.enabled or pools.enabled() or pools.KEY.is_file():
        primary.enabled = True
        tasks.extend([asyncio.create_task(primary.poll(state.store)), asyncio.create_task(state.traffic.poll())])
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="CloudPilot", lifespan=lifespan, docs_url="/api/docs",
              openapi_url="/api/openapi.json", redoc_url=None, swagger_ui_oauth2_redirect_url=None)
app.add_middleware(dashboard_session.DashboardGate)
app.include_router(dashboard_session.router)
app.include_router(telegram_alerts.router)
app.include_router(nova.router)
# Only the guarded router is exposed.
app.include_router(console.router)
app.include_router(ssh_trust.router)
app.include_router(guarded_router)
app.include_router(healing_dashboard.router)
app.include_router(instances.router)
app.include_router(pools.router)
app.include_router(onboarding.router)
app.include_router(console_password.router)


@app.get("/api/status")
async def status(request: Request):
    state = request.app.state
    if not state.history:
        row = snapshot("connecting")
    elif monotonic() - state.updated > MAX_AGE:
        row = snapshot("disconnected")
    else:
        row = state.history[-1]
    return JSONResponse(
        row, status_code=200 if row["state"] == "connected" else 503, headers={"Cache-Control": "no-store"}
    )


@app.get("/api/live", response_class=StreamingResponse)
async def live(request: Request):
    async def frames():
        state = request.app.state
        seen = 0
        while dashboard_session.valid(request):
            async with state.changed:
                await state.changed.wait_for(lambda: state.version != seen)
                seen, frame = state.version, state.frame
            if dashboard_session.valid(request):
                yield frame

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get("/api/traffic")
async def traffic(request: Request, group: str = "original"):
    state = request.app.state
    inventory = next((r["servers"] for r in reversed(state.history) if r["servers"] is not None), [])
    return JSONResponse(state.traffic.report(group, inventory), headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend", html=True))

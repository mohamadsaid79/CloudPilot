"""Project-scoped control with fresh checks for every HAProxy listener."""
import threading
from typing import Literal
from time import monotonic
from uuid import UUID

import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from backend import controls, traffic
from backend.dashboard_session import verify_admin

router = APIRouter(prefix="/api/openstack/servers", tags=["VM Management"])
LOCAL = "127.0.0.1:8080"
_lock = threading.Lock()
# Reserve the affected member until Nova or HAProxy confirms a transition.
_pending = None
_deleting = {}


def mark_deleting(key):
    _deleting[key] = monotonic() + 30


def settings():
    env = dotenv_values(controls.ENV_FILE, encoding="utf-8-sig", interpolate=False)
    return {}, env.get("CLOUDPILOT_CONTROL_MODE") == "live"


def membership(vm, key):
    from backend import pools
    data = pools.remote({"op": "read"})
    if not isinstance(data.get("groups"), list) or not data.get("original", {}).get("members"):
        raise HTTPException(503, "Cannot verify load balancer inventory.")
    addresses = pools.floating(vm)
    for group in [data["original"], *data["groups"]]:
        if not group.get("members"):
            raise HTTPException(503, "Incomplete listener configuration.")
        targets = {m["id"] for m in group["members"]
                   if m.get("uuid", m["id"]) == key or m["ip"] in addresses}
        if targets:
            yield group, targets


def health():
    try:
        result = httpx.get(traffic.FEED, timeout=2, trust_env=False, follow_redirects=False)
        result.raise_for_status()
        return traffic.parse(result.text)[1]
    except Exception:
        raise HTTPException(503, "Cannot verify HAProxy. Check the SSH tunnel.") from None


def project_id(conn):
    project = conn.session.get_project_id()
    if not project:
        raise HTTPException(403, "A project-scoped controller is required.")
    return project


def server(conn, key):
    """Resolve one UUID against Nova on every mutation, including preview."""
    project = project_id(conn)
    vm = conn.compute.get_server(key)
    if vm.id != key or getattr(vm, "project_id", None) != project:
        raise HTTPException(403, "Server outside the controller project.")
    if _deleting.get(key, 0) > monotonic():
        raise HTTPException(409, "Deletion already requested.")
    _deleting.pop(key, None)
    if getattr(vm, "task_state", None) or getattr(vm, "locked", False) or getattr(vm, "is_locked", False):
        raise HTTPException(409, "Server locked or Nova operation in progress.")
    return vm


def validate(conn, key, action):
    global _pending
    vm = server(conn, key)
    if action == "start":
        if vm.status != "SHUTOFF":
            raise HTTPException(409, "Start requires SHUTOFF")
        return None
    if vm.status != "ACTIVE":
        raise HTTPException(409, "Stop and reboot require ACTIVE")
    from backend import pools
    managed = None
    reservations = {}
    for group, targets in membership(vm, key):
        gid, port = group["id"], group["port"]
        if gid == "original":
            rows = health()
        else:
            if managed is None:
                managed = pools.stats()
            rows = traffic.managed_rows(group, managed)[1]
        if not all(m["id"] in rows for m in group["members"]):
            raise HTTPException(503, f"Incomplete statistics on port {port}.")
        blocked = set(targets)
        for token, (downs, when) in list((_pending or {}).items()):
            scope, name = token
            if scope != gid:
                continue
            row = rows.get(name)
            if (not row or row["status"] != "UP" or row["downs"] > downs
                    or (gid != "original" and monotonic() - when > 90)):
                _pending.pop(token)
            else:
                blocked.add(name)
        if not any(m["id"] not in blocked and not m["drain"] and rows[m["id"]]["status"] == "UP"
                   and rows[m["id"]].get("stable", True) for m in group["members"]):
            raise HTTPException(409, f"Keep another healthy, non-draining server on port {port}.")
        for name in targets:
            if rows[name]["status"] == "UP":
                reservations[gid, name] = (rows[name]["downs"], monotonic())
    return reservations


@router.post("/{server_id}/{action}", dependencies=[Depends(verify_admin)])
def manage(request: Request, server_id: UUID, action: Literal["start", "stop", "reboot"]):
    global _pending
    if (request.headers.get("host") != LOCAL or request.headers.get("origin") != "http://" + LOCAL
            or not request.client or request.client.host != "127.0.0.1"):
        raise HTTPException(403, "Use the local dashboard")
    _, live = settings()
    key = str(server_id)
    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Another action is being checked")
    try:
        conn = controls.get_controller()
        try:
            reservation = validate(conn, key, action)
            if not live or request.headers.get("x-control-mode") != "live":
                return {"mode": "preview", "message": "Checks passed. No command sent."}
            if reservation:
                _pending = {**(_pending or {}), **reservation}
            operations = {"start": controls.start_server, "stop": controls.stop_server,
                          "reboot": controls.reboot_server}
            from backend import self_healing
            self_healing.manual(key, action)
            operations[action](conn, key)
            return JSONResponse({"mode": "live", "message": "Accepted. Monitor Nova and HAProxy."},
                                status_code=202)
        finally:
            conn.close()
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(409, "Check VM state and configuration") from None
    except Exception as exc:
        code = getattr(exc, "http_status", None) or getattr(exc, "status_code", None)
        errors = {403: "Action denied by Nova policy.", 404: "Server no longer available.",
                  409: "Nova operation in progress."}
        if code in errors:
            raise HTTPException(code, errors[code]) from None
        raise HTTPException(502, "Check Nova before retrying. Outcome unknown.") from None
    finally:
        _lock.release()

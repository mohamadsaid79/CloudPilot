"""Manage the local, explicit self-healing allowlist. No VM actions are dispatched here."""
import json
from typing import Literal
from uuid import UUID

from dotenv import set_key
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend import controls, guarded_controls as guard
from backend.dashboard_session import verify_admin

router = APIRouter(prefix="/api/self-healing", tags=["Self-Healing"],
                   dependencies=[Depends(verify_admin)])
SETTING = "CLOUDPILOT_SELF_HEAL_TARGETS"


def healing():
    # The legacy lab installer may have been uninstalled.
    try:
        from backend import self_healing
        return self_healing
    except ImportError:
        raise HTTPException(503, "Self-healing is not installed.") from None


def targets():
    try:
        return healing().configured_targets()
    except ValueError:
        raise HTTPException(409, "Invalid self-healing configuration. Correct the allowlist in .env.") from None


def save_targets(sh, updated):
    raw = json.dumps(updated, ensure_ascii=False, separators=(",", ":"))
    sh.configured_targets({SETTING: raw})
    if not controls.ENV_FILE.is_file() or controls.ENV_FILE.is_symlink():
        raise HTTPException(503, "A regular local .env file is required.")
    # python-dotenv quotes apostrophes but not backslashes. Escape the latter
    # explicitly so JSON strings round-trip through the single-quoted value.
    try:
        set_key(controls.ENV_FILE, SETTING, raw.replace("\\", "\\\\"),
                encoding="utf-8-sig")
        sh.scope_changed_at = sh.time.monotonic()
    except (OSError, ValueError):
        raise HTTPException(503, "Could not save the local self-healing configuration.") from None


@router.get("")
async def status(request: Request):
    sh = healing()
    enrolled = targets()
    state = request.app.state
    row = state.history[-1] if state.history and state.version else None
    fresh = bool(row and row["state"] == "connected" and
                 sh.time.monotonic() - state.updated <= 15)
    return {"targets": enrolled, "live": guard.settings()[1],
            "paused": sh.PAUSE.exists(), "inventory_fresh": fresh,
            "servers": row["servers"] if fresh else []}


class Enrollment(BaseModel):
    action: Literal["enroll", "remove"]
    name: str = Field(min_length=1, max_length=255)


@router.post("/{server_id}")
def change(server_id: UUID, body: Enrollment):
    sh = healing()
    key = str(server_id)
    if not guard._lock.acquire(blocking=False):
        raise HTTPException(409, "Another VM action is in progress. Try again.")
    try:
        current = targets()
        if body.action == "remove":
            if current.get(key) != body.name:
                raise HTTPException(409, "Enrollment changed. Refresh the list.")
            del current[key]
        else:
            if not guard.settings()[1]:
                raise HTTPException(409, "Live VM control is disabled.")
            if key in current:
                raise HTTPException(409, "Already enrolled. Remove the old enrollment first if the name changed.")
            if len(current) >= 64:
                raise HTTPException(409, "The self-healing limit is 64 enrolled VMs.")
            # Resolve from the controller project, not a name/IP submitted by the UI.
            conn = controls.get_controller()
            try:
                if guard.project_id(conn) != sh.PROJECT:
                    raise HTTPException(403, "Self-healing is limited to the configured Linux lab project.")
                vm = guard.server(conn, key)
                if vm.name != body.name or vm.status != "ACTIVE":
                    raise HTTPException(409, "VM identity or status changed. Only ACTIVE VMs can be enrolled.")
                current[key] = vm.name
            finally:
                conn.close()
        save_targets(sh, current)
        return {"targets": current, "message": (
            "Enrolled. Two fresh ACTIVE observations are required before automatic recovery."
            if body.action == "enroll" else "Removed from self-healing. No VM action was sent.")}
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(409, "Invalid VM identity or target configuration.") from None
    except Exception:
        raise HTTPException(503, "Check Nova and local configuration before retrying.") from None
    finally:
        guard._lock.release()

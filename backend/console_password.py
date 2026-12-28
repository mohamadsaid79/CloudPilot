"""Console credentials for Ubuntu lab guests. No password or hash in API responses."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from backend import dashboard_session as auth, guarded_controls as guard, instances, pools

router = APIRouter(prefix="/api/settings", dependencies=[Depends(auth.verify_admin)])
DIRECTORY = Path(os.getenv("LOCALAPPDATA") or Path.home()) / ".cloudpilot-console"
HASH = re.compile(r"\$6\$rounds=500000\$[A-Za-z0-9./]{16}\$[A-Za-z0-9./]{86}")


def location(conn):
    return DIRECTORY / (str(UUID(guard.project_id(conn))) + ".hash")


def stored(path):
    try:
        value = path.read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    if not HASH.fullmatch(value):
        raise HTTPException(409, "Invalid console default. Replace or disable it in Settings.")
    return value


def create_options(conn, image):
    if "ubuntu" not in image.lower() or not DIRECTORY.exists():
        return {}
    value = stored(location(conn))
    if not value:
        return {}
    cfg = {"ssh_pwauth": False, "chpasswd": {"expire": False, "users": [
        {"name": "ubuntu", "type": "hash", "password": value}]}}
    data = "#cloud-config\n" + json.dumps(cfg) + "\n"
    return {"config_drive": True, "user_data": base64.b64encode(data.encode()).decode()}


def save(path, value):
    if value is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(value.encode("ascii"))
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def live():
    return os.getenv("CLOUDPILOT_SIMULATION") != "1" and guard.settings()[1]


@router.get("/console")
def status():
    with instances.controller() as conn:
        return {"enabled": location(conn).is_file(), "live": live(), "username": "ubuntu"}


def digest(data):
    raw = data.get("password")
    if not isinstance(raw, str) or not re.fullmatch(r"[ -~]{16,128}", raw) or raw != raw.strip():
        raise HTTPException(422, "Use 16–128 printable English keyboard characters without outer spaces.")
    if raw != data.get("confirm"):
        raise HTTPException(422, "Passwords do not match.")
    if raw == auth.config().get("CLOUDPILOT_ADMIN_TOKEN"):
        raise HTTPException(422, "Choose a different password from your dashboard login.")
    result = pools.remote({"op":"console_hash", "password":raw})
    value = result.get("hash", "")
    if not HASH.fullmatch(value):
        raise HTTPException(502, "Upgrade the console helper on Ubuntu.")
    return value


async def payload(request):
    if not live() or request.headers.get("x-control-mode") != "live":
        raise HTTPException(403, "Live control required.")
    if request.headers.get("content-type","").split(";")[0] != "application/json":
        raise HTTPException(415, "JSON required.")
    # Avoid automatic validation responses containing submitted secrets.
    try:
        raw = await request.body()
        data = json.loads(raw) if len(raw) <= 2048 else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise HTTPException(400, "Invalid form.")
    return data


def update(data):
    with instances.mutation(), instances.controller() as conn:
        path = location(conn)
        if data == {"mode":"disable"}:
            save(path, None)
            return {"message":"Default disabled. Existing passwords are unchanged."}
        if data.get("mode") != "save":
            raise HTTPException(422, "Select save or disable.")
        save(path, digest(data))
        return {"message":"Default saved for new Ubuntu servers in this project."}


@router.post("/console")
async def change(request: Request):
    return await run_in_threadpool(update, await payload(request))


def reset(server_id, data):
    with instances.mutation(), instances.controller() as conn:
        vm = guard.server(conn, str(server_id))
        if vm.status != "ACTIVE" or vm.key_name != "cloudpilot-key":
            raise HTTPException(409, "Requires an ACTIVE Ubuntu VM created with cloudpilot-key.")
        ips = pools.floating(vm)
        if len(ips) != 1:
            raise HTTPException(409, "Requires one lab Floating IP. Use IP & deploy to assign one.")
        check = data == {"mode":"check"}
        if check:
            value = None
        elif data == {"mode":"default"}:
            value = stored(location(conn))
            if not value:
                raise HTTPException(409, "Set a default in Settings first.")
        elif data.get("mode") == "custom":
            value = digest(data)
        else:
            raise HTTPException(422, "Select default or custom.")
        try:
            output = conn.compute.get_server_console_output(vm.id, length=600)["output"]
            keys = re.findall(r"SHA256:([a-zA-Z0-9+/]{43})[^\r\n]*\(ED25519\)", output)
        except Exception:
            keys = []
        if check:
            result = pools.remote({"op":"console_check", "id":vm.id, "ip":ips[0],
                                   "fingerprint":keys[-1] if keys else None})
            if result.get("checked") != vm.id:
                raise HTTPException(502, "Guest check not confirmed. Verify the Ubuntu helper version.")
            return {"message":"Ready · VM identity, SSH, cloud-init and ubuntu account checked. No password changed."}
        result = pools.remote({"op":"console_reset", "id":vm.id, "ip":ips[0],
                               "hash":value, "fingerprint":keys[-1] if keys else None})
        if result.get("reset") != vm.id:
            raise HTTPException(502, "No confirmation from the VM. Check the console before retrying.")
        return {"message":"Console password changed for ubuntu on " + vm.name + "."}


@router.post("/console/{server_id}")
async def reset_one(server_id: UUID, request: Request):
    return await run_in_threadpool(reset, server_id, await payload(request))

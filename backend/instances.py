"""Create and delete Nova instances in the authenticated project."""
from contextlib import closing, contextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend import controls, guarded_controls
from backend.dashboard_session import verify_admin

router = APIRouter(prefix="/api/openstack", tags=["Instances"], dependencies=[Depends(verify_admin)])


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255)
    image: UUID
    network: UUID
    flavor: str = Field(min_length=1, max_length=128)
    key: str = Field(default="", max_length=255)


class Delete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_id: UUID


@contextmanager
def controller():
    try:
        with closing(controls.get_controller()) as conn:
            yield conn
    except HTTPException:
        raise
    except Exception as exc:
        code = getattr(exc, "http_status", None) or getattr(exc, "status_code", None)
        messages = {401: "Controller authentication failed.", 403: "Check project quota and permissions.",
                    404: "Resource no longer available.", 409: "Nova reported a resource conflict."}
        if code in (408, 429, 500, 502, 503, 504) or any(
                word in type(exc).__name__.lower() for word in ("timeout", "connection", "connectfailure")):
            raise HTTPException(503, "OpenStack temporarily unavailable. Verify the last operation.") from None
        raise HTTPException(code if code in (403, 404, 409) else 502,
                            messages.get(code, "OpenStack request failed. Verify inventory and quotas.")) from None


@contextmanager
def mutation():
    if not guarded_controls._lock.acquire(blocking=False):
        raise HTTPException(409, "Another VM change is in progress.")
    try:
        yield
    finally:
        guarded_controls._lock.release()


def catalog(conn):
    images = [{"id": str(i.id), "name": i.name, "ram": i.min_ram or 0, "disk": i.min_disk or 0}
              for i in conn.image.images(status="active") if i.status.lower() == "active"]
    flavors = [{"id": str(f.id), "name": f.name, "ram": f.ram, "disk": f.disk, "cpu": f.vcpus}
               for f in conn.compute.flavors(details=True) if not f.is_disabled]
    networks = [{"id": str(n.id), "name": n.name} for n in conn.network.networks()
                if n.is_router_external is False and n.status == "ACTIVE" and n.subnet_ids]
    keys = [k.name for k in conn.compute.keypairs()]
    return {"images": images, "flavors": sorted(flavors, key=lambda x: x["ram"]),
            "networks": networks, "keys": keys}


@router.get("/instance-options")
def options():
    with controller() as conn:
        return catalog(conn)


@router.get("/managed-instances")
def managed():
    return {"live": guarded_controls.settings()[1]}


def selected(items, key):
    for row in items:
        if row["id"] == str(key):
            return row
    raise HTTPException(422, "Invalid or unavailable option. Reopen the form.")


@router.post("/servers")
def create(body: Create, request: Request):
    _, live = guarded_controls.settings()
    return launch(body, live and request.headers.get("x-control-mode") == "live")


def launch(body, live, security=None):
    name = body.name.strip()
    if not name or not name.isprintable():
        raise HTTPException(422, "Enter a printable server name.")
    with mutation(), controller() as conn:
        guarded_controls.project_id(conn)
        if any((s.name or "").casefold() == name.casefold() for s in conn.compute.servers(details=False)):
            raise HTTPException(409, "A server with this name already exists.")
        choices = catalog(conn)
        image = selected(choices["images"], body.image)
        flavor = selected(choices["flavors"], body.flavor)
        net = selected(choices["networks"], body.network)
        if body.key and body.key not in choices["keys"]:
            raise HTTPException(422, "Unknown key pair.")
        if image["ram"] > flavor["ram"] or image["disk"] > flavor["disk"]:
            raise HTTPException(422, "Flavor below the image minimum RAM or disk.")
        if security and "ubuntu" not in image["name"].lower():
            raise HTTPException(422, "Select an Ubuntu cloud image for Auto Deploy.")
        if not live:
            return {"message": "Preview passed. No VM created."}
        from backend.console_password import create_options
        extras = create_options(conn, image["name"])
        if security:
            extras.update(security_groups=[{"name": security}], config_drive=True)
        vm = conn.compute.create_server(
            name=name, image_id=image["id"], flavor_id=flavor["id"],
            networks=[{"uuid": net["id"]}],
            **extras,
            **({"key_name": body.key} if body.key else {}))
        key = str(UUID(vm.id))
        if security:
            return key
        return JSONResponse({"id": key, "message": "Creation accepted. Watch Nova for ACTIVE or ERROR."},
                            status_code=202)


@router.delete("/servers/{server_id}")
def delete(server_id: UUID, body: Delete, request: Request):
    _, live = guarded_controls.settings()
    if server_id != body.confirm_id:
        raise HTTPException(409, "Confirmation does not match the selected VM.")
    key = str(server_id)
    with mutation(), controller() as conn:
        vm = guarded_controls.server(conn, key)
        if vm.status not in {"ACTIVE", "SHUTOFF", "ERROR"} or vm.attached_volumes:
            raise HTTPException(409, "Check VM state and attached volumes before deleting.")
        if not live or request.headers.get("x-control-mode") != "live":
            return {"message": "Preview passed. No VM deleted."}
        for group, _ in guarded_controls.membership(vm, key):
            raise HTTPException(409, f"Drain and remove this VM from port {group['port']} before deleting it.")
        conn.compute.delete_server(key, ignore_missing=False, force=False)
        guarded_controls.mark_deleting(key)
        return JSONResponse({"id": key, "message": "Deletion accepted. Watch Nova for removal."},
                            status_code=202)

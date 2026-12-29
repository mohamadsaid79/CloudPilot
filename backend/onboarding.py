"""Single-worker dashboard jobs. Nova owns the VM, Neutron owns its IP, the agent owns HAProxy."""
import os
import threading
import time
from ipaddress import ip_address, ip_network
from uuid import UUID, uuid4
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from backend import dashboard_session as auth, guarded_controls as guard, instances, pools

router = APIRouter(prefix="/api/onboarding", dependencies=[Depends(auth.verify_admin)])
LAB = ip_network("172.24.4.0/24")
KEY = "cloudpilot-key"
_lock = threading.Lock()
_jobs = {}
_store = None


class Join(pools.Body):
    server: UUID | None = None
    create: instances.Create | None = None
    group: UUID | Literal["original"] | None = None
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    security: UUID | None = None


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def live():
    if (os.getenv("CLOUDPILOT_SIMULATION") == "1" or not pools.enabled()
            or not guard.settings()[1]):
        raise HTTPException(403, "Live VM and pool controls must both be enabled.")


def groups(conn):
    project = guard.project_id(conn)
    return [s for s in conn.network.security_groups(project_id=project)
            if s.project_id == project]


@router.get("/security")
def security():
    with instances.controller() as conn:
        return [{"id": s.id, "name": s.name} for s in groups(conn)]


def policy(conn, choice, port):
    available = groups(conn)
    matches = [s for s in available if (s.id == str(choice) if choice else s.name == "cloudpilot-web")]
    require(len(matches) == 1, "Select cloudpilot-web or another compatible security group.")
    sg = matches[0]
    require(sum(s.name == sg.name for s in available) == 1, "Ambiguous security group name.")
    rules = list(conn.network.security_group_rules(security_group_id=sg.id))
    source = auth.config().get("CLOUDPILOT_LAB_SOURCE") or "172.24.4.1"
    for p in (22, port):
        require(any(r.direction == "ingress" and r.protocol == "tcp"
                    and r.remote_ip_prefix in (source, source + "/32")
                    and r.port_range_min == p == r.port_range_max for r in rules),
                f"Select a group allowing TCP {p} from {source}/32. No firewall rules changed.")
    return sg


def read(body):
    data = pools.remote({"op": "read"})
    require(data["revision"] == body.revision, "Group settings changed. Refresh and retry.")
    if body.group is None:
        return data, None
    group = next((g for g in [data["original"], *data["groups"]] if g["id"] == str(body.group)), None)
    require(data.get("deploy_version") == 1 and group and group["path"] == "/health",
            "Use an existing /health group with the Auto Deploy agent.")
    require(len(group["members"]) < 32 and any(not m["drain"] for m in group["members"]),
            "Group full or missing a serving member.")
    require(group["members"][0]["port"] >= 1024, "Auto Deploy requires a port above 1023.")
    return data, group


def target(conn, key, deploy):
    vm = guard.server(conn, key)
    require(vm.status == "ACTIVE", "Start this VM and wait for ACTIVE.")
    if deploy:
        require(vm.key_name == KEY, "This VM requires cloudpilot-key. Existing keys were not changed.")
    return vm


def external(conn):
    matches = []
    for n in conn.network.networks():
        if n.is_router_external and n.status == "ACTIVE":
            subnets = [ip_network(s.cidr) for s in conn.network.subnets(network_id=n.id)]
            if [s for s in subnets if s.version == 4] == [LAB]:
                matches.append(n)
    require(len(matches) == 1, "Expected one active external network for 172.24.4.0/24.")
    return matches[0].id


def attach(conn, vm, sg, job=None):
    project = guard.project_id(conn)
    ports = [(p, f["ip_address"]) for p in conn.network.ports(device_id=vm.id)
             if p.project_id == project and p.device_id == vm.id and p.device_owner.startswith("compute:")
             for f in p.fixed_ips if ip_address(f["ip_address"]).version == 4]
    require(len(ports) == 1, "Expected exactly one project VM port with a private IPv4 address.")
    port, fixed = ports[0]
    require(port.is_port_security_enabled, "Port security must be enabled before attaching a Floating IP.")
    bound = list(conn.network.ips(port_id=port.id))
    require(len(bound) <= 1, "Multiple addresses found. No addresses moved.")
    if bound:
        address = bound[0]
        require(address.project_id == project and address.port_id == port.id
                and ip_address(address.floating_ip_address) in LAB, "Check existing Floating IP ownership and subnet.")
    else:
        require(not pools.floating(vm), "Nova and Neutron disagree. Refresh before retrying.")
        network = external(conn)
    if job is not None and job.get("ip"):
        require(bound and address.floating_ip_address == job["ip"], "Floating IP binding changed. Check Neutron.")
    if sg and sg.id not in (port.security_group_ids or []):
        if job is not None:
            report(job, safe=False, message="Attaching the security group")
        conn.compute.add_security_group_to_server(vm.id, sg.name)
    if not bound:
        # One Neutron operation allocates AND binds. Never take a free address reserved by another user.
        if job is not None:
            report(job, safe=False, message="Allocating and binding the Floating IP")
        address = conn.network.create_ip(floating_network_id=network, port_id=port.id, fixed_ip_address=fixed)
    ip = address.floating_ip_address
    require(address.port_id == port.id and ip_address(ip) in LAB, "Check the allocation in Neutron.")
    return ip


def candidate(conn, group, key, ip):
    project = guard.project_id(conn)
    inventory = [v for v in conn.compute.servers(details=True) if v.project_id == project]
    members = []
    for old in group["members"]:
        owners = [v.id for v in inventory if old["ip"] in pools.floating(v)]
        identity = old.get("uuid") if group["id"] == "original" else old["id"]
        require(len(owners) == 1 and (not identity or identity == owners[0]),
                "Existing member address changed. Refresh the group.")
        members.append(dict(old, id=owners[0]))
        members[-1].pop("uuid", None)
    members.append(dict(id=key, ip=ip, port=group["members"][0]["port"], weight=1, drain=False))
    return pools.Group(**{k: group[k] for k in ("id","name","company","port","algorithm","path")},
                       members=members)


def flush():
    if _store is not None:
        _store.save("deployments", list(_jobs.values()))


def reconcile(group):
    # A successful manual deploy supersedes the failure for this exact VM and listener.
    with _lock:
        for job in reversed(list(_jobs.values())):
            if job["status"] not in ("failed", "interrupted") or job.get("group") != str(group.id):
                continue
            if any(str(m.id) == job["server"] and not m.drain and
                   (not job.get("ip") or m.ip == job["ip"]) for m in group.members):
                job.update(status="done", message=f"Joined via group editor · port {group.port}")
                flush()
                break


def restore(store):
    global _store
    _store = store
    _jobs.clear()
    resume = []
    for job in store.load("deployments", []):
        _jobs[job["id"]] = job
        if job["status"] == "running":
            if (job.get("server") and job.get("safe") and job.get("expires", 0) > time.time()
                    and job.get("revision") and pools.enabled()):
                resume.append(job)
            else:
                job.update(status="interrupted", message="Interrupted. Check Servers and group membership before retrying.")
    flush()
    for job in resume:
        body = Join(**{k: job.get(k) for k in ("server", "group", "revision", "security")})
        threading.Thread(target=run, args=(job, body), daemon=True).start()


def report(job, **updates):
    with _lock:
        job.update(updates)
        if job.get("id") in _jobs:
            flush()


def prepare(job, body):
    live()
    report(job, message="Checking listener and network policy", safe=True)
    data, group = read(body)
    with instances.controller() as conn:
        sg = policy(conn, body.security, group["members"][0]["port"]) if group else None
        if body.create:
            external(conn)
    if body.create:
        live()
        report(job, safe=False, message="Creating Ubuntu VM with cloudpilot-key")
        key = instances.launch(body.create.model_copy(update={"key": KEY}), True, sg.name)
        report(job, server=key, safe=True, building=True, message="Waiting for Nova")
    else:
        key = str(body.server)
    if job.get("building"):
        for _ in range(120):
            with instances.controller() as conn:
                vm = conn.compute.get_server(key)
                if vm.status == "ACTIVE" and not getattr(vm, "task_state", None):
                    break
                require(vm.status != "ERROR", "Nova build failed. Inspect the VM in Servers.")
            time.sleep(5)
        else:
            raise HTTPException(409, "Build timed out. Check Servers before retrying.")
        report(job, building=False)
    live()
    report(job, message="Checking network and assigning Floating IP")
    with instances.mutation(), instances.controller() as conn:
        data, group = read(body)
        vm = target(conn, key, bool(group))
        require(not any(m.get("uuid", m["id"]) == key or m["ip"] in pools.floating(vm)
                        for g in [data["original"], *data["groups"]] for m in g["members"]),
                "Already a pool member. Refresh Load Balancers.")
        report(job, name=vm.name)
        ip = attach(conn, vm, sg, job)
        report(job, ip=ip, safe=True)
    if not group:
        return "Floating IP attached"
    report(job, message="Waiting for Nova to show the Floating IP")
    deadline = time.monotonic() + min(1200, job.get("expires", time.time()+1200) - time.time())
    while time.monotonic() < deadline:
        live()
        with instances.controller() as conn:
            vm = target(conn, key, True)
            if ip in pools.floating(vm):
                desired = candidate(conn, group, key, ip)
                break
        time.sleep(5)
    else:
        raise HTTPException(409, "Floating IP not visible in Nova. Refresh and retry.")
    change = pools.Change(group=desired, revision=body.revision, deploy=True)
    report(job, message="Checking source, members and deployment plan")
    preview = pools.execute(change, "preview", False)
    require(preview.get("plan") and preview.get("deploy") == [ip], "Unexpected deployment targets. Nothing applied.")
    change = pools.Change(**{**change.model_dump(), "plan": preview["plan"]})
    while True:
        live()
        report(job, safe=False, message="Copying site and verifying HTTP before routing")
        try:
            result = pools.execute(change, "apply", True)
            break
        except HTTPException as err:
            # These errors occur before routing. Never replay an ambiguous agent write.
            retryable = any(s in str(err.detail) for s in (
                "SSH host key unavailable", "SSH failed. Check cloudpilot-key",
                "OpenStack temporarily unavailable", "SSH or HTTP verification failed",
                "Local health check failed"))
            if str(err.detail).startswith("SSH identity pending"):
                retryable = str(key) in str(err.detail)
            if time.monotonic() >= deadline or not retryable:
                raise
            report(job, safe=True, message=f"{err.detail} · retry in 15s · {int(deadline-time.monotonic())}s left")
            time.sleep(15)
    return f"Deployed {result['deployed']['files']} files · routing on :{group['port']}"


def run(job, body):
    try:
        for attempt in range(4):
            try:
                result = prepare(job, body)
                report(job, status="done", message=result)
                return
            except HTTPException as exc:
                if (attempt == 3 or not job.get("safe") or exc.status_code != 503 or
                        not str(exc.detail).startswith(("OpenStack temporarily", "SSH agent unavailable"))):
                    raise
                if job.get("server"):
                    body = body.model_copy(update={"server": UUID(job["server"]), "create": None})
                report(job, message=f"{exc.detail} · retry {attempt+1}/3")
                time.sleep(5 * (attempt+1))
    except HTTPException as exc:
        report(job, status="failed", message=f"{job.get('message', 'Deployment')} · {exc.detail}")
    except Exception:
        report(job, status="failed", message=f"{job.get('message', 'Deployment')} · Check Nova, Neutron and pool state.")


@router.get("")
def jobs():
    with _lock:
        return [{k: j[k] for k in ("id","name","server","started","ip","group","status","message") if k in j}
                for j in reversed(list(_jobs.values()))][:25]


@router.post("", status_code=202)
def start(body: Join, request: Request):
    live()
    if request.headers.get("x-control-mode") != "live":
        raise HTTPException(403, "Explicit live request required.")
    require(bool(body.server) != bool(body.create) and (body.server or body.group),
            "Choose an existing VM or create one with a group.")
    with _lock:
        require(not any(j["status"] == "running" for j in _jobs.values()), "Another deployment is running.")
        job = dict(id=str(uuid4()), status="running", server=str(body.server or ""),
                   name=body.create.name if body.create else str(body.server)[:8], message="Checking settings")
        job.update(group=str(body.group) if body.group else None, revision=body.revision,
                   security=str(body.security) if body.security else None, expires=time.time()+1800,
                   started=int(time.time()))
        _jobs[job["id"]] = job
        if len(_jobs) > 100:
            del _jobs[next(iter(_jobs))]
        flush()
    threading.Thread(target=run, args=(job, body), daemon=True).start()
    return {"id": job["id"]}

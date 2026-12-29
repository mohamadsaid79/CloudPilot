"""Project-scoped ED25519 host pins. No private keys, addresses or console output."""
import asyncio
import base64
import hashlib
import logging
import re
import sqlite3
from contextlib import closing
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend import dashboard_session as auth, guarded_controls as guard, instances
from backend.history import Store

router = APIRouter(prefix="/api/openstack/servers", dependencies=[Depends(auth.verify_admin)])
FP = r"[A-Za-z0-9+/]{43}"
CONFLICT = "SSH key conflict for this UUID. Verify the VM in Nova. Saved key unchanged."


def nova_proof(log):
    matches = re.findall(r"SHA256:("+FP+r")[^\r\n]*?\(ED25519\)", log)
    if not matches:
        return None
    fingerprint = matches[-1]
    for block in reversed(re.findall(r"BEGIN SSH HOST KEY KEYS-----(.*?)-----END SSH HOST KEY KEYS",log,re.S)):
        for encoded in re.findall(r"(?<!\S)ssh-ed25519[ \t]+([A-Za-z0-9+/]{68})(?=\s|$)",block):
            blob = base64.b64decode(encoded, validate=True)
            if not blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
                continue
            if base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=") == fingerprint:
                return {"sha256":fingerprint,"public":encoded}
    return fingerprint


def digest(proof):
    return proof["sha256"] if isinstance(proof,dict) else proof


def pin(project, vm_id, proof=None, source="Nova", store=None):
    key = (project, str(UUID(vm_id)))
    with closing(sqlite3.connect((store or Store()).path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS ssh_host_keys(
            project TEXT NOT NULL, uuid TEXT NOT NULL, sha256 TEXT NOT NULL,
            public_key TEXT, source TEXT NOT NULL, saved INTEGER NOT NULL,
            PRIMARY KEY(project,uuid))""")
        if proof:
            fp = digest(proof)
            public = proof.get("public") if isinstance(proof,dict) else None
            db.execute("""INSERT INTO ssh_host_keys VALUES(?,?,?,?,?,strftime('%s','now'))
                ON CONFLICT(project,uuid) DO UPDATE SET public_key=excluded.public_key
                WHERE ssh_host_keys.sha256=excluded.sha256 AND ssh_host_keys.public_key IS NULL
                AND excluded.public_key IS NOT NULL""", (*key,fp,public,source))
        row = db.execute("SELECT sha256,public_key FROM ssh_host_keys WHERE project=? AND uuid=?",key).fetchone()
        if not row:
            return None
        if proof and row[0] != fp:
            raise HTTPException(409, CONFLICT)
        return {"sha256":row[0],"public":row[1]} if row[1] else row[0]


def resolve(conn, vm, store=None):
    project = guard.project_id(conn)
    if vm.project_id != project:
        raise HTTPException(403,"Server outside the controller project.")
    try:
        log = conn.compute.get_server_console_output(vm.id,length=5000)["output"]
    except Exception:
        log = ""
    # Only use cloud-init host key records, never user keys or arbitrary console commands.
    proof = None
    if isinstance(log,str):
        blocks = re.findall(r"BEGIN SSH HOST KEY FINGERPRINTS-----(.*?)-----END SSH HOST KEY FINGERPRINTS",log,re.S)
        if blocks:
            proof = nova_proof(blocks[-1])
            if proof:
                keys = re.findall(r"BEGIN SSH HOST KEY KEYS-----(.*?)-----END SSH HOST KEY KEYS",log,re.S)
                if keys:
                    proof = nova_proof(blocks[-1]+"\n-----BEGIN SSH HOST KEY KEYS-----"+keys[-1]+"-----END SSH HOST KEY KEYS-----")
    return pin(project,vm.id,proof,store=store)


def required(conn, vm):
    proof = resolve(conn,vm)
    if not proof:
        raise HTTPException(409,f"SSH identity pending for {vm.name} ({vm.id}). Open Servers > Console > SSH trust.")
    return proof


def discover(ids,store):
    with instances.controller() as conn:
        project = guard.project_id(conn)
        for key in ids:
            try:
                if not pin(project,key,store=store):
                    vm = guard.server(conn,key)
                    if vm.status=="ACTIVE":
                        resolve(conn,vm,store)
            except Exception as exc:
                logging.debug("SSH enrollment deferred for %s (%s)",key,type(exc).__name__)


async def monitor(state):
    due = {}
    while True:
        await asyncio.sleep(10)
        try:
            if not guard.settings()[1] or not state.history:
                continue
            active = {s["id"] for s in state.history[-1]["servers"] or [] if s["status"]=="ACTIVE"}
            due = {k:due.get(k,0) for k in active}
            ids = [k for k in sorted(due,key=due.get) if due[k]<=monotonic()][:6]
            if ids:
                await asyncio.to_thread(discover,ids,state.store)
                for k in ids:
                    due[k] = monotonic()+45
        except Exception as exc:
            logging.warning("SSH discovery delayed (%s)",type(exc).__name__)


class Enrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprint: str | None = Field(default=None,pattern="^SHA256:"+FP+"$")


@router.post("/{server_id}/ssh-trust")
def enroll(server_id: UUID, body: Enrollment, request: Request):
    from backend import pools
    if not guard.settings()[1] or request.headers.get("x-control-mode")!="live":
        raise HTTPException(403,"Live mode required.")
    with instances.mutation(), instances.controller() as conn:
        vm = guard.server(conn,str(server_id))
        proof = resolve(conn,vm)
        supplied = body.fingerprint and body.fingerprint[7:]
        if proof and supplied and digest(proof)!=supplied:
            raise HTTPException(409,CONFLICT)
        if not proof and not supplied:
            return {"pending":True}
        fp = digest(proof) or supplied
        ips = pools.floating(vm)
        if vm.status!="ACTIVE" or len(ips)!=1 or vm.key_name!="cloudpilot-key":
            if proof:
                return {"fingerprint":"SHA256:"+fp,"checked":False}
            raise HTTPException(409,"Manual verification requires an active VM with cloudpilot-key and one Floating IP.")
        result = pools.remote(dict(op="console_check",id=vm.id,ip=ips[0],fingerprint=fp))
        if result.get("checked")!=vm.id:
            raise HTTPException(409,"Ubuntu helper did not confirm the VM UUID.")
        if not proof:
            pin(vm.project_id,vm.id,fp,"Console")
        return {"fingerprint":"SHA256:"+fp,"checked":True}

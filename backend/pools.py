"""Local dashboard adapter for the dedicated HAProxy instance."""
import base64
import hashlib
import json
import re
import subprocess
import os
from pathlib import Path
from uuid import UUID
from typing import Literal
from contextlib import closing
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from backend import controls, dashboard_session as auth, guarded_controls as guard, instances

router = APIRouter(prefix='/api/pools',dependencies=[Depends(auth.verify_admin)])
KEY = Path.home()/'.ssh'/'cloudpilot-pools'
HOST = '192.168.56.10'


def nova_proof(log):
    """Pin the ED25519 key printed by cloud-init only when its Nova fingerprint agrees."""
    matches = re.findall(r'SHA256:([a-zA-Z0-9+/]{43})[^\r\n]*?\(ED25519\)', log)
    if not matches:
        return None
    fingerprint = matches[-1]
    for block in reversed(re.findall(r'BEGIN SSH HOST KEY KEYS-----(.*?)-----END SSH HOST KEY KEYS',log,re.S)):
        for encoded in re.findall(r'(?<!\S)ssh-ed25519[ \t]+([A-Za-z0-9+/]{68})(?=\s|$)',block):
            digest = hashlib.sha256(base64.b64decode(encoded, validate=True)).digest()
            if base64.b64encode(digest).decode().rstrip("=") == fingerprint:
                return {"sha256":fingerprint,"public":encoded}
    return fingerprint


def remote(data):
    if not KEY.is_file():
        raise HTTPException(503,'Run python infra/install_pools.py on Windows to connect HAProxy.')
    ssh = str(Path(os.environ['SystemRoot'])/'System32/OpenSSH/ssh.exe') if os.name=='nt' else 'ssh'
    try:
        r = subprocess.run([ssh,'-F','none','-T','-o','StrictHostKeyChecking=yes','-o','BatchMode=yes',
            '-o','IdentitiesOnly=yes','-o','ConnectTimeout=5','-i',str(KEY),'mo@'+HOST,'pools'],
            input=json.dumps(data).encode(),capture_output=True,timeout=(200+110*len(data['group']['members']) if data.get('deploy') else 190) if data['op']=='apply' else (115 if data['op']=='console_reset' else 10))
        payload = json.loads(r.stdout)
        if r.returncode or not isinstance(payload,dict):
            raise ValueError()
    except (OSError,ValueError,subprocess.TimeoutExpired):
        raise HTTPException(503,'SSH agent unavailable. Refresh before retrying and check Ubuntu.') from None
    if 'error' in payload:
        raise HTTPException(409,payload['error'])
    return payload


def enabled():
    env = auth.config()
    return env.get('CLOUDPILOT_CONTROL_MODE')=='live' and env.get('CLOUDPILOT_POOLS_LIVE')=='1'


def floating(vm):
    return [a['addr'] for net in (getattr(vm, "addresses", None) or {}).values() for a in net
            if a.get('OS-EXT-IPS:type')=='floating' and str(a.get('version'))=='4'
            and a.get('addr','').startswith('172.24.4.')]


@router.get('')
def read():
    result = remote({'op':'read'})
    result['live'] = enabled()
    try:
        with closing(controls.get_controller()) as conn:
            project = guard.project_id(conn)
            result['vms'] = [dict(id=v.id,name=v.name,status=v.status,ips=floating(v),key=getattr(v,'key_name',None))
                             for v in conn.compute.servers(details=True) if v.project_id==project]
    except Exception:
        result.update(vms=[], warning='Nova unavailable. Check controller access before making changes.')
    return result


@router.get('/stats')
def stats():
    return remote({'op':'stats'})['rows']


class Body(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Member(Body):
    id: UUID
    ip: str = Field(max_length=15)
    port: int = Field(ge=1,le=65535)
    weight: int = Field(ge=1,le=256)
    drain: bool


class Group(Body):
    id: UUID | Literal["original"]
    company: str = Field(min_length=1,max_length=64)
    name: str = Field(min_length=1,max_length=64)
    algorithm: str = Field(max_length=15)
    path: str = Field(max_length=120)
    port: int = Field(ge=9000,le=9299)
    members: list[Member] = Field(min_length=1,max_length=32)


class Change(Body):
    group: Group
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    delete: bool = False
    deploy: bool = False
    plan: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')


@router.post('/preview')
@router.post('/apply')
def update(body:Change, request:Request):
    op = request.url.path.rsplit('/',1)[-1]
    return execute(body, op, request.headers.get('x-control-mode')=='live')


def execute(body, op, live):
    if body.group.id=="original":
        if body.delete or body.group.port!=9000:
            raise HTTPException(409,"Keep the original listener on port 9000.")
    elif body.group.port<9200:
        raise HTTPException(422,"Select a managed port from 9200 to 9299.")
    if op=='apply' and (not enabled() or not body.plan or not live):
        raise HTTPException(403,'Preview only. Check live settings and review your plan.')
    if body.deploy and body.delete:
        raise HTTPException(409,'Deletion cannot deploy a website.')
    payload=dict(op=op,**body.model_dump(mode='json'))
    with instances.mutation():
        if body.deploy:
            version=remote({'op':'read'}).get('deploy_version')
            if version!=1:
                raise HTTPException(409,'Update Ubuntu using infra/install_pools.py before deploying.')
        if not body.delete:
            with instances.controller() as conn:
                project = guard.project_id(conn)
                by_id = {v.id:v for v in conn.compute.servers(details=True) if v.project_id==project}
                for member in body.group.members:
                    vm = by_id.get(str(member.id))
                    if not vm or member.ip not in floating(vm):
                        raise HTTPException(409,'Floating IP does not belong to this project VM. Refresh.')
                    if not member.drain and (vm.status!='ACTIVE' or getattr(vm,'task_state',None)):
                        raise HTTPException(409,'Active members must be ready in Nova.')
                if op=='apply' and body.deploy:
                    payload['fingerprints']={}
                    for member in body.group.members:
                        try:
                            log=conn.compute.get_server_console_output(str(member.id),length=600).get('output','')
                            proof=nova_proof(log)
                            if proof:
                                payload['fingerprints'][str(member.id)]=proof
                        except Exception:
                            # Older guests can still use an already trusted stack known_hosts entry.
                            pass
        result = remote(payload)
        if op == "apply" and body.deploy and not body.delete:
            from backend import onboarding
            onboarding.reconcile(body.group)
        return result

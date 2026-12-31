"""One JSON request over restricted SSH. No shell commands or config snippets from clients."""
import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import UUID

ROOT = Path('/etc/cloudpilot-pools')
CFG = ROOT / 'pools.cfg'
ORIGINAL = Path('/etc/haproxy/cloudpilot.cfg')
SOCK = '/run/cloudpilot-pools/stats.sock'
UNIT = 'cloudpilot-pools.service'
HAP = '/usr/sbin/haproxy'
BIND = '192.168.122.132'
NETWORK = ipaddress.ip_network('172.24.4.0/24')
PORTS = range(9200, 9300)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def imported(text):
    # Only extract structured routing fields. Never return passwords or raw configuration.
    section = ''
    item = dict(id='original', company='CloudPilot', name='Original website',
                algorithm='roundrobin', path='', members=[], port=None, host=None)
    for line in text.splitlines():
        w = line.split('#')[0].split()
        if not w:
            continue
        if w[0] in ('frontend','backend','listen','global','defaults','peers','resolvers','userlist'):
            section = w[1] if len(w)>1 else ''
        elif section == 'cloudpilot_frontend' and w[0] == 'bind':
            host, port = w[1].rsplit(':',1)
            item.update(host=str(ipaddress.IPv4Address(host)), port=int(port))
        elif section == 'cloudpilot_servers':
            if w[0] == 'balance':
                item['algorithm'] = w[1]
            if w[:2] == ['option','httpchk'] and len(w)>=4:
                item['path'] = w[3]
            if w[0] == 'server':
                ip, port = w[2].rsplit(':',1)
                item['members'].append(dict(id=w[1], ip=str(ipaddress.IPv4Address(ip)),
                    port=int(port), weight=int(w[w.index('weight')+1]) if 'weight' in w else 1,
                    drain='disabled' in w))
    require(item['port'] and item['members'], 'Original CloudPilot frontend/backend not recognised. No changes.')
    meta = next((json.loads(bytes.fromhex(line[len(META):])) for line in text.splitlines()
                 if line.startswith(META)), {})
    if meta:
        item.update(company=meta['company'],name=meta['name'])
    for m in item['members']:
        tag = meta.get('members',{}).get(m['id'])
        if tag:
            m['uuid']=tag[0]
        if not m['weight']:
            m.update(drain=True,weight=tag[1] if tag else 1)
    return item


def check_group(g):
    require(set(g)=={'id','company','name','port','path','algorithm','members'},'Invalid group fields.')
    require(g['id']=='original' or str(UUID(g['id']))==g['id'], 'Invalid pool ID.')
    for k in ('company','name'):
        require(isinstance(g[k],str) and g[k].strip() and g[k].isprintable() and len(g[k])<=64,'Invalid label.')
    allowed = (9000,) if g['id']=='original' else PORTS
    require(type(g['port']) is int and g['port'] in allowed,'Invalid listener port.')
    require(g['algorithm'] in ('roundrobin','leastconn','source'),'Unsupported algorithm.')
    require(re.fullmatch(r'/[a-zA-Z0-9_/.-]{0,119}',g['path']), 'Use an HTTP path such as /health.')
    require(1<=len(g['members'])<=32 and any(not m['drain'] for m in g['members']),'Keep an active member.')
    ids, targets = set(), set()
    for m in g['members']:
        require(set(m)=={'id','ip','port','weight','drain'}, 'Invalid member fields.')
        require(str(UUID(m['id']))==m['id'] and m['id'] not in ids, 'Duplicate or invalid VM.')
        ids.add(m['id'])
        ip = ipaddress.IPv4Address(m['ip'])
        require(ip in NETWORK and 2<=int(str(ip).split('.')[-1])<=254 and str(ip)==m['ip'],
                'Choose a floating IP on 172.24.4.0/24.')
        require(type(m['port']) is int and 1<=m['port']<=65535 and type(m['weight']) is int
                and 1<=m['weight']<=256 and type(m['drain']) is bool,'Invalid port, weight or drain.')
        target = (str(ip),m['port'])
        require(target not in targets, 'Duplicate backend address.')
        targets.add(target)


def key(g):
    return 'cp_' + g['id'].replace('-','')


def render(groups):
    meta = json.dumps(groups,sort_keys=True,separators=(',',':'))
    rev = digest(meta.encode())[:16]
    lines = ['# CloudPilot '+meta,'global','    maxconn 512',
             '    stats socket '+SOCK+' mode 600 level user','defaults','    mode http',
             '    timeout connect 500ms','    timeout client 30s','    timeout server 30s',
             '    timeout check 3s','backend rev_'+rev]
    for g in groups:
        check_group(g)
        k = key(g)
        lines += ['frontend '+k+'_in',f"    bind {BIND}:{g['port']}",'    default_backend '+k,
                  'backend '+k,'    balance '+g['algorithm'],'    option httpchk GET '+g['path'],
                  '    http-check expect status 200','    retries 1','    option redispatch 1',
                  '    retry-on conn-failure empty-response response-timeout',
                  '    http-request disable-l7-retry unless { method GET HEAD }']
        for m in g['members']:
            weight = 0 if m['drain'] else m['weight']
            lines.append(f"    server {m['id']} {m['ip']}:{m['port']} weight {weight} check inter 2s fall 2 rise 2")
    return ('\n'.join(lines)+'\n').encode()


def stats():
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(SOCK)
        s.sendall(b'show stat\n')
        s.shutdown(socket.SHUT_WR)
        raw = s.makefile('rb').read(4000000).decode()
    return list(csv.DictReader(io.StringIO(raw.lstrip('# '))))


def verify(groups, wait=False, changed=None):
    marker = render(groups).decode().split('\nbackend rev_')[1].splitlines()[0]
    for _ in range(40 if wait else 1):
        try:
            rows = stats()
            if any(r['pxname']=='rev_'+marker for r in rows) and all(
                any(r['pxname']==key(g)+'_in' and r['status']=='OPEN' for r in rows) and
                (g!=changed or any(r['pxname']==key(g) and r['status']=='UP' and
                    r.get('check_status')=='L7OK' and r['svname'] in {m['id'] for m in g['members'] if not m['drain']}
                    for r in rows))
                for g in groups):
                return rows
        except OSError:
            pass
        if wait:
            time.sleep(.25)
    raise ValueError('Managed HAProxy unavailable or pool unhealthy. Check cloudpilot-pools.')


def free(port):
    try:
        with socket.socket() as s:
            s.bind((BIND,port))
        return True
    except OSError:
        return False


def atomic(path,data):
    with tempfile.NamedTemporaryFile(dir=ROOT,delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        os.fchmod(f.fileno(),0o600 if path.name.startswith("original-") else 0o640)
        os.fchown(f.fileno(),0,ROOT.stat().st_gid)
    os.replace(f.name,path)


def reload_service(groups, changed=None):
    subprocess.run(['/usr/bin/systemctl','reload',UNIT],timeout=20,check=True,capture_output=True)
    verify(groups, True, changed)


# Only the dedicated CloudPilot backend is editable. Keep the listener and
# unrelated directives (including retry policy and stats scope) byte-for-byte.
ORIGINAL_UNIT = 'cloudpilot-lb.service'
META = '# CloudPilot-9000 '


def original_rows():
    from http.client import HTTPConnection
    conn = HTTPConnection('127.0.0.1', 9101, timeout=2)
    try:
        conn.request('GET', '/stats;csv')
        response = conn.getresponse()
        require(response.status == 200, 'Original statistics unavailable.')
        raw = response.read(2000000).decode()
        return {r['svname']: r for r in csv.DictReader(io.StringIO(raw.lstrip('# ')))
                if r['pxname'] == 'cloudpilot_servers' and r['svname'] != 'BACKEND'}
    finally:
        conn.close()


def original_candidate(old, base, item):
    require(base['host'] == BIND and base['port'] == item['port'] == 9000,
            'The original listener must remain 192.168.122.132:9000.')
    check_group(item)
    previous = {m['ip']:m for m in base['members']}
    wanted = {m['ip']:m for m in item['members']}
    labels = {m['id'] for m in previous.values()}
    require(len(previous)==len(labels)==len(base['members']) and len(wanted)==len(item['members']),
            'One VM per floating IP is required.')
    require(all(re.fullmatch(r'web-[0-9]{2}', n) for n in labels), 'Unsupported server alias.')
    rows = None
    for ip,m in previous.items():
        target = wanted.get(ip)
        if target and m.get('uuid'):
            require(target['id']==m['uuid'], 'Floating IP ownership changed. Check the original configuration.')
        if not target or target['port']!=m['port']:
            require(m['drain'], 'Apply Drain before removing or changing an endpoint.')
            if rows is None:
                rows = original_rows()
            status = rows.get(m['id'],{})
            require(status.get('scur')=='0' and status.get('weight')=='0',
                    'Wait for Drain and zero sessions before removing this member.')

    lines = old.decode().splitlines(keepends=True)
    starts = [i for i,line in enumerate(lines)
              if line.partition('#')[0].split()==['backend','cloudpilot_servers']]
    require(len(starts)==1, 'Expected exactly one cloudpilot_servers backend.')
    start = starts[0]+1
    end = next((i for i in range(start,len(lines)) if re.match(
        r'^\s*(frontend|backend|listen|global|defaults|peers|resolvers|userlist|cache|mailers|program|ring|log-forward)\b',
        lines[i])),len(lines))
    body = []
    seen = set()
    metadata = dict(company=item['company'],name=item['name'],members={})
    def weight(m):
        return 0 if m['drain'] else m['weight']
    def remember(alias,m):
        metadata['members'][alias]=[m['id'],m['weight']]
    for line in lines[start:end]:
        if line.startswith(META):
            continue
        raw, sep, comment = line.partition('#')
        w = raw.split()
        if not w:
            body.append(line)
            continue
        if w[0]=='balance':
            require(len(w)==2 and 'balance' not in seen,'Unsupported balance options.')
            seen.add('balance')
            raw = re.sub(r'^(\s*balance\s+)\S+',lambda x:x[1]+item['algorithm'],raw)
        elif w[:2]==['option','httpchk']:
            require(len(w)==4 and w[2]=='GET' and 'health' not in seen,'Expected option httpchk GET /path.')
            seen.add('health')
            raw = re.sub(r'^(\s*option\s+httpchk\s+GET\s+)\S+',lambda x:x[1]+item['path'],raw)
        elif w[0]=='server':
            require(len(w)>=4 and 'check' in w and not set(w)&{'disabled','backup','track','agent-check','ssl','redir'},
                    'Unsupported server options. No changes.')
            alias = w[1]
            ip = w[2].split(':')[0]
            require(alias not in seen and ip in previous and previous[ip]['id']==alias,'Unexpected member.')
            seen.add(alias)
            if ip not in wanted:
                continue
            m = wanted[ip]
            remember(alias,m)
            raw = raw.replace(w[2], f"{ip}:{m['port']}",1)
            if 'weight' in w:
                raw = re.sub(r'\bweight\s+\d+', 'weight '+str(weight(m)),raw)
            elif weight(m)!=1:
                raw = raw.rstrip()+' weight '+str(weight(m))+(' ' if sep else '\n')
        elif w[0] in ('server-template','http-check') and w[:2]!=['http-check','expect']:
            raise ValueError('Unsupported server or health-check template.')
        body.append(raw+sep+comment)
    require(seen==labels|{'balance','health'},'Incomplete original backend. No changes.')
    if body and not body[-1].endswith('\n'):
        body[-1]+='\n'
    for ip,m in wanted.items():
        if ip in previous:
            continue
        alias = next(f'web-{n:02}' for n in range(3,100) if f'web-{n:02}' not in labels)
        labels.add(alias)
        remember(alias,m)
        body.append(f"    server {alias} {ip}:{m['port']} check inter 2s fall 2 rise 2 weight {weight(m)}\n")
    # Encode labels as data, never as HAProxy syntax.
    header = META+json.dumps(metadata,sort_keys=True).encode().hex()+'\n'
    return ''.join(lines[:start]+[header]+body+lines[end:]).encode()


def healthy(host, port, path):
    from http.client import HTTPConnection, HTTPException
    conn = HTTPConnection(host, port, timeout=2)
    try:
        conn.request('GET',path,headers={'Connection':'close'})
        return conn.getresponse().status==200
    except (OSError,HTTPException):
        return False
    finally:
        conn.close()


def activate_original(expected, strict=True):
    subprocess.run(['/usr/bin/systemctl','reload-or-restart',ORIGINAL_UNIT],
                   timeout=25,check=True,capture_output=True)
    active = {m['id'] for m in expected['members'] if not m['drain']}
    for _ in range(15):
        try:
            rows = original_rows()
            up = {name for name,r in rows.items() if r['status']=='UP' and r['check_status']=='L7OK'}
            if (set(rows)=={m['id'] for m in expected['members']} and
                (active<=up if strict else bool(active & up)) and
                all(rows[m['id']]['weight']==str(0 if m['drain'] else m['weight']) for m in expected['members'])
                and healthy(BIND,9000,expected['path'])):
                return
        except (OSError,ValueError,KeyError):
            pass
        time.sleep(.5)
    raise ValueError('Original listener verification failed.')


def replace_original(data):
    info = ORIGINAL.stat()
    with tempfile.NamedTemporaryFile(dir=ORIGINAL.parent,delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        os.fchown(f.fileno(),info.st_uid,info.st_gid)
        os.fchmod(f.fileno(),info.st_mode & 0o777)
    os.replace(f.name,ORIGINAL)


def site_helpers():
    if __name__ == '__main__':
        return _site
    from infra import site_deploy
    return vars(site_deploy)


def template_bundle(req, current, occupied, catalog):
    slug = req.get('template')
    if slug is None:
        return None
    require(isinstance(slug, str) and slug in catalog, 'Unknown site template. Refresh the catalog.')
    require(req.get('deploy') is True and not req['delete'] and not current
            and req['group']['id'] != 'original', 'Choose a template only for a new managed listener.')
    group = req['group']
    require(group['path'] == '/health', 'Site templates require /health.')
    require(all(not m['drain'] and m['port'] >= 1024 and m['ip'] not in occupied and m['id'] not in occupied
                for m in group['members']), 'Select fresh ACTIVE Ubuntu VMs outside all existing pools.')
    require(len({m['ip'] for m in group['members']}) == len(group['members']),
            'Choose distinct VM addresses.')
    return catalog[slug]


def deployment(req, current, after, occupied, template=None):
    """Derive sources and targets from the locked config, never from browser instructions."""
    if not req.get('deploy'):
        return None
    if template is not None:
        targets = [dict(id=m['id'], ip=m['ip'], port=m['port'], label=m['id'])
                   for m in req['group']['members']]
        if req['op'] == 'preview':
            return [m['ip'] for m in targets]
        fingerprints = req.get('fingerprints', {})
        require(isinstance(fingerprints, dict) and all(fingerprints.get(m['id']) for m in targets),
                'Verified Nova SSH identities are required for template deployment.')
        return site_helpers()['install_bundle'](template, targets, fingerprints, 'template:' + req['template'])
    require(current and not req['delete'], 'Auto Deploy requires an existing group.')
    item=req['group']
    require(item['path']==current['path']=='/health', 'Static deployment requires /health.')
    previous={m['ip']:m for m in current['members']}
    primary=current['id']=='original'
    targets=[]
    sources=[]
    for m in item['members']:
        prior=previous.get(m['ip'])
        if prior:
            identity=prior.get('uuid') if primary else prior['id']
            require(not identity or identity==m['id'], 'Source address changed ownership.')
            if not prior['drain'] and not m['drain'] and prior['port']==m['port']:
                sources.append((prior,m))
        else:
            require(m['ip'] not in occupied and m['id'] not in occupied,
                    'Auto Deploy only provisions fresh VMs outside existing pools.')
            require(not m['drain'] and m['port']>=1024,'Choose an active target port above 1023.')
            alias=next(n['id'] for n in after['members'] if n['ip']==m['ip'])
            targets.append(dict(id=m['id'],ip=m['ip'],port=m['port'],label=alias))
    require(targets and sources,'Select a new VM and keep an existing serving member.')
    if req['op']=='preview':
        return [m['ip'] for m in targets]
    rows=original_rows() if primary else {
        r['svname']:r for r in stats() if r['pxname']==key(current)}
    available=[m for prior,m in sources if rows.get(prior['id'],{}).get('status')=='UP'
               and healthy(m['ip'],m['port'],'/health')]
    require(available,'No UP source in this group. HAProxy unchanged.')
    if __name__=='__main__':
        import runpy
        provision=runpy.run_path('/usr/local/lib/cloudpilot_site_deploy.py')['provision']
    else:
        from infra.site_deploy import provision
    return provision(available,targets,req.get('fingerprints',{}))


def plan_id(req, revision, new, template=None):
    mode=b'deploy-v1' if req.get('deploy') else b'config'
    if template is not None:
        mode = b'template-v1:' + req['template'].encode() + b':' + template['checksum'].encode()
    return digest(revision.encode()+mode+new)


def change_original(req, original, base, revision, old, occupied):
    require(not req['delete'], 'The original listener cannot be deleted.')
    require(ORIGINAL.is_file() and not ORIGINAL.is_symlink(), 'Expected a regular HAProxy file.')
    item = req['group']
    new = original_candidate(original,base,item)
    require(new!=original,'No changes.')
    after = imported(new.decode())
    with tempfile.NamedTemporaryFile(dir=ROOT) as f:
        f.write(new)
        f.flush()
        require(subprocess.run([HAP,'-c','-f',f.name],capture_output=True,timeout=5).returncode==0,
                'HAProxy rejected the original listener changes.')
    plan = plan_id(req,revision,new)
    if req['op']=='preview':
        return dict(plan=plan,before=base,after=after,deploy=deployment(req,base,after,occupied))
    require(req['plan']==plan, 'Preview expired.')
    report=deployment(req,base,after,occupied)
    for m in after['members']:
        if not m['drain']:
            require(healthy(m['ip'],m['port'],after['path']),m['id']+' did not return HTTP 200. No changes.')
    require(ORIGINAL.read_bytes()==original and CFG.read_bytes()==old,'Configuration changed. Refresh.')
    backup = 'original-'+str(time.time_ns())+'.cfg'
    atomic(ROOT/backup,original)
    replace_original(new)
    try:
        activate_original(after)
    except Exception:
        require(ORIGINAL.read_bytes()==new,'Concurrent update. Verify cloudpilot-lb manually.')
        replace_original(original)
        try:
            activate_original(base,False)
        except Exception:
            raise ValueError('Previous file restored. Check cloudpilot-lb and port 9000 manually.')
        raise ValueError('Original listener check failed. Previous configuration restored.')
    return dict(backup=backup,deployed=report)


def change(req):
    old = CFG.read_bytes()
    groups = json.loads(old.splitlines()[0].removeprefix(b'# CloudPilot '))
    require(render(groups)==old,'Managed file modified outside CloudPilot. Refusing to overwrite.')
    original = ORIGINAL.read_bytes()
    base = imported(original.decode())
    revision = digest(original+b'\0'+old)
    if req['op']=='read':
        catalog = site_helpers()['load_catalog']()
        return dict(identity_version=2,deploy_version=1,template_version=1,
                    templates=site_helpers()['catalog_options'](catalog),original=base,groups=groups,revision=revision,host=BIND,
                    ports=[p for p in PORTS if p!=base['port'] and all(g['port']!=p for g in groups) and free(p)])
    require(req['op'] in ('preview','apply') and req['revision']==revision,'Config changed. Refresh first.')
    item = req['group']
    occupied={v for g in [base,*groups] for m in g['members'] for v in (m['ip'],m.get('uuid',m['id']))}
    if item['id']=='original':
        require(req.get('template') is None, 'The original site is protected.')
        return change_original(req,original,base,revision,old,occupied)
    current = next((g for g in groups if g['id']==item['id']),None)
    remaining = [g for g in groups if g!=current]
    if req['delete']:
        require(current and current==item,'Unknown or changed group.')
    else:
        check_group(item)
        require(len(remaining)<32 and item['port']!=base['port'] and
                all(g['port']!=item['port'] for g in remaining),'Listener already assigned.')
        require(all((g['company'].casefold(),g['name'].casefold()) !=
                    (item['company'].casefold(),item['name'].casefold()) for g in remaining),
                'Site name already used for this company.')
        if not current or item['port']!=current['port']:
            require(free(item['port']), 'Port unavailable.')
        remaining.append(item)
    if current and not req['delete']:
        require(item!=current,'No changes.')
        removed = [m for m in current['members'] if not any(
            (n['id'],n['ip'],n['port'])==(m['id'],m['ip'],m['port']) for n in item['members'])]
        for m in removed:
            require(m['drain'],'Apply Drain before removing or changing an endpoint.')
            require(any(r['pxname']==key(current) and r['svname']==m['id'] and r['scur']=='0'
                        for r in stats()),'Wait for connections to finish.')
    template = template_bundle(req,current,occupied,site_helpers()['load_catalog']()) if req.get('template') is not None else None
    new = render(remaining)
    require(len(new.splitlines()[0])<60000,'Managed configuration limit reached.')
    require(new!=old,'No changes.')
    with tempfile.NamedTemporaryFile(dir=ROOT) as f:
        f.write(new)
        f.flush()
        require(subprocess.run([HAP,'-c','-f',f.name],capture_output=True,timeout=5).returncode==0,
                'HAProxy rejected the candidate.')
    plan = plan_id(req,revision,new,template)
    if req['op']=='preview':
        result = dict(plan=plan,before=current,after=None if req['delete'] else item,
                      deploy=deployment(req,current,item,occupied,template))
        if template is not None:
            result['template'] = dict(id=req['template'],name=template['name'],checksum=template['checksum'])
        return result
    require(plan==req['plan'] and CFG.read_bytes()==old and ORIGINAL.read_bytes()==original,'Preview expired.')
    report=deployment(req,current,item,occupied,template)
    require(CFG.read_bytes()==old and ORIGINAL.read_bytes()==original,'Config changed. Refresh before applying.')
    backup = 'backup-'+str(time.time_ns())+'.cfg'
    atomic(ROOT/backup,old)
    atomic(CFG,new)
    try:
        reload_service(remaining, None if req['delete'] else item)
    except Exception:
        atomic(CFG,old)
        try:
            reload_service(groups)
        except Exception:
            raise ValueError('Previous file restored. Check managed service manually.')
        raise ValueError('Reload or health verification failed. Previous configuration restored.')
    return dict(backup=backup,deployed=report)



# Only these two console operations are accepted. No supplied shell commands.
def console_hash(raw):
    import ctypes
    import secrets
    require(isinstance(raw,str) and re.fullmatch(r'[ -~]{16,128}',raw) and raw.strip()==raw,
            'Invalid console password format.')
    salt = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789./')
                   for _ in range(16))
    crypt = ctypes.CDLL('libcrypt.so.1').crypt
    crypt.argtypes = [ctypes.c_char_p,ctypes.c_char_p]
    crypt.restype = ctypes.c_char_p
    output = crypt(raw.encode('ascii'), ('$6$rounds=500000$'+salt+'$').encode('ascii'))
    require(output and output.startswith(b'$6$rounds=500000$'), 'Ubuntu password hashing unavailable.')
    return {'hash':output.decode('ascii')}


if __name__ == '__main__':
    import runpy
    _site = runpy.run_path('/usr/local/lib/cloudpilot_site_deploy.py')
    IDENTITY, IDENTITY_ERRORS = _site['IDENTITY'], _site['IDENTITY_ERRORS']
else:
    from infra.site_deploy import IDENTITY, IDENTITY_ERRORS

RESET_CONSOLE = IDENTITY + r"""
import json,os,subprocess,sys,uuid
from pathlib import Path
req=json.load(sys.stdin)

def fail(reason):
    print(json.dumps(dict(reason=reason)))
    sys.exit()

def root(*args, payload=None):
    return subprocess.run(['sudo','-n',*args],input=payload,text=True,
                          capture_output=True,timeout=20)

stage='system'
try:
    if not any(line in ('ID=ubuntu','ID="ubuntu"') for line in Path('/etc/os-release').read_text().splitlines()):
        fail('system')
    stage='sudo'
    if root('/usr/bin/true').returncode:
        fail(stage)
    stage='identity'
    problem=guest_identity(req['id'],root)
    if problem:
        fail(problem)
    stage='boot'
    if root('/usr/bin/test','-f','/var/lib/cloud/instance/boot-finished').returncode:
        result=root('/usr/bin/cloud-init','status','--format=json')
        if result.returncode:
            fail(stage)
        report=json.loads(result.stdout)
        if (report.get('status')!='done' or report.get('errors') or report.get('recoverable_errors')
                or report.get('extended_status','done')!='done'):
            fail(stage)
    stage='account'
    current=root('/usr/bin/passwd','-S','ubuntu')
    if current.returncode or not current.stdout.startswith('ubuntu '):
        fail(stage)
    stage='policy'
    peer=os.environ['SSH_CONNECTION'].split()
    test=root('/usr/sbin/sshd','-T','-C','user=ubuntu,host='+peer[0]+',addr='+peer[0]+',laddr='+peer[2]+',lport='+peer[3])
    if test.returncode:
        fail(stage)
    opts=test.stdout.lower().splitlines()
    if 'passwordauthentication no' not in opts or 'kbdinteractiveauthentication no' not in opts:
        fail('ssh')
    if req['check']:
        print(json.dumps({'checked':req['id']}))
        sys.exit()
    stage='password'
    if root('/usr/sbin/chpasswd','-e',payload='ubuntu:'+req['hash']+chr(10)).returncode:
        fail(stage)
    stage='verify'
    final=root('/usr/bin/passwd','-S','ubuntu')
    if final.returncode or not final.stdout.startswith('ubuntu P '):
        fail(stage)
    print(json.dumps({'reset':req['id']}))
except Exception:
    fail(stage)
"""

CONSOLE_ERRORS = {
    'system':'Guest is not a supported Ubuntu image.',
    'sudo':'The ubuntu user needs non-interactive sudo on this VM.',
    **IDENTITY_ERRORS,
    'boot':'Cloud-init completion not confirmed. Check guest boot status.',
    'account':'Cannot verify the ubuntu account. Check the selected image.',
    'policy':'Cannot verify the effective sshd configuration. No password changed.',
    'ssh':'SSH password or keyboard-interactive access is enabled. Reset blocked.',
    'password':'Ubuntu rejected the password update. Check disk and account state.',
    'verify':'Password update sent but account status is unconfirmed. Try the console first.',
}


def console_reset(req):
    ip=ipaddress.IPv4Address(req['ip'])
    require(ip in NETWORK and 2<=int(str(ip).split('.')[-1])<=254, 'Invalid lab address.')
    key=str(UUID(req['id']))
    check = req.get('op')=='console_check'
    request = dict(id=key,check=check)
    if not check:
        value=req['hash']
        require(re.fullmatch(r'\$6\$rounds=500000\$[A-Za-z0-9./]{16}\$[A-Za-z0-9./]{86}',value),
                'Unsupported password hash.')
        request['hash']=value
    fp=req.get('fingerprint')
    require(fp is None or re.fullmatch(r'[A-Za-z0-9+/]{43}',fp),'Invalid guest fingerprint.')
    if __name__=='__main__':
        import runpy
        guest=runpy.run_path('/usr/local/lib/cloudpilot_site_deploy.py')['guest']
    else:
        from infra.site_deploy import guest
    try:
        result=guest(str(ip),RESET_CONSOLE,request,fp)
    except subprocess.TimeoutExpired:
        raise ValueError('SSH timed out. Check the VM and console before retrying.') from None
    except ValueError as exc:
        msg = str(exc)
        if msg.startswith('SSH host key unavailable'):
            raise ValueError('No SSH host key on TCP 22. Check network, security group and guest boot.') from None
        if msg.startswith('SSH host key differs'):
            raise ValueError('SSH fingerprint differs from Nova. Verify the VM and Floating IP.') from None
        if msg.startswith('SSH failed.'):
            raise ValueError('SSH connection or key authentication failed. Check cloudpilot-key and host trust.') from None
        raise ValueError('Guest script returned no valid confirmation. Check Python 3 and the console.') from None
    except Exception:
        raise ValueError('Ubuntu helper could not run the guest check. Inspect the SSH helper.') from None
    require(isinstance(result,dict),'No guest confirmation.')
    if 'reason' in result:
        raise ValueError(CONSOLE_ERRORS.get(result['reason'],'Unrecognized guest check result.'))
    field='checked' if check else 'reset'
    require(result.get(field)==key,'No VM confirmation. Check the console first.')
    return {field:key}


if __name__=='__main__':
    import fcntl
    try:
        with (ROOT/'agent.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if sys.argv[1:]==['--init']:
                if not CFG.exists():
                    atomic(CFG,render([]))
                sys.exit(0)
            req = json.loads(sys.stdin.buffer.read(65537))
            if req['op']=='identity_version':
                result={'identity_version':2}
            elif req['op']=='console_hash':
                result=console_hash(req['password'])
            elif req['op'] in ('console_reset','console_check'):
                result=console_reset(req)
            elif req['op']=='stats':
                fields = ('pxname','svname','status','scur','hrsp_2xx','hrsp_3xx','hrsp_4xx','hrsp_5xx')
                result = {'rows':[{k:r[k] for k in fields} for r in stats()]}
            else:
                result = change(req)
            print(json.dumps(result))
    except ValueError as e:
        if sys.argv[1:]:
            raise
        print(json.dumps({'error':str(e)[:180]}))
    except Exception:
        if sys.argv[1:]:
            raise
        print(json.dumps({'error':'Check the Ubuntu agent, HAProxy files and service.'}))

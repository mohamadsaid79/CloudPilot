"""Static site provisioning for the CloudPilot Ubuntu lab. No client-supplied commands."""
import re
import base64
import hashlib
import json
import shlex
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath
from http.client import HTTPConnection, HTTPException

# Shared by the read-only SSH check, password changes, export and install.
IDENTITY_ERRORS = {
    "identity": "Neither guest UUID matches Nova. Check Floating IP ownership.",
    "missing": "No usable UUID from cloud-init or DMI. Check guest metadata.",
    "cloud_conflict": "DMI matches Nova but cloud-init reports another UUID. Stopped.",
    "dmi_conflict": "Cloud-init matches Nova but DMI reports another UUID. Stopped.",
    "id_timeout": "Timed out reading guest identity. Check sudo and hostname resolution.",
}
IDENTITY = r"""
import subprocess
from uuid import UUID

def guest_identity(expected, read):
    nova = UUID(expected)
    def value(path):
        try:
            result = read('/usr/bin/cat',path)
            if result.returncode:
                return None
            item = UUID(result.stdout.strip())
            return item if item.int not in (0,2**128-1) else None
        except ValueError:
            return None
    try:
        cloud = value('/var/lib/cloud/data/instance-id')
        dmi = value('/sys/class/dmi/id/product_uuid')
    except (subprocess.TimeoutExpired, OSError):
        return 'id_timeout'
    if not cloud and not dmi:
        return 'missing'
    # Some SMBIOS implementations reverse the first three fields.
    # Require independent confirmation from cloud-init for that representation.
    if cloud == nova and dmi and UUID(bytes_le=dmi.bytes) == nova:
        dmi = nova
    if cloud and cloud != nova:
        return 'cloud_conflict' if dmi == nova else 'identity'
    if dmi and dmi != nova:
        return 'dmi_conflict' if cloud == nova else 'identity'
    return None
"""

# Executed as ubuntu on the guest. Filenames and bytes travel in JSON on stdin.
COMMON = IDENTITY + r'''
import base64, hashlib, json, os, re, sys, subprocess, tempfile, shutil
from pathlib import Path
from uuid import UUID
from http.client import HTTPConnection
import time
site = Path('/home/ubuntu/website')
req = json.load(sys.stdin)
def need(ok, msg):
    if not ok:
        raise SystemExit('CP: '+msg)
def read_identity(*args):
    return subprocess.run(['sudo','-n',*args],text=True,capture_output=True,timeout=20)
problem = guest_identity(req['id'], read_identity)
if problem:
    raise SystemExit("CP_ID:"+problem)
need(not site.is_symlink(), 'Unexpected website symlink.')
def allowed(path):
    return (not path.is_absolute() and all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9._ @+-]{0,159}',s)
            for s in path.parts) and path.suffix.lower() in
            '.html .htm .css .js .mjs .svg .jpg .jpeg .png .webp .gif .ico .woff .woff2 .ttf .avif .webmanifest'.split())
def checksum(files):
    return hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()
def snapshot():
    files={}
    size=0
    for p in site.rglob('*'):
        rel=p.relative_to(site)
        need(not p.is_symlink(),'Symlinks are unsupported.')
        if p.is_dir() or str(rel)=='health' or any(x.startswith('.') for x in rel.parts):
            continue
        need(p.is_file() and allowed(rel),'Only public static assets are supported.')
        size+=p.stat().st_size
        need(size<=8388608 and len(files)<512,'Static site exceeds 8 MiB or 512 assets.')
        files[str(rel)]=base64.b64encode(p.read_bytes()).decode()
    need('index.html' in files,'Missing index.html.')
    return files
'''
EXPORT = COMMON + r'''
need(subprocess.run(['systemctl','is-active','--quiet','cloudpilot-web.service']).returncode==0,
     'Source service inactive.')
files=snapshot()
conn=HTTPConnection('127.0.0.1',req['port'],timeout=5)
conn.request('GET','/')
r=conn.getresponse()
need(r.status==200 and r.read(8388609)==base64.b64decode(files['index.html']),'Source index does not match.')
print(json.dumps(dict(files=files,checksum=checksum(files))))
'''

# No guest-supplied site content is executed or installed as root.
UNIT = r'''
import sys,subprocess,os
from pathlib import Path
port=int(sys.argv[1])
if not 1024<=port<=65535:
    raise SystemExit(1)
unit=Path('/etc/systemd/system/cloudpilot-web.service')
content=f"""[Unit]
Description=CloudPilot static site (Auto Deploy)
After=network.target
[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/website
ExecStart=/usr/bin/python3 -I -m http.server {port} --bind 0.0.0.0
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
[Install]
WantedBy=multi-user.target
"""
if unit.is_symlink() or (unit.exists() and unit.read_text()!=content):
    raise SystemExit(1)
if not unit.exists():
    with unit.open('x') as f:
        f.write(content)
subprocess.run(['systemctl','daemon-reload'],check=True)
subprocess.run(['systemctl','enable','--now',unit.name],check=True)
'''
INSTALL = COMMON + '\nUNIT='+repr(UNIT)+'\n' + r'''
files=req['files']
need(checksum(files)==req['checksum'] and 'index.html' in files,'Transfer checksum mismatch.')
port=req['port']
identity={'status':'ok','instance':req['label'],'server_id':req['id']}
need(1024<=port<=65535,'Use an unprivileged web port.')
unit=Path('/etc/systemd/system/cloudpilot-web.service')
if site.exists():
    health=site/'health'
    need(not health.is_symlink() and health.is_file() and json.loads(health.read_text())==identity and
         checksum(snapshot())==req['checksum'],'Existing website protected. Use a fresh target.')
else:
    need(not unit.exists() and not unit.is_symlink() and
         subprocess.run(['systemctl','cat','cloudpilot-web.service'],capture_output=True).returncode!=0,
         'Target already has a web service.')
    import socket
    with socket.socket() as sock:
        try: sock.bind(('0.0.0.0',port))
        except OSError: need(False,'Target port busy.')
    temp=Path(tempfile.mkdtemp(dir=site.parent,prefix='.cloudpilot-'))
    try:
        size=0
        for path,value in files.items():
            rel=Path(path)
            need(allowed(rel) and str(rel)==path,'Unsafe asset name.')
            raw=base64.b64decode(value,validate=True)
            size+=len(raw)
            need(size<=8388608 and len(files)<=512,'Asset limit exceeded.')
            dest=temp/rel
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(raw)
        (temp/'health').write_text(json.dumps(identity))
        need(not site.exists() and not site.is_symlink(),'Target changed.')
        temp.rename(site)
    finally:
        if temp.exists(): shutil.rmtree(temp)
need(checksum(snapshot())==req['checksum'],'Destination files differ.')
subprocess.run(['sudo','-n','/usr/bin/python3','-I','-c',UNIT,str(port)],check=True)
for _ in range(20):
    try:
        conn=HTTPConnection('127.0.0.1',port,timeout=2)
        conn.request('GET','/health')
        res=conn.getresponse()
        if res.status==200 and json.loads(res.read(2048))==identity:
            break
    except (OSError,ValueError):
        pass
    time.sleep(.5)
else: need(False,'Local health check failed.')
print(json.dumps(dict(checksum=req['checksum'])))
'''


# Only root-installed catalog files may be selected by the restricted agent.
CATALOG_FILE = Path('/usr/local/lib/cloudpilot_site_catalog.json')
ASSET_EXTENSIONS = set('.html .htm .css .js .mjs .svg .jpg .jpeg .png .webp .gif .ico .woff .woff2 .ttf .avif .webmanifest'.split())
SLUG = re.compile(r'[a-z0-9][a-z0-9-]{0,47}')


def asset_name(name):
    path = PurePosixPath(name)
    return (not path.is_absolute() and str(path) == name and
            all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9._ @+-]{0,159}', part) for part in path.parts)
            and path.suffix.lower() in ASSET_EXTENSIONS)


def bundle_checksum(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def validate_catalog(data):
    if not isinstance(data, dict) or not 1 <= len(data) <= 32:
        raise ValueError('Catalog must contain 1–32 templates.')
    for slug, template in data.items():
        if (not SLUG.fullmatch(slug) or not isinstance(template, dict)
                or set(template) != {'name', 'description', 'files', 'checksum'}):
            raise ValueError('Invalid template catalog entry.')
        for key, limit in (('name', 64), ('description', 160)):
            value = template[key]
            if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
                raise ValueError('Invalid template metadata.')
        files = template['files']
        if not isinstance(files, dict) or 'index.html' not in files or len(files) > 512:
            raise ValueError('Template needs index.html and at most 512 assets.')
        size = 0
        for name, encoded in files.items():
            if not asset_name(name) or not isinstance(encoded, str):
                raise ValueError('Unsafe template asset name.')
            size += len(base64.b64decode(encoded, validate=True))
            if size > 8388608:
                raise ValueError('Template exceeds 8 MiB.')
        if template['checksum'] != bundle_checksum(files):
            raise ValueError('Template checksum mismatch.')
    return data


def build_catalog(root):
    """Package version-controlled static files; never fetch browser-supplied URLs."""
    root = Path(root)
    manifest = json.loads((root / 'catalog.json').read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or not 1 <= len(manifest) <= 32:
        raise ValueError('Invalid template manifest.')
    catalog = {}
    for slug, meta in manifest.items():
        if not SLUG.fullmatch(slug) or not isinstance(meta, dict) or set(meta) != {'name', 'description'}:
            raise ValueError('Invalid template manifest entry.')
        folder = root / slug
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError('Missing or linked template folder.')
        files, size = {}, 0
        for path in sorted(folder.rglob('*')):
            if path.is_symlink():
                raise ValueError('Template symlinks are unsupported.')
            if path.is_dir():
                continue
            name = path.relative_to(folder).as_posix()
            if not path.is_file() or not asset_name(name):
                raise ValueError('Only public static template assets are supported.')
            size += path.stat().st_size
            if size > 8388608 or len(files) >= 512:
                raise ValueError('Template exceeds 8 MiB or 512 assets.')
            files[name] = base64.b64encode(path.read_bytes()).decode()
        catalog[slug] = dict(**meta, files=files, checksum=bundle_checksum(files))
    return validate_catalog(catalog)


def load_catalog(path=CATALOG_FILE):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ValueError('Invalid installed template catalog.')
    return validate_catalog(json.loads(path.read_text(encoding='utf-8')))


def catalog_options(catalog):
    return [dict(id=slug, name=value['name'], description=value['description'],
                 checksum=value['checksum']) for slug, value in catalog.items()]


def verified_key(ip, proof, prefix):
    # Nova supplies either the fingerprint alone or the public key plus fingerprint.
    fingerprint = proof.get('sha256') if isinstance(proof, dict) else proof
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[A-Za-z0-9+/]{43}',fingerprint):
        raise ValueError('Invalid Nova SSH fingerprint.')
    if isinstance(proof,dict):
        keys = {proof['public'].encode('ascii')}
    else:
        try:
            scan=subprocess.run(prefix+['/usr/bin/ssh-keyscan','-T','12','-t','ed25519',ip],
                                capture_output=True,timeout=17)
        except subprocess.TimeoutExpired:
            raise ValueError('SSH host key unavailable. Timed out waiting for ED25519.') from None
        keys=set()
        for line in scan.stdout.splitlines():
            fields=line.strip().split()
            if not fields or fields[0].startswith(b'#'):
                continue
            if len(fields)>=3 and fields[0] in (ip.encode(),b'['+ip.encode()+b']:22') and fields[1]==b'ssh-ed25519':
                keys.add(fields[2])
        if not keys:
            raise ValueError('SSH host key unavailable. No ED25519 response from TCP 22.')
    if len(keys)!=1:
        raise ValueError('SSH host key differs from Nova. Conflicting key records.')
    encoded=keys.pop()
    try:
        blob=base64.b64decode(encoded,validate=True)
    except ValueError:
        raise ValueError('Invalid SSH key encoding.') from None
    if len(blob)!=51 or not blob.startswith(b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'):
        raise ValueError('Invalid SSH key format.')
    actual=base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')
    if actual!=fingerprint:
        raise ValueError('SSH host key differs from Nova.')
    return ip.encode()+b' ssh-ed25519 '+base64.b64encode(blob)+b'\n'


def guest(ip, script, data, fingerprint=None):
    prefix=['/usr/sbin/runuser','-u','stack','--']
    with tempfile.TemporaryDirectory() as directory:
        known='/opt/stack/.ssh/known_hosts'
        if fingerprint:
            known=directory+'/known'
            Path(known).write_bytes(verified_key(ip, fingerprint, prefix))
            Path(known).chmod(0o644)
            Path(directory).chmod(0o711)
        args=prefix+['/usr/bin/ssh','-F','none','-T','-o','BatchMode=yes','-o','IdentitiesOnly=yes',
                     '-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+known,
                     *(['-o','HostKeyAlgorithms=ssh-ed25519','-o','GlobalKnownHostsFile=/dev/null',
                        '-o','UpdateHostKeys=no'] if fingerprint else []),
                     '-o','ConnectTimeout=12','-i','/opt/stack/.ssh/cloudpilot-key','ubuntu@'+ip,
                     '/usr/bin/python3 -I -c '+shlex.quote(script)]
        with tempfile.TemporaryFile() as out:
            result=subprocess.run(args,input=json.dumps(data).encode(),stdout=out,stderr=subprocess.PIPE,timeout=85)
            if result.returncode:
                # Never relay arbitrary guest logs or shell commands to the browser.
                if result.returncode==1:
                    for line in result.stderr.splitlines():
                        if line.startswith(b'CP_ID:'):
                            reason = line[6:].decode('ascii',errors='replace')
                            if reason in IDENTITY_ERRORS:
                                raise GuestIdentityError(IDENTITY_ERRORS[reason])
                if result.returncode==255:
                    raise ValueError('SSH failed. Check cloudpilot-key, guest host key and TCP 22.')
                raise ValueError('Guest refused deployment. Check Ubuntu, existing files/service, port, sudo and VM identity.')
            out.seek(0)
            return json.loads(out.read(12582912))


def fetch(m,path,limit):
    conn=HTTPConnection(m['ip'],m['port'],timeout=4)
    try:
        conn.request('GET',path,headers={'Connection':'close'})
        r=conn.getresponse()
        if r.status!=200:
            raise ValueError('Expected HTTP 200.')
        return r.read(limit)
    finally:
        conn.close()


class GuestIdentityError(ValueError):
    pass


def provision(sources, targets, fingerprints):
    rejected = None
    for source in sources:
        try:
            bundle=guest(source['ip'],EXPORT,dict(id=source['id'],port=source['port']),fingerprints.get(source['id']))
            index=base64.b64decode(bundle['files']['index.html'],validate=True)
            if not isinstance(bundle['files'],dict) or not isinstance(bundle.get('checksum'),str):
                continue
            if fetch(source,'/',8388609)!=index:
                continue
            break
        except GuestIdentityError as exc:
            rejected = "Source "+source["ip"]+": "+str(exc)
            continue
        except (ValueError,KeyError,TypeError,AttributeError,OSError,HTTPException,subprocess.SubprocessError):
            continue
    else:
        if rejected:
            raise ValueError(rejected)
        raise ValueError('No healthy source with SSH access and a matching static website in this group.')
    return install_bundle(bundle, targets, fingerprints, source['ip'])


def install_bundle(bundle, targets, fingerprints, source):
    index = base64.b64decode(bundle['files']['index.html'], validate=True)
    for target in targets:
        try:
            reply=guest(target['ip'],INSTALL,dict(**target,files=bundle['files'],checksum=bundle['checksum']),
                        fingerprints.get(target['id']))
            if reply['checksum']!=bundle['checksum']:
                raise ValueError('Checksum mismatch.')
            expected=dict(status='ok',instance=target['label'],server_id=target['id'])
            for n in range(2):
                if json.loads(fetch(target,'/health',2048))!=expected or fetch(target,'/',8388609)!=index:
                    raise ValueError('Identity or index did not match.')
                if not n:
                    time.sleep(1)
        except (ValueError,KeyError,OSError,HTTPException,subprocess.SubprocessError) as exc:
            detail=str(exc)[:130] if type(exc) in (ValueError,GuestIdentityError) else 'SSH or HTTP verification failed.'
            raise ValueError(target['ip']+' excluded. '+detail) from None
    return dict(source=source,files=len(bundle['files']),targets=[m['ip'] for m in targets])

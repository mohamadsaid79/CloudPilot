"""Run on Windows with the same account as the CloudPilot launcher."""
from pathlib import Path
import subprocess as sp
import json
import secrets
import tempfile
from site_deploy import build_catalog

host = 'moshelmy@192.168.122.132'
folder = Path(__file__).resolve().parent
key = Path.home()/'.ssh'/'cloudpilot-pools'
key.parent.mkdir(mode=0o700,exist_ok=True)
if not key.exists():
    sp.run(['ssh-keygen','-q','-t','ed25519','-f',str(key),'-N','','-C','cloudpilot-pools'],check=True)
remote = 'cp-install-'+secrets.token_hex(10)
with tempfile.TemporaryDirectory() as temp:
    files = []
    for file in ['pool_agent.py','site_deploy.py','install_pools.sh']:
        dest = Path(temp)/file
        dest.write_bytes((folder/file).read_bytes().replace(b'\r\n',b'\n'))
        files.append(str(dest))
    catalog = Path(temp) / "site_catalog.json"
    catalog.write_text(json.dumps(build_catalog(folder.parent / "sites")), encoding="utf-8")
    files.append(str(catalog))
    # Send only the public key.
    sp.run(['ssh',host,'mkdir -m 700 '+remote],check=True)
    sp.run(['scp',*files,str(key)+'.pub',host+':'+remote+'/'],check=True)
    sp.run(['ssh','-t',host,'cd '+remote+' && sudo /bin/bash install_pools.sh && cd .. && rm -r '+remote],check=True)
test=sp.run(['ssh','-F','none','-T','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-i',str(key),host,'pools'],
       input=b'{"op":"read"}',stdout=sp.PIPE,check=True)
info=json.loads(test.stdout)
if 'error' in info:
    raise SystemExit(info['error'])
original=info['original']
if info.get('deploy_version')!=1 or info.get('template_version')!=1 or not info.get('templates'):
    raise SystemExit('Ubuntu agent upgrade failed.')
print('Auto Deploy agent v1 ready; templates:', ', '.join(t['name'] for t in info['templates']))
print('SSH verified. Original port',original['port'],'with',len(original['members']),'members.')
print('Open http://127.0.0.1:8080/#pools after restarting the Windows dashboard.')

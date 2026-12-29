import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch
from uuid import uuid4
from fastapi.testclient import TestClient
from backend import console_password as cp, main
from infra import pool_agent

SECRET = "example-only-console-12345"
ENDPOINT = "/api/settings/console"
HASH = "$6$rounds=500000$"+"C"*16+"$"+"d"*86


class ConsolePasswordTest(unittest.TestCase):
    def setUp(self):
        self.project, self.vm = str(uuid4()),str(uuid4())
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))/"local"
        self.enterContext(patch.object(cp,"DIRECTORY",self.dir))
        self.enterContext(patch.object(cp.auth,"_sessions",{"login":float("inf")}))
        self.enterContext(patch.object(cp.auth,"config",return_value={}))
        self.live = self.enterContext(patch.object(cp.guard,"settings",return_value=({},True)))
        self.conn = self.enterContext(patch.object(cp.instances.controls,"get_controller")).return_value
        self.conn.session.get_project_id.return_value=self.project
        self.server=Obj(id=self.vm,name="web3",project_id=self.project,status="ACTIVE",key_name="cloudpilot-key",
                        addresses={"private":[{"version":4,"OS-EXT-IPS:type":"floating","addr":"172.24.4.30"}]})
        self.conn.compute.get_server.return_value=self.server
        self.conn.compute.get_server_console_output.return_value={"output":""}
        self.enterContext(patch("backend.ssh_trust.required",return_value="A"*43))
        self.remote=self.enterContext(patch.object(cp.pools,"remote",side_effect=lambda req:
            {"hash":HASH} if req["op"]=="console_hash" else {"reset":req["id"]}))
        self.c=TestClient(main.app,base_url=cp.auth.ORIGIN,client=("127.0.0.1",4400),
                          headers={"origin":cp.auth.ORIGIN,"x-cloudpilot":"dashboard","x-control-mode":"live"})
        self.addCleanup(self.c.close)
        self.c.cookies.set(cp.auth.COOKIE,"login")
        self.body=dict(mode="save",password=SECRET,confirm=SECRET)
        self.url=ENDPOINT+"/"+self.vm

    def test_default(self):
        self.assertFalse(self.c.get(ENDPOINT).json()["enabled"])
        res=self.c.post(ENDPOINT,json=self.body)
        self.assertEqual(res.status_code,200)
        self.assertEqual(cp.location(self.conn).read_text(),HASH)
        self.assertTrue(self.c.get(ENDPOINT).json()["enabled"])
        options=cp.create_options(self.conn,"cloudpilot-ubuntu-24.04")
        raw=base64.b64decode(options["user_data"]).decode()
        self.assertNotIn(SECRET,raw+res.text)
        self.assertNotIn(HASH,res.text+self.c.get(ENDPOINT).text)
        config=json.loads(raw.split("\n",1)[1])
        self.assertFalse(config["ssh_pwauth"])
        self.assertEqual(config["chpasswd"]["users"],[dict(name="ubuntu",type="hash",password=HASH)])
        self.assertEqual(cp.create_options(self.conn,"cirros"),{})
        self.assertEqual(self.c.post(ENDPOINT,json={"mode":"disable"}).status_code,200)
        self.assertEqual(cp.create_options(self.conn,"ubuntu"),{})
        self.conn.compute.create_server.assert_not_called()

    def test_reset(self):
        self.assertEqual(self.c.post(self.url,json={"mode":"default"}).status_code,409)
        self.c.post(ENDPOINT,json=self.body)
        self.assertEqual(self.c.post(self.url,json={"mode":"default"}).status_code,200)
        request=self.remote.call_args.args[0]
        self.assertEqual((request["op"],request["id"],request["ip"]),("console_reset",self.vm,"172.24.4.30"))
        self.assertNotIn(SECRET,str(request))
        self.assertEqual(self.c.post(self.url,json=dict(self.body,mode="custom")).status_code,200)
        self.conn.compute.reboot_server.assert_not_called()

    def test_scope(self):
        self.server.project_id=str(uuid4())
        self.assertEqual(self.c.post(self.url,json=dict(self.body,mode="custom")).status_code,403)
        self.remote.assert_not_called()

    def test_missing_ip(self):
        self.server.addresses={}
        self.assertEqual(self.c.post(self.url,json=dict(self.body,mode="custom")).status_code,409)
        self.remote.assert_not_called()

    def test_session(self):
        self.live.return_value=({},False)
        self.assertEqual(self.c.post(ENDPOINT,json=self.body).status_code,403)
        self.c.cookies.clear()
        self.assertEqual(self.c.get("/settings.js").status_code,200)
        self.assertEqual(self.c.post(ENDPOINT,json=self.body).status_code,401)
        self.remote.assert_not_called()

    def test_bad_inputs(self):
        for body in [dict(self.body,confirm="bad"),dict(self.body,password="x",confirm="x"),[self.body]]:
            response=self.c.post(ENDPOINT,json=body)
            self.assertIn(response.status_code,(400,422))
            self.assertNotIn(SECRET,response.text)
        self.remote.assert_not_called()

    def test_no_credentials_in_ssh_command(self):
        with patch("infra.site_deploy.guest",return_value={"reset":self.vm}) as guest:
            pool_agent.console_reset(dict(id=self.vm,ip="172.24.4.30",hash=HASH))
            self.assertNotIn(HASH,guest.call_args.args[1])
            self.assertEqual(guest.call_args.args[2]["hash"],HASH)
            with self.assertRaises(ValueError):
                pool_agent.console_reset(dict(id=self.vm,ip="127.0.0.1",hash=HASH))
            guest.assert_called_once()

    def test_diagnostic(self):
        self.remote.side_effect=lambda request:{"checked":request["id"]}
        result=self.c.post(self.url,json={"mode":"check"})
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.remote.call_args.args[0],dict(op="console_check",id=self.vm,ip="172.24.4.30",fingerprint="A"*43))
        self.assertFalse(self.dir.exists())

    def test_check_error(self):
        with patch("infra.site_deploy.guest",side_effect=ValueError("SSH host key differs from Nova.")):
            with self.assertRaisesRegex(ValueError,"fingerprint differs"):
                pool_agent.console_reset(dict(id=self.vm,ip="172.24.4.30",op="console_check"))

    def test_guest_checks(self):
        import io, contextlib
        for case in ["success","identity","boot","ssh","policy","password","verify","sudo","check","fallback"]:
            calls=[]
            def run(args,**kwargs):
                calls.append((args,kwargs.get("input")))
                tool=args[2].split("/")[-1]
                if tool=="cat":
                    if case=="fallback" and "cloud" in args[3]:
                        return Obj(returncode=1,stdout="")
                    return Obj(returncode=0,stdout=str(uuid4()) if case=="identity" else self.vm)
                if tool=="passwd":
                    changed=any("chpasswd" in cmd[2] for cmd,_ in calls)
                    return Obj(returncode=0,stdout="ubuntu P ready" if changed and case!="verify" else "ubuntu L locked")
                if tool=="sshd":
                    policy="yes" if case=="ssh" else "no"
                    return Obj(returncode=int(case=="policy"),stdout="passwordauthentication "+policy+"\nkbdinteractiveauthentication no")
                return Obj(returncode=int((tool,case) in [("test","boot"),("true","sudo"),("chpasswd","password")]),stdout="")
            out=io.StringIO()
            request=dict(id=self.vm,check=case=="check")
            if not request["check"]:
                request["hash"]=HASH
            with patch("sys.stdin",io.StringIO(json.dumps(request))), patch("subprocess.run",side_effect=run), \
                 patch.object(Path,"read_text",return_value="ID=ubuntu"), \
                 patch.dict("os.environ",SSH_CONNECTION="172.24.4.1 5678 10.42.0.4 22"),contextlib.redirect_stdout(out):
                try:
                    exec(pool_agent.RESET_CONSOLE,{})
                except SystemExit:
                    pass
            expected={"reset":self.vm} if case in ("success","fallback") else {"checked":self.vm} if case=="check" else {"reason":case}
            self.assertEqual(json.loads(out.getvalue()),expected)
            changes=case in ("success","fallback","password","verify")
            self.assertEqual([s for cmd,s in calls if "chpasswd" in cmd[2]],["ubuntu:"+HASH+"\n"] if changes else [])

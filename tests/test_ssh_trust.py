import base64
import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from backend import ssh_trust as t, main, controls, pools
from backend.history import Store


class Trust(unittest.TestCase):
    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))/"lab.db"
        self.store=Store(self.path)
        self.enterContext(patch.object(t,"Store",return_value=self.store))
        self.conn=self.enterContext(patch.object(controls,"get_controller")).return_value
        self.conn.session.get_project_id.return_value="project"
        self.vm=SimpleNamespace(id=str(uuid4()),name="web2",project_id="project",status="ACTIVE",
             key_name="cloudpilot-key",addresses={"private":[{"OS-EXT-IPS:type":"floating",
             "addr":"172.24.4.228","version":4}]})
        self.conn.compute.get_server.return_value=self.vm
        self.console=self.conn.compute.get_server_console_output
        blob=b"\0\0\0\x0bssh-ed25519\0\0\0\x20"+bytes(32)
        self.public=base64.b64encode(blob).decode()
        self.fp=base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        self.log=("-----BEGIN SSH HOST KEY FINGERPRINTS-----\n256 SHA256:"+self.fp+
            " root@web2 (ED25519)\n-----END SSH HOST KEY FINGERPRINTS-----\n"+
            "-----BEGIN SSH HOST KEY KEYS-----\nssh-ed25519 "+self.public+
            " root@web2\n-----END SSH HOST KEY KEYS-----")
        self.console.return_value={"output":self.log}
        self.enterContext(patch.object(t.guard,"settings",return_value=({},True)))
        self.enterContext(patch.object(t.auth,"_sessions",{"ok":float("inf")}))
        self.client=TestClient(main.app,base_url=t.auth.ORIGIN,client=("127.0.0.1",1001),
          headers={"Origin":t.auth.ORIGIN,"X-CloudPilot":"dashboard","X-Control-Mode":"live"})
        self.addCleanup(self.client.close)
        self.client.cookies.set(t.auth.COOKIE,"ok")
        self.url="/api/openstack/servers/"+self.vm.id+"/ssh-trust"

    def test_discovery_restart_and_new_ip(self):
        t.discover([self.vm.id],self.store)
        self.vm.addresses["private"][0]["addr"]="172.24.4.5"
        self.console.side_effect=TimeoutError
        self.assertEqual(t.resolve(self.conn,self.vm,Store(self.path)),dict(sha256=self.fp,public=self.public))
        self.assertIsNone(t.pin("other",self.vm.id))
        self.assertIsNone(t.pin("project",str(uuid4())))

    def test_changed_key(self):
        t.required(self.conn,self.vm)
        self.console.return_value={"output":self.log.replace(self.fp,"A"*43)}
        with self.assertRaises(HTTPException):
            t.required(self.conn,self.vm)
        self.assertEqual(t.digest(t.pin("project",self.vm.id)),self.fp)

    def test_manual(self):
        self.console.return_value={"output":"no host keys"}
        self.assertTrue(self.client.post(self.url,json={}).json()["pending"])
        data={"fingerprint":"SHA256:"+self.fp}
        with patch.object(pools,"remote",return_value={"checked":"wrong"}) as r:
            self.assertEqual(self.client.post(self.url,json=data).status_code,409)
            self.assertIsNone(t.pin("project",self.vm.id))
            r.return_value={"checked":self.vm.id}
            self.assertTrue(self.client.post(self.url,json=data).json()["checked"])
            self.assertEqual(t.required(self.conn,self.vm),self.fp)
            self.assertEqual(r.call_args.args[0]["fingerprint"],self.fp)
            self.assertEqual(self.client.post(self.url,json={"fingerprint":"SHA256:"+"A"*43}).status_code,409)

    def test_scope(self):
        self.vm.project_id="foreign"
        self.assertEqual(self.client.post(self.url,json={}).status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(self.url,json={}).status_code,401)
        self.console.assert_not_called()

    def test_unrelated_fingerprint(self):
        self.console.return_value={"output":"256 SHA256:"+self.fp+" other (ED25519)"}
        with self.assertRaises(HTTPException):
            t.required(self.conn,self.vm)

    def test_atomic(self):
        def attempt(fp):
            try:
                return t.pin("project",self.vm.id,fp)
            except HTTPException:
                return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(attempt,[self.fp,"B"*43]))
        self.assertEqual(results.count(None),1)
        self.assertIn(t.pin("project",self.vm.id),results)

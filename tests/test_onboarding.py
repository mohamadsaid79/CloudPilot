import unittest
import tempfile
from pathlib import Path
from backend.history import Store
from types import SimpleNamespace as Obj
from unittest.mock import patch
from uuid import UUID
from fastapi import HTTPException
from fastapi.testclient import TestClient
from backend import onboarding as ob, main

A,B,C,SG,NET,IMAGE = (str(UUID(int=i)) for i in range(1,7))
REV="a"*64
IP="172.24.4.30"


def addr(ip):
    return {"private":[{"version":4,"OS-EXT-IPS:type":"floating","addr":ip}]}


class Enrollment(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("backend.console_password.DIRECTORY")).exists.return_value = False
        def mock(obj, name, **kw):
            return self.enterContext(patch.object(obj,name,**kw))
        self.cfg=mock(ob.pools,"enabled",return_value=True)
        mock(ob.guard,"settings",return_value=({},True))
        self.conn=mock(ob.instances.controls,"get_controller").return_value
        self.conn.session.get_project_id.return_value="demo"
        self.net=self.conn.network
        self.nova=self.conn.compute
        store=Store(Path(self.enterContext(tempfile.TemporaryDirectory()))/"pins.db")
        self.enterContext(patch("backend.ssh_trust.Store",return_value=store))
        self.nova.get_server_console_output.return_value={"output":
            "-----BEGIN SSH HOST KEY FINGERPRINTS-----\n256 SHA256:"+"A"*43+
            " root@host (ED25519)\n-----END SSH HOST KEY FINGERPRINTS-----"}
        self.target=Obj(id=C,name="web3",addresses={},project_id="demo",status="ACTIVE",key_name=ob.KEY)
        self.nova.get_server.return_value=self.target
        self.members=[dict(id="web-01",ip="172.24.4.127",port=8001,weight=2,drain=False),
                      dict(id="web-02",ip="172.24.4.18",port=8001,weight=1,drain=False)]
        self.inventory=[Obj(id=k,name=k,addresses=addr(m["ip"]),status="ACTIVE",project_id="demo")
                        for k,m in zip([A,B],self.members)]+[self.target]
        self.nova.servers.return_value=self.inventory
        self.net.ports.return_value=[Obj(id="port",project_id="demo",device_id=C,device_owner="compute:nova",
                                         fixed_ips=[dict(ip_address="10.42.0.8")],security_group_ids=[],is_port_security_enabled=True)]
        self.net.ips.return_value=[]
        self.net.networks.return_value=[Obj(id="public",is_router_external=True,status="ACTIVE"),
                                        Obj(id=NET,name="private",is_router_external=False,status="ACTIVE",subnet_ids=["s"])]
        self.net.subnets.return_value=[Obj(cidr="172.24.4.0/24")]
        self.net.security_groups.return_value=[Obj(id=SG,name="cloudpilot-web",project_id="demo")]
        self.net.security_group_rules.return_value=[Obj(direction="ingress",protocol="tcp",
            port_range_min=p,port_range_max=p,remote_ip_prefix="172.24.4.1/32") for p in (8001,22)]
        def create_ip(**kw):
            self.target.addresses=addr(IP)
            return Obj(port_id="port",floating_ip_address=IP,project_id="demo")
        self.net.create_ip.side_effect=create_ip
        self.group=dict(id="original",company="CloudPilot",name="Original",path="/health",port=9000,
                        algorithm="roundrobin",members=self.members,host="192.168.56.10")
        self.data=dict(revision=REV,deploy_version=1,original=self.group,groups=[])
        self.ops=[]
        def agent(req):
            self.ops.append(req)
            return {"read":self.data,"preview":dict(plan="b"*64,deploy=[IP]),
                    "apply":dict(deployed={"files":4})}[req["op"]]
        self.agent=mock(ob.pools,"remote",side_effect=agent)
        self.body=ob.Join(server=C,group="original",revision=REV)
        self.job={}

    def test_join(self):
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"done",self.job)
        self.net.create_ip.assert_called_once_with(floating_network_id="public",port_id="port",fixed_ip_address="10.42.0.8")
        self.nova.add_security_group_to_server.assert_called_once_with(C,"cloudpilot-web")
        self.assertEqual([r["op"] for r in self.ops if r["op"]!="read"][-2:],["preview","apply"])
        req=self.ops[-1]
        self.assertEqual([m["id"] for m in req["group"]["members"]],[A,B,C])
        self.assertEqual(req["group"]["members"][0]["weight"],2)
        self.assertTrue(req["deploy"])
        self.assertEqual(req["fingerprints"],{k:"A"*43 for k in (A,B,C)})

    def test_missing_source_key(self):
        self.nova.get_server_console_output.return_value={"output":""}
        ob.run(self.job,self.body)
        self.assertIn("SSH identity pending",self.job["message"])
        self.assertFalse(any(r["op"]=="apply" for r in self.ops))

    def test_target_still_booting(self):
        ready=self.nova.get_server_console_output.return_value
        self.nova.get_server_console_output.side_effect=[ready,ready,{"output":""},ready,ready,ready]
        with patch.object(ob.time,"sleep") as delay:
            ob.run(self.job,self.body)
        delay.assert_called_once_with(15)
        self.assertEqual(self.job["status"],"done")
        self.net.create_ip.assert_called_once()

    def test_create(self):
        self.inventory.pop()
        self.nova.create_server.side_effect=lambda **kw:self.inventory.append(self.target) or self.target
        self.nova.keypairs.return_value=[Obj(name=ob.KEY)]
        self.nova.flavors.return_value=[Obj(name="ds512M",id="1",ram=512,disk=5,vcpus=1,is_disabled=False)]
        self.conn.image.images.return_value=[Obj(name="ubuntu",id=IMAGE,status="active",min_ram=0,min_disk=1)]
        ob.run(self.job,ob.Join(group="original",revision=REV,create=dict(name="web3",flavor="1",network=NET,image=IMAGE)))
        self.assertEqual(self.job["status"],"done",self.job)
        self.assertEqual(self.nova.create_server.call_args.kwargs["key_name"],ob.KEY)
        self.assertTrue(self.nova.create_server.call_args.kwargs["config_drive"])

    def test_existing_address(self):
        self.net.ips.return_value=[self.net.create_ip.side_effect()]
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"done")
        self.net.create_ip.assert_not_called()

    def test_ip_only(self):
        ob.run(self.job,ob.Join(server=C,revision=REV))
        self.assertEqual(self.job["status"],"done")
        self.assertTrue(all(r["op"]=="read" for r in self.ops))

    def test_ssh_not_ready(self):
        before=self.agent.side_effect
        def delayed(req):
            if req["op"]=="apply" and not hasattr(self,"waited"):
                self.waited=True
                raise HTTPException(409,"SSH host key unavailable")
            return before(req)
        self.agent.side_effect=delayed
        with patch.object(ob.time,"sleep") as delay:
            ob.run(self.job,self.body)
        delay.assert_called_once_with(15)
        self.assertEqual(self.job["status"],"done")
        self.net.create_ip.assert_called_once()

    def test_wrong_key(self):
        self.target.key_name=None
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"failed")
        self.net.create_ip.assert_not_called()

    def test_stale(self):
        self.data["revision"]="c"*64
        ob.run(self.job,self.body)
        self.net.create_ip.assert_not_called()
        self.assertEqual(self.job["status"],"failed")

    def test_foreign_vm(self):
        self.target.project_id="other"
        ob.run(self.job,self.body)
        self.net.create_ip.assert_not_called()
        self.assertEqual(self.job["status"],"failed")

    def test_blocked_port(self):
        self.net.security_group_rules.return_value=[]
        ob.run(self.job,self.body)
        self.net.create_ip.assert_not_called()
        self.assertEqual(self.job["status"],"failed")

    def test_revision_changed_during_build(self):
        self.agent.side_effect=[self.data,dict(self.data,revision="f"*64)]
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"failed")
        self.net.create_ip.assert_not_called()

    def test_bad_target_preview(self):
        before=self.agent.side_effect
        self.agent.side_effect=lambda req: {"plan":"f"*64,"deploy":["172.24.4.18"]} if req["op"]=="preview" else before(req)
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"failed")
        self.assertNotIn("apply",[r["op"] for r in self.ops])

    def test_no_source(self):
        self.group["members"][0]["drain"]=self.group["members"][1]["drain"]=True
        ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"failed")
        self.net.create_ip.assert_not_called()

    def test_auth(self):
        with patch.object(ob.auth,"_sessions",{"lab":float("inf")}):
            c=TestClient(main.app,base_url=ob.auth.ORIGIN,client=("127.0.0.1",1234),
                         headers={"origin":ob.auth.ORIGIN,"x-cloudpilot":"dashboard"})
            def submit():
                return c.post("/api/onboarding",json=self.body.model_dump(mode="json")).status_code
            self.assertEqual(submit(),401)
            c.cookies.set(ob.auth.COOKIE,"lab")
            self.assertEqual(submit(),403)
            c.headers["x-control-mode"]="live"
            self.cfg.return_value=False
            self.assertEqual(submit(),403)
            self.net.create_ip.assert_not_called()

    def test_retry_read_without_creating_another_vm(self):
        self.nova.get_server.side_effect=[TimeoutError(),self.target,self.target]
        with patch.object(ob.time,"sleep"):
            ob.run(self.job,self.body)
        self.assertEqual(self.job["status"],"done",self.job)
        self.net.create_ip.assert_called_once()
        self.nova.create_server.assert_not_called()

    def test_unknown_apply_is_not_replayed(self):
        before=self.agent.side_effect
        def uncertain(req):
            if req["op"]=="apply":
                raise HTTPException(503,"SSH agent unavailable")
            return before(req)
        self.agent.side_effect=uncertain
        with patch.object(ob.time,"sleep") as pause:
            ob.run(self.job,self.body)
        pause.assert_not_called()
        self.assertEqual(self.job["status"],"failed")
        self.net.create_ip.assert_called_once()

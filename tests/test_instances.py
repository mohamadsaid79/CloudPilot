"""No credentials or cloud resources needed for these tests."""
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from backend.main import app
from backend import instances as mod, dashboard_session as auth

A, B, C, IMAGE, NET = (str(UUID(int=i)) for i in range(1, 6))
URL = "/api/openstack/servers"
HEADERS = {"Origin": auth.ORIGIN, "X-CloudPilot": "dashboard", "X-Control-Mode": "live"}


class Instances(unittest.TestCase):
    def setUp(self):
        self.agent = self.enterContext(patch("backend.pools.remote",return_value={"original":{"members":[dict(id="other",ip="172.24.4.88")]}, "groups":[]}))
        self.enterContext(patch("backend.console_password.DIRECTORY")).exists.return_value = False
        self.enterContext(patch.object(mod.guarded_controls, "_deleting", {}))
        self.enterContext(patch.object(auth, "_sessions", {"lab": float("inf")}))
        self.mode = self.enterContext(patch.object(mod.guarded_controls, "settings",
            return_value=({A:"web-01", B:"web-02"}, True)))
        self.client = TestClient(app, base_url=auth.ORIGIN, client=("127.0.0.1", 5000), headers=HEADERS)
        self.client.cookies.set(auth.COOKIE, "lab")
        conn = self.enterContext(patch.object(mod.controls, "get_controller")).return_value
        self.conn = conn
        conn.session.get_project_id.return_value = "demo"
        self.nova = conn.compute
        self.vms = {key:Obj(id=key, name=f"cloudpilot-web-0{i}", status="ACTIVE", task_state=None,
            project_id="demo", attached_volumes=[], metadata={}) for i,key in enumerate((A,B),1)}
        self.nova.servers.side_effect = lambda **kw:list(self.vms.values())
        self.nova.get_server.side_effect = self.vms.__getitem__
        self.nova.create_server.return_value = Obj(id=C)
        conn.image.images.return_value = [Obj(id=IMAGE, name="cirros", status="active", min_ram=0, min_disk=1)]
        conn.network.networks.return_value = [Obj(id=NET, name="private", is_router_external=False,
                                                subnet_ids=["a"], status="ACTIVE")]
        self.nova.flavors.return_value = [Obj(id="84", name="m1.micro", ram=256, disk=1, vcpus=1, is_disabled=False)]
        self.nova.keypairs.return_value = [Obj(name="cloudpilot-key")]
        self.body = dict(name="lab-test-01", image=IMAGE, network=NET, flavor="84", key="cloudpilot-key")

    def delete(self, key, confirm_id=None):
        return self.client.request("DELETE", URL+"/"+key, json={"confirm_id":confirm_id or key})

    def test_both_configured_servers_can_be_removed(self):
        for key in (A,B):
            self.assertEqual(self.delete(key).status_code, 202)
            self.nova.delete_server.assert_called_with(key, ignore_missing=False, force=False)
            self.assertEqual(self.delete(key).status_code, 409)
            del self.vms[key]
        self.assertEqual(self.nova.delete_server.call_count, 2)

    def test_unauthorized(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/instances.js").status_code, 200)
        self.assertEqual(self.client.get("/api/openstack/managed-instances").status_code, 401)
        self.assertEqual(self.delete(A).status_code, 401)
        self.assertEqual(self.client.post(URL, json=self.body).status_code, 401)
        self.nova.delete_server.assert_not_called()

    def test_identity_checks(self):
        self.assertEqual(self.delete(A, B).status_code, 409)
        self.vms[A].id = C
        self.assertEqual(self.delete(A).status_code, 403)
        self.vms[B].project_id = "another"
        self.assertEqual(self.delete(B).status_code, 403)
        self.nova.delete_server.assert_not_called()

    def test_volume_and_task(self):
        self.vms[A].attached_volumes = ["disk"]
        self.vms[B].task_state = "rebooting"
        for key in (A,B):
            self.assertEqual(self.delete(key).status_code, 409)
        self.nova.delete_server.assert_not_called()

    def test_preview(self):
        self.mode.return_value = ({A:"web-01",B:"web-02"},False)
        self.assertEqual(self.client.post(URL, json=self.body).status_code, 200)
        self.assertEqual(self.delete(A).status_code, 200)
        self.nova.create_server.assert_not_called()
        self.nova.delete_server.assert_not_called()

    def test_create_then_delete(self):
        self.assertEqual(self.client.post(URL, json=self.body).status_code, 202)
        args = self.nova.create_server.call_args.kwargs
        self.assertEqual(args["networks"], [{"uuid":NET}])
        self.assertEqual(args["flavor_id"], "84")
        self.vms[C] = Obj(id=C, name=self.body["name"], project_id="demo", task_state=None,
                          status="ACTIVE", metadata={}, attached_volumes=[])
        self.vms[C].name = "Renamed"
        self.assertEqual(self.delete(C).status_code, 202)

    def test_external_same_name(self):
        self.vms[C] = Obj(id=C, name=self.vms[A].name, project_id="demo", status="SHUTOFF", attached_volumes=[])
        self.assertEqual(self.delete(C).status_code, 202)
        self.nova.delete_server.assert_called_once_with(C, ignore_missing=False, force=False)

    def test_custom_name(self):
        self.body["name"] = "QA رقم 3"
        self.assertEqual(self.client.post(URL, json=self.body).status_code, 202)
        self.assertEqual(self.nova.create_server.call_args.kwargs["name"], self.body["name"])
        self.vms[C] = Obj(id=C, name=self.body["name"], project_id="demo", status="ERROR", attached_volumes=[])
        self.assertEqual(self.delete(C).status_code, 202)

    def test_duplicate_and_invalid_choices(self):
        self.vms[A].name = "lab-test-01"
        self.assertEqual(self.client.post(URL, json=self.body).status_code, 409)
        self.assertEqual(self.client.post(URL, json=dict(self.body,name="another",flavor="wrong")).status_code,422)
        self.conn.network.networks.return_value[0].is_router_external=True
        self.assertEqual(self.client.post(URL, json=dict(self.body,name="another")).status_code,422)
        self.nova.create_server.assert_not_called()

    def test_managed_member_cannot_be_deleted(self):
        self.agent.return_value["groups"]=[dict(port=9231,members=[dict(id=A, ip="172.24.4.2")])]
        self.assertEqual(self.delete(A).status_code,409)
        self.nova.delete_server.assert_not_called()

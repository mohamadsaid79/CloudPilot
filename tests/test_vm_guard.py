"""No OpenStack calls or real .env reads."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend import guarded_controls as guard

A, B = str(UUID(int=1)), str(UUID(int=2))
ORIGIN = "http://127.0.0.1:8080"


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.group = dict(id="original",port=9000,members=[
            dict(id=f"web-{n:02}", uuid=k, drain=False, ip=str(n)) for n,k in enumerate([A,B],1)])
        self.data = dict(original=self.group,groups=[])
        self.agent=self.enterContext(patch("backend.pools.remote", return_value=self.data))
        app = FastAPI()
        app.include_router(guard.router)
        app.dependency_overrides[guard.verify_admin] = lambda: True
        self.client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 4321))
        self.env = {}
        self.conn = Mock()
        self.conn.session.get_project_id.return_value = "demo"
        self.vms = {k: SimpleNamespace(id=k, project_id="demo", name=f"cloudpilot-web-0{i}", status="ACTIVE")
                    for i, k in enumerate([A, B], 1)}
        self.conn.compute.get_server.side_effect = self.vms.__getitem__
        self.rows = {n: {"status": "UP", "downs": 0} for n in ("web-01", "web-02")}
        self.enterContext(patch.object(guard, "_pending", None))
        self.enterContext(patch.object(guard, "dotenv_values", return_value=self.env))
        self.enterContext(patch.object(guard.controls, "get_controller", return_value=self.conn))
        self.health = self.enterContext(patch.object(guard, "health", return_value=self.rows))

    def post(self, key=B, action="stop", live=True, origin=ORIGIN):
        return self.client.post(f"/api/openstack/servers/{key}/{action}",
            headers={"Origin": origin, "X-Control-Mode": "live" if live else "preview"})

    def test_preview_default_and_explicit(self):
        self.assertEqual(self.post().json()["mode"], "preview")
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        self.assertEqual(self.post(live=False).json()["mode"], "preview")
        self.conn.compute.stop_server.assert_not_called()

    def test_denied_targets(self):
        self.assertEqual(self.post(origin="http://example.org").status_code, 403)
        self.assertEqual(self.post(action="delete").status_code, 422)
        self.conn.compute.get_server.assert_not_called()

    def test_mapping(self):
        self.vms[B].name = "other"
        self.assertEqual(self.post().status_code, 200)
        self.health.assert_called_once()
        self.agent.side_effect = guard.HTTPException(503, "Agent unavailable")
        self.assertEqual(self.post().status_code, 503)

    def test_unhealthy_peer(self):
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        self.rows["web-01"]["status"] = "DOWN"
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.post(action="reboot").status_code, 409)
        self.conn.compute.stop_server.assert_not_called()
        self.conn.compute.reboot_server.assert_not_called()

    def test_missing_feed(self):
        self.rows.clear()
        self.assertEqual(self.post().status_code, 503)

    def test_busy(self):
        with guard._lock:
            self.assertEqual(self.post().status_code, 409)

    def test_stale_up_after_stop(self):
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        self.assertEqual(self.post().status_code, 202)
        self.assertEqual(self.post(A).status_code, 409)
        self.conn.compute.stop_server.assert_called_once()
        self.rows["web-02"]["downs"] += 1
        self.assertEqual(self.post(A, "reboot").status_code, 202)
        self.conn.compute.reboot_server.assert_called_once()

    def test_start_without_stats(self):
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        self.vms[B].status = "SHUTOFF"
        self.assertEqual(self.post(action="start").status_code, 202)
        self.health.assert_not_called()
        self.conn.compute.start_server.assert_called_once()

    def test_external_vm_power_by_id(self):
        key = str(UUID(int=3))
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        vm = self.vms[key] = SimpleNamespace(id=key, project_id="demo", name="lab-test-01", status="ACTIVE")
        self.assertEqual(self.post(key).status_code, 202)
        self.conn.compute.stop_server.assert_called_once_with(vm)
        vm.name = self.vms[A].name
        vm.status = "SHUTOFF"
        self.assertEqual(self.post(key, "start").status_code, 202)
        self.conn.compute.start_server.assert_called_once_with(vm)
        vm.status = "ACTIVE"
        self.assertEqual(self.post(key, "reboot").status_code, 202)
        self.conn.compute.reboot_server.assert_called_once()
        self.health.assert_not_called()

    def test_no_pair(self):
        self.group["members"]=[dict(id="unrelated",ip="172.24.4.12")]
        self.assertEqual(self.post().status_code, 200)
        self.health.assert_not_called()

    def test_scope_lock_and_task(self):
        self.env["CLOUDPILOT_CONTROL_MODE"] = "live"
        vm = self.vms[B]
        for project in (None, "foreign"):
            vm.project_id = project
            for action in ("stop", "start", "reboot"):
                self.assertEqual(self.post(B, action).status_code, 403)
        vm.project_id = "demo"
        vm.is_locked = True
        self.assertEqual(self.post().status_code, 409)
        vm.is_locked = False
        vm.task_state = "rebooting"
        self.assertEqual(self.post().status_code, 409)
        self.conn.session.get_project_id.return_value = None
        self.assertEqual(self.post().status_code, 403)
        self.conn.compute.stop_server.assert_not_called()

    def test_managed_listener_can_veto_even_with_healthy_primary(self):
        gid = str(UUID(int=42))
        members = [dict(id=k,ip=str(i),drain=False) for i,k in enumerate([A,B])]
        self.data["groups"] = [dict(id=gid,port=9212,members=members)]
        px = "cp_" + gid.replace("-", "")
        rows = [dict(pxname=px+("_in" if k=="FRONTEND" else ""),svname=k,status="UP",
                     scur="0",hrsp_2xx="1",hrsp_3xx="0",hrsp_4xx="0",hrsp_5xx="0")
                for k in ("FRONTEND","BACKEND",A,B)]
        self.env["CLOUDPILOT_CONTROL_MODE"]="live"
        with patch("backend.pools.stats",return_value=rows):
            for state in ["DOWN","DRAIN","UP 1/2","MAINT"]:
                rows[2]["status"]=state
                self.assertEqual(self.post().status_code,409)
            rows[2]["status"]="UP"
            members[0]["drain"]=True
            self.assertEqual(self.post(action="reboot").status_code,409)
            members[0]["drain"]=False
            self.conn.compute.stop_server.assert_not_called()
            self.assertEqual(self.post().status_code,202)
            self.group["members"]=[dict(id="unrelated",ip="172.24.4.12")]
            self.assertEqual(self.post(A).status_code,409)
            rows.pop()
            self.assertEqual(self.post(A).status_code,503)

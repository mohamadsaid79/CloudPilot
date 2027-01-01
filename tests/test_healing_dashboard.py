"""Dashboard enrollment uses only local config and mocked Nova; no live VM actions."""
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, mock
from uuid import uuid4

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI

from backend import controls, dashboard_session as gate, guarded_controls as guard
from backend import healing_dashboard as hd, self_healing as sh


class EnrollmentTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.env = Path(folder) / ".env"
        self.env.write_text("CLOUDPILOT_ADMIN_TOKEN=secret-token-xxxxxxxxxxxxxxxxxxxxxxxxxxxx\nCLOUDPILOT_CONTROL_MODE=live\nOTHER_SETTING=unchanged\n")
        self.enterContext(mock.patch.object(controls, "ENV_FILE", self.env))
        self.enterContext(mock.patch.object(gate, "config", side_effect=lambda: dotenv_values(self.env, encoding="utf-8-sig", interpolate=False)))
        self.enterContext(mock.patch.object(gate, "_sessions", {}))
        self.enterContext(mock.patch.object(gate, "_failures", deque()))
        self.enterContext(mock.patch.object(sh, "scope_changed_at", 0.0))
        self.id = str(uuid4())
        self.name = "Juniper's Coffee \\ House ☕"
        self.vm = SimpleNamespace(id=self.id, name=self.name, status="ACTIVE")
        self.conn = self.enterContext(mock.patch.object(controls, "get_controller"))
        self.project = self.enterContext(mock.patch.object(guard, "project_id", return_value=sh.PROJECT))
        self.server = self.enterContext(mock.patch.object(guard, "server", return_value=self.vm))
        self.start = self.enterContext(mock.patch.object(controls, "start_server"))
        self.stop = self.enterContext(mock.patch.object(controls, "stop_server"))
        self.pause = self.enterContext(mock.patch.object(sh, "PAUSE", mock.Mock(exists=mock.Mock(return_value=False))))
        app = FastAPI()
        app.add_middleware(gate.DashboardGate)
        app.include_router(gate.router)
        app.include_router(hd.router)
        self.state = app.state
        self.state.history = deque([{"state":"connected", "servers":[{"id":self.id,"name":self.name,"status":"ACTIVE"}]}])
        self.state.version = 1
        self.state.updated = sh.time.monotonic()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)), base_url=gate.ORIGIN)
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {"Origin": gate.ORIGIN, "X-CloudPilot":"dashboard"}

    async def login(self):
        r = await self.client.post("/api/session/login", json={"token":gate.config()["CLOUDPILOT_ADMIN_TOKEN"]}, headers=self.headers)
        self.assertEqual(r.status_code, 200)

    async def change(self, action="enroll", name=None):
        return await self.client.post("/api/self-healing/"+self.id, json={"action":action,"name":name or self.name}, headers=self.headers)

    async def test_requires_session_and_origin(self):
        self.assertEqual((await self.client.get("/api/self-healing")).status_code, 401)
        self.assertEqual((await self.change()).status_code, 401)
        await self.login()
        r = await self.client.post("/api/self-healing/"+self.id, json={"action":"enroll","name":self.name})
        self.assertEqual(r.status_code, 403)
        self.conn.assert_not_called()

    async def test_enroll_preserves_defaults_roundtrips_and_removes_without_nova(self):
        await self.login()
        self.assertEqual((await self.client.get("/api/self-healing")).json()["targets"], sh.DEFAULT_TARGETS)
        r = await self.change()
        self.assertEqual(r.status_code, 200, r.text)
        expected = {**sh.DEFAULT_TARGETS,self.id:self.name}
        self.assertEqual(sh.configured_targets(), expected)
        self.assertEqual(gate.config()["OTHER_SETTING"], "unchanged")
        self.assertGreater(sh.scope_changed_at, 0)
        self.assertEqual((await self.change()).status_code, 409)
        self.state.updated -= 100
        status = (await self.client.get("/api/self-healing")).json()
        self.assertFalse(status["inventory_fresh"])
        self.assertEqual(status["servers"], [])
        self.assertEqual(status["targets"], expected)
        self.conn.reset_mock()
        self.assertEqual((await self.change("remove")).status_code, 200)
        self.assertEqual(sh.configured_targets(), sh.DEFAULT_TARGETS)
        self.conn.assert_not_called()
        self.start.assert_not_called()
        self.stop.assert_not_called()

    async def test_rejects_wrong_project_inactive_identity_and_disabled_control(self):
        await self.login()
        self.project.return_value = "another-project"
        self.assertEqual((await self.change()).status_code, 403)
        self.project.return_value = sh.PROJECT
        self.vm.status = "SHUTOFF"
        self.assertEqual((await self.change()).status_code, 409)
        self.vm.status = "ACTIVE"
        self.assertEqual((await self.change(name="Different")).status_code, 409)
        with mock.patch.object(guard,"settings",return_value=({},False)):
            self.assertEqual((await self.change()).status_code, 409)
        self.assertEqual(sh.configured_targets(), sh.DEFAULT_TARGETS)
        self.start.assert_not_called()

    async def test_empty_scope_survives_removing_last_vm_and_bad_configuration_fails_closed(self):
        await self.login()
        hd.save_targets(sh,{self.id:self.name})
        self.assertEqual((await self.change("remove")).status_code,200)
        self.assertEqual(sh.configured_targets(),{})
        with self.env.open("a") as stream:
            stream.write("CLOUDPILOT_SELF_HEAL_TARGETS=invalid\n")
        self.assertEqual((await self.change()).status_code,409)
        self.start.assert_not_called()

    async def test_old_worker_revision_cannot_auto_start(self):
        await self.login()
        old = sh.scope_changed_at
        self.assertEqual((await self.change()).status_code,200)
        self.conn.reset_mock()
        self.assertEqual(sh.attempt(mock.Mock(), self.id, self.name, old), "manual")
        self.conn.assert_not_called()
        self.start.assert_not_called()

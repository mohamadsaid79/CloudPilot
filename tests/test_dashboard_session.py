"""Exercise the dashboard's actual cookie scope and static asset gate."""
import re
import unittest
from collections import deque
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from backend import dashboard_session as gate


class DashboardStaticAssetsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Use the real middleware, auth router and on-disk frontend without
        # starting the Nova, Telegram or self-healing workers.
        app = FastAPI()
        app.add_middleware(gate.DashboardGate)
        app.include_router(gate.router)

        @app.get("/unlisted.js")
        async def unlisted():
            return {"private": True}

        app.mount("/", StaticFiles(directory=gate.ROOT / "frontend", html=True))
        self.token = "test-only-" + "x" * 32
        self.enterContext(patch.object(gate, "config", return_value={
            "CLOUDPILOT_ADMIN_TOKEN": self.token,
        }))
        self.enterContext(patch.object(gate, "_sessions", {}))
        self.enterContext(patch.object(gate, "_failures", deque()))
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url=gate.ORIGIN,
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_signed_in_dashboard_loads_scripts_without_api_cookie(self):
        response = await self.client.post(
            "/api/session/login", json={"token": self.token},
            headers={"Origin": gate.ORIGIN, "X-CloudPilot": "dashboard"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Path=/api", response.headers["set-cookie"])

        page = await self.client.get("/api/dashboard")
        self.assertEqual(page.status_code, 200)
        scripts = re.findall(r'<script[^>]+src="(/[^"]+)"', page.text)
        self.assertTrue(any(src.split("?")[0] == "/diagnostics.js" for src in scripts))
        for src in scripts:
            with self.subTest(src=src):
                request = self.client.build_request("GET", src)
                self.assertNotIn(gate.COOKIE, request.headers.get("cookie", ""))
                asset = await self.client.send(request)
                self.assertEqual(asset.status_code, 200)
                self.assertIn("javascript", asset.headers["content-type"])
                if src.split("?")[0] == "/diagnostics.js":
                    self.assertIn("function diagnoseInfrastructure", asset.text)

        self.assertEqual((await self.client.get("/api/session")).status_code, 200)
        self.assertEqual((await self.client.get("/unlisted.js")).status_code, 401)

    async def test_static_allowlist_does_not_bypass_auth_or_host_checks(self):
        self.assertEqual((await self.client.get("/api/session")).status_code, 401)
        page = await self.client.get("/api/dashboard")
        self.assertEqual(page.status_code, 303)
        self.assertEqual(page.headers["location"], "/login.html")
        self.assertEqual((await self.client.get("/unlisted.js")).status_code, 401)
        self.assertEqual((await self.client.get(
            "/diagnostics.js", headers={"Host": "unexpected.example"},
        )).status_code, 403)
        response = await self.client.post(
            "/api/session/login", json={"token": self.token},
            headers={"Origin": "http://unexpected.example", "X-CloudPilot": "dashboard"},
        )
        self.assertEqual(response.status_code, 403)

"""Regression tests for the OpenStack-only dashboard. No running cloud required."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import main


class DashboardTest(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_and_recovery_without_fallback(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(main, "Store", return_value=main.Store(Path(directory)/"test.sqlite3")))
        self.enterContext(patch.object(main.onboarding, "_store", None))
        vm = {"id": "one", "status": "ACTIVE", "name": "lab"}
        available = {"servers": [vm]}
        outage = HTTPException(503, "Nova inventory unavailable")
        rejected = HTTPException(502, "OpenStack rejected the application credential")
        missing = HTTPException(503, "OpenStack credentials not configured")
        results = [available, outage, rejected, missing, {"servers": []}, available]
        expected = ["connected", "disconnected", "unauthorized", "unconfigured",
                    "connected", "connected"]
        self.enterContext(patch.object(main.dashboard_session, "_sessions", {"login": float("inf")}))
        req = SimpleNamespace(app=main.app, cookies={main.dashboard_session.COOKIE:"login"})
        with patch.object(main.nova, "servers", side_effect=results), patch.object(main, "INTERVAL", 0.1):
            async with main.lifespan(main.app):
                frames = (await main.live(req)).body_iterator
                for index, state in enumerate(expected):
                    frame = await asyncio.wait_for(anext(frames), timeout=3)
                    window = json.loads(frame.split("data: ")[1])
                    self.assertEqual(len(window), index + 1)
                    row = window[-1]
                    self.assertEqual(row["source"], "openstack")
                    self.assertEqual(row["state"], state)
                    response = await main.status(req)
                    self.assertEqual(json.loads(response.body), row)
                    if state != "connected":
                        self.assertEqual(response.status_code, 503)
                        self.assertIsNone(row["servers"])
                        self.assertIsNone(row["latency_ms"])
                    else:
                        self.assertEqual(row["servers"], [] if index == 4 else [vm])
                await frames.aclose()

    def test_dashboard_uses_only_the_stream(self):
        client = TestClient(main.app, base_url=main.dashboard_session.ORIGIN, client=("127.0.0.1", 5000))
        script = client.get("/status.js").text
        self.assertIn('new EventSource("/api/live")', script)
        self.assertNotIn("127.0.0.1", script)
        self.assertNotIn("web-01", script)
        self.assertNotIn("All healthy", script)

"""Monitor checks with synthetic worker results; no OpenStack network calls."""
import asyncio
import gc
import os
import threading
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from backend import main, nova


def new_state():
    return SimpleNamespace(history=deque(maxlen=60), updated=0, version=0, frame="",
                           changed=asyncio.Condition(), store=Mock())


async def wait_version(state, version):
    async with state.changed:
        await asyncio.wait_for(state.changed.wait_for(lambda: state.version >= version), 4)


class MonitorTest(unittest.IsolatedAsyncioTestCase):
    async def exercise_late_result(self, first_error):
        state = new_state()
        release = threading.Event()
        calls = []
        contexts = []
        loop = asyncio.get_running_loop()
        old_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: contexts.append(context))

        def inventory():
            calls.append(len(calls))
            if len(calls) == 1:
                if not release.wait(4):
                    raise RuntimeError("test worker timed out")
                if first_error:
                    raise HTTPException(503, "Nova inventory unavailable")
                return {"servers": [{"id": "late-old"}]}
            return {"servers": [{"id": "fresh"}]}

        task = None
        try:
            with patch.object(main.nova, "servers", inventory), \
                 patch.object(main, "TIMEOUT", 0.02), patch.object(main, "INTERVAL", 0.01):
                task = asyncio.create_task(main.monitor(state))
                await wait_version(state, 1)
                self.assertEqual(state.history[-1]["state"], "disconnected")
                self.assertIsNone(state.history[-1]["servers"])
                await wait_version(state, 2)
                self.assertEqual(len(calls), 1, "do not queue a second request while blocked")
                self.assertEqual(state.history[-1]["state"], "disconnected")
                release.set()
                await wait_version(state, 3)
                self.assertEqual(state.history[-1]["state"], "connected")
                self.assertEqual(state.history[-1]["servers"], [{"id": "fresh"}])
                self.assertNotIn([{"id": "late-old"}], [r["servers"] for r in state.history])
        finally:
            release.set()
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            gc.collect()
            await asyncio.sleep(0)
            loop.set_exception_handler(old_handler)
        self.assertEqual(contexts, [], "no abandoned future or unhandled task exception")

    async def test_late_error_is_consumed_without_duplicate_requests(self):
        await self.exercise_late_result(True)

    async def test_late_success_does_not_restore_stale_inventory(self):
        await self.exercise_late_result(False)

    async def test_immediate_response_and_http_error_states(self):
        for response, expected in [
            ({"servers": [{"id": "fresh"}]}, "connected"),
            (HTTPException(502, "credential rejected"), "unauthorized"),
            (HTTPException(503, "OpenStack credentials not configured"), "unconfigured"),
            (HTTPException(503, "Nova inventory unavailable"), "disconnected"),
        ]:
            with self.subTest(expected=expected):
                state = new_state()
                args = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
                with patch.object(main.nova, "servers", **args):
                    task = asyncio.create_task(main.monitor(state))
                    try:
                        await wait_version(state, 1)
                        self.assertEqual(state.history[-1]["state"], expected)
                        if expected != "connected":
                            self.assertIsNone(state.history[-1]["servers"])
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


class SafeNovaLoggingTest(unittest.TestCase):
    def test_only_exception_class_and_status_are_logged_at_most_once_per_minute(self):
        class UpstreamFailure(Exception):
            http_status = 503

        env = {"OS_AUTH_URL": "http://test.invalid", "OS_APPLICATION_CREDENTIAL_ID": "private-id",
               "OS_APPLICATION_CREDENTIAL_SECRET": "private-secret"}
        with patch.dict(os.environ, env), patch.object(nova, "_worker", SimpleNamespace()), \
             patch.object(nova, "read_inventory", side_effect=UpstreamFailure("do not log private-secret")), \
             self.assertLogs("backend.nova", level="WARNING") as logs:
            for _ in range(2):
                with self.assertRaises(HTTPException) as raised:
                    nova.servers()
                self.assertEqual(raised.exception.status_code, 503)
                self.assertEqual(raised.exception.detail, "Nova inventory unavailable")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("UpstreamFailure", logs.output[0])
        self.assertIn("HTTP 503", logs.output[0])
        self.assertNotIn("private-secret", logs.output[0])
        self.assertNotIn("private-id", logs.output[0])

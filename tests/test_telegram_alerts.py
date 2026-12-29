import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import main, telegram_alerts as tg
from backend.history import Store

TOKEN = "123:"+"a"*36


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(path)/"test.sqlite3")
        self.bot = tg.Alerts(self.store)
        self.enterContext(patch.object(tg,"credentials",return_value=(TOKEN,True)))
        self.api = self.enterContext(patch.object(tg,"telegram"))
        self.current = {"pool":{"status":"UP"},"members":{"alias":{"status":"DOWN"}}}
        self.group = dict(company="Example",name="Shop",port=9201,path="/health",
                          members=[dict(id="alias",ip="172.24.4.18",drain=False)])
        traffic = SimpleNamespace(groups={"shop":self.group},
            report=lambda *_:dict(current=self.current,names={"alias":"server-A"}))
        self.state = SimpleNamespace(history=[],traffic=traffic)
        self.network = self.enterContext(patch("socket.socket.connect"))

    async def link(self,kind="private"):
        self.api.return_value = dict(username=tg.BOT,id=123)
        command = (await self.bot.action(tg.Action(action="pair",kind=kind)))["command"]
        chat = dict(type=kind,id=987654,title="Team")
        self.api.return_value = [dict(message=dict(text="wrong",chat=chat))]
        with self.assertRaises(HTTPException):
            await self.bot.action(tg.Action(action="find",kind=kind))
        self.api.return_value = [dict(message=dict(text=command,chat=chat))]
        for action in ("find","link","test","enable"):
            await self.bot.action(tg.Action(action=action,kind=kind))
        self.assertNotIn("987654",str(self.bot.status()))
        self.assertNotIn(TOKEN,str(self.store.load("telegram",{})))
        self.api.reset_mock()

    async def test_member_stays_down_after_restart(self):
        await self.link()
        for _ in range(2):
            self.bot=tg.Alerts(self.store)
            await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,1)
        self.assertIn("server-A",self.api.call_args.args[2]["text"])
        self.current["members"]["alias"]["status"]="UNKNOWN"
        await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,1)
        self.current["members"]["alias"]["status"]="UP"
        for _ in range(3):
            await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,2)
        self.assertIn("RECOVERED",self.api.call_args.args[2]["text"])

    async def test_pool_both_chats(self):
        await self.link()
        await self.link("group")
        self.group["members"][0]["drain"]=True
        self.current["pool"]["status"]="DOWN"
        await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,2)
        self.assertIn("Load balancer",self.api.call_args.args[2]["text"])
        await self.bot.action(tg.Action(action="disable",kind="group"))
        self.network.assert_not_called()
        self.current["pool"]["status"]="UP"
        await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,3)

    async def test_no_site_requests_or_false_recovery(self):
        await self.link()
        self.current["members"]["alias"]["status"]="UP"
        self.current["pool"]["status"]="DOWN"
        await self.bot.tick(self.state)
        snapshot=self.current
        self.current=None
        await self.bot.tick(self.state)
        self.current=snapshot
        self.current["pool"]["status"]="UNKNOWN"
        await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,1)
        self.current["pool"]["status"]="UP"
        await self.bot.tick(self.state)
        self.assertIn("RECOVERED",self.api.call_args.args[2]["text"])
        self.network.assert_not_called()

    async def test_legacy_probes_retired(self):
        await self.link()
        target=self.bot.data["targets"]["private"]
        target["down"]={"shop:endpoint":1,"shop:member":2}
        target["pending"]=[{"text":"🔴 DOWN\nHTTP from dashboard · Shop"}, {"text":"🔴 DOWN\nServer · server-A"}]
        self.bot.save()
        restored=tg.Alerts(self.store).data["targets"]["private"]
        self.assertEqual(restored["down"],{"shop:member":2})
        self.assertEqual(restored["pending"],target["pending"][1:])

    async def test_off_by_default(self):
        await self.bot.tick(self.state)
        self.network.assert_not_called()
        self.api.assert_not_called()

    async def test_expired_command(self):
        self.bot.challenge=dict(kind="private",expires=time.monotonic()-1)
        with self.assertRaises(HTTPException):
            await self.bot.action(tg.Action(action="find"))
        self.api.assert_not_called()

    async def test_session(self):
        c=TestClient(main.app,base_url=tg.auth.ORIGIN,client=("127.0.0.1",1234))
        url="/api/settings/telegram"
        self.assertEqual(c.get(url).status_code,401)
        self.assertEqual(c.post(url,json={"action":"pair"}).status_code,403)
        self.api.assert_not_called()

    async def test_timeout_never_replays_ambiguous_delivery(self):
        await self.link()
        self.api.side_effect=tg.DeliveryError("Timeout")
        await self.bot.tick(self.state)
        await self.bot.tick(self.state)
        self.assertEqual(self.api.call_count,1)
        self.assertEqual(self.bot.status()["log"][0]["result"],"Timeout")

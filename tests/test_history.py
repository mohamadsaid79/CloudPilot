import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from backend import onboarding, traffic
from backend.history import Store

ID = "12345678-1234-1234-1234-123456789012"


class Persistence(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "state.sqlite3"
        self.db = Store(self.path)
        self.enterContext(patch.object(onboarding, "_store", None))
        self.enterContext(patch.object(onboarding, "_jobs", {}))

    def test_resume_only_known_vm_and_reconcile_manual_deploy(self):
        job = dict(status="running",group="original",server=ID,revision="a"*64,
                   expires=time.time()+60,ip="172.24.4.5")
        self.db.save("deployments",[dict(job,id="1",safe=True),dict(job,id="2",safe=False)])
        with patch.object(onboarding.pools,"enabled",return_value=True), patch.object(onboarding.threading,"Thread") as thread:
            onboarding.restore(Store(self.path))
            thread.assert_called_once()
            self.assertIsNone(thread.call_args.kwargs["args"][1].create)
            self.assertEqual(onboarding.jobs()[0]["status"],"interrupted")
        member=SimpleNamespace(id=ID,drain=False,ip=job["ip"])
        onboarding.reconcile(SimpleNamespace(id="original",port=9000,members=[member]))
        self.assertEqual(Store(self.path).load("deployments",[])[1]["status"],"done")

    def test_per_group_counters_names_and_restart(self):
        listeners = traffic.Listeners(self.db)
        group=dict(id=ID,port=9204,company="Lab",name="Test",members=[dict(id=ID,ip="172.24.4.6")])
        listeners.configure(dict(host="192.168.56.10",groups=[group],original=dict(group,id="original",port=9000)))
        px="cp_"+ID.replace("-","")
        rows=[dict(pxname=px+("_in" if k=="FRONTEND" else ""),svname=k,
                   status="DOWN" if k==ID else "UP",scur=0,hrsp_2xx=12,hrsp_3xx=1,hrsp_4xx=0,hrsp_5xx=1)
              for k in ("FRONTEND","BACKEND",ID)]
        monitor=listeners.monitors[ID]
        monitor.record(*traffic.managed_rows(group,rows),time.time(),time.monotonic())
        result=listeners.report(ID,[dict(id=ID,name="store")])
        self.assertEqual(result["names"][ID],"store")
        self.assertEqual(result["current"]["front"]["total"],14)
        self.db.save("traffic:"+ID,monitor.checkpoint())
        restored=traffic.Listeners(Store(self.path))
        restored.add(ID)
        self.assertEqual(restored.monitors[ID].incidents[0]["state"],"interrupted")
        self.assertIsNone(restored.monitors[ID].current)
        self.assertEqual(len(restored.monitors[ID].samples),1)
        self.assertFalse(restored.monitors["original"].samples)

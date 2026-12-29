import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
from infra import pool_agent, site_deploy


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.vm = str(uuid4())
        self.other = str(uuid4())
        ns = {}
        exec(site_deploy.IDENTITY,ns)
        self.compare = ns["guest_identity"]

    def compare_pair(self,cloud,dmi):
        seen = []
        def read(_,path):
            seen.append(path)
            raw = cloud if "cloud" in path else dmi
            return SimpleNamespace(returncode=int(raw is None),stdout=raw)
        answer = self.compare(self.vm,read)
        self.assertEqual(seen,["/var/lib/cloud/data/instance-id","/sys/class/dmi/id/product_uuid"])
        return answer

    def test_normalization(self):
        self.assertIsNone(self.compare_pair(self.vm.upper()+"\n",self.vm.replace("-","")))

    def test_fallback(self):
        for missing in (None,"","iid-datasource-none","not a uuid",str(UUID(int=0))):
            self.assertIsNone(self.compare_pair(missing,self.vm))
            self.assertIsNone(self.compare_pair(self.vm,missing))
            self.assertEqual(self.compare_pair(None,missing),"missing")

    def test_conflict(self):
        self.assertEqual(self.compare_pair(self.vm,self.other),"dmi_conflict")
        self.assertEqual(self.compare_pair(self.other,self.vm),"cloud_conflict")
        self.assertEqual(self.compare_pair(self.other,self.other),"identity")

    def test_smbios(self):
        swapped = str(UUID(bytes_le=UUID(self.vm).bytes))
        self.assertIsNone(self.compare_pair(self.vm,swapped))
        self.assertEqual(self.compare_pair(None,swapped),"identity")

    def test_timeout(self):
        def slow(*args):
            raise subprocess.TimeoutExpired("cat",20)
        self.assertEqual(self.compare(self.vm,slow),"id_timeout")

    def test_deploy_conflict_before_copy(self):
        for script in (site_deploy.EXPORT,site_deploy.INSTALL):
            def read(cmd,**kwargs):
                return SimpleNamespace(returncode=0,stdout=self.vm if "cloud" in cmd[-1] else self.other)
            with patch("sys.stdin",io.StringIO(json.dumps(dict(id=self.vm)))),patch("subprocess.run",side_effect=read):
                with self.assertRaisesRegex(SystemExit,"CP_ID:dmi_conflict"):
                    exec(script,{})

    def test_console_boot_fallback_and_no_writes(self):
        for status in ("done","running","error"):
            def mock(args,**kwargs):
                tool=Path(args[2]).name
                self.assertNotEqual(tool,"chpasswd")
                text={"cat":self.vm,"cloud-init":json.dumps({"status":status}),
                      "passwd":"ubuntu L locked","sshd":"passwordauthentication no\nkbdinteractiveauthentication no"}.get(tool,"")
                return SimpleNamespace(returncode=int(tool=="test"),stdout=text)
            out=io.StringIO()
            with patch("sys.stdin",io.StringIO(json.dumps(dict(id=self.vm,check=True)))),patch("subprocess.run",side_effect=mock),patch.object(Path,"read_text",return_value="ID=ubuntu"),patch.dict("os.environ",SSH_CONNECTION="172.24.4.1 1000 10.42.0.32 22"),redirect_stdout(out):
                with self.assertRaises(SystemExit):
                    exec(pool_agent.RESET_CONSOLE,{})
            self.assertEqual(json.loads(out.getvalue()),{"checked":self.vm} if status=="done" else {"reason":"boot"})

    def test_friendly_error(self):
        src=dict(ip="172.24.4.228",id=self.vm,port=8001)
        with patch.object(site_deploy,"guest",side_effect=site_deploy.GuestIdentityError("DMI conflict")):
            with self.assertRaisesRegex(ValueError,"Source 172.24.4.228: DMI conflict"):
                site_deploy.provision([src],[],{})

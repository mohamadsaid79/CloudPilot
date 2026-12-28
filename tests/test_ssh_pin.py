import base64
import hashlib
import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from infra import site_deploy as site
from backend.pools import nova_proof


class PinnedSSH(unittest.TestCase):
    def setUp(self):
        self.ip="172.24.4.228"
        blob=b'\0\0\0\x0bssh-ed25519\0\0\0\x20'+os.urandom(32)
        self.key=base64.b64encode(blob).decode()
        self.fp=base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        self.logs="256 SHA256:"+self.fp+" root@guest (ED25519)\n"
        self.line=f"{self.ip} ssh-ed25519 {self.key}\n".encode()

    def test_full_log(self):
        proof=nova_proof(self.logs+"-----BEGIN SSH HOST KEY KEYS-----\nssh-ed25519 "+self.key+" root@guest\n-----END SSH HOST KEY KEYS-----")
        with patch.object(site.subprocess,"run") as scan:
            self.assertEqual(site.verified_key(self.ip,proof,[]),self.line)
            scan.assert_not_called()

    def test_banner(self):
        raw=b'# SSH server\r\n'+self.line+self.line.strip()+b' extra\n'
        with patch.object(site.subprocess,'run',return_value=SimpleNamespace(stdout=raw)):
            self.assertEqual(site.verified_key(self.ip,nova_proof(self.logs),[]),self.line)

    def test_mismatch(self):
        with self.assertRaisesRegex(ValueError,"differs"):
            site.verified_key(self.ip,{"public":self.key,"sha256":"A"*43},[])

    def test_unexpected_ip(self):
        with patch.object(site.subprocess,'run',return_value=SimpleNamespace(stdout=self.line)):
            with self.assertRaisesRegex(ValueError,"unavailable"):
                site.verified_key("172.24.4.2",self.fp,[])

    def test_conflict(self):
        with patch.object(site.subprocess,'run',return_value=SimpleNamespace(stdout=self.line+self.line.replace(self.key.encode(),b'bad'))):
            with self.assertRaisesRegex(ValueError,"Conflicting"):
                site.verified_key(self.ip,self.fp,[])

"""Offline regression tests: no real SSH, Nova or HAProxy mutations."""
import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from backend import pools
from infra import pool_agent as agent, site_deploy as sites


class SiteTemplatesTest(unittest.TestCase):
    def setUp(self):
        self.catalog = sites.build_catalog(Path(__file__).resolve().parents[1] / "sites")
        self.first, self.second = str(uuid4()), str(uuid4())
        self.group = dict(id=str(uuid4()), company="Demo", name="Coffee House", port=9200,
                          algorithm="roundrobin", path="/health", members=[
                              dict(id=self.first, ip="172.24.4.101", port=8001, weight=1, drain=False),
                              dict(id=self.second, ip="172.24.4.102", port=8001, weight=1, drain=False),
                          ])
        self.req = dict(op="preview", group=self.group, deploy=True, delete=False, template="coffee-house")

    def test_catalog_contains_distinct_static_sites_and_checksums(self):
        self.assertEqual(set(self.catalog), {"cloud-studio", "coffee-house", "creative-portfolio"})
        self.assertEqual(len({v["checksum"] for v in self.catalog.values()}), 3)
        for slug, bundle in self.catalog.items():
            self.assertIn(b"<!doctype html>", base64.b64decode(bundle["files"]["index.html"]).lower())
            self.assertEqual(bundle["checksum"], sites.bundle_checksum(bundle["files"]))
        options = sites.catalog_options(self.catalog)
        self.assertEqual(len(options), 3)
        self.assertTrue(all("files" not in option for option in options))

    def test_catalog_rejects_traversal_executable_and_changed_checksum(self):
        for name in ("../index.html", "/index.html", "asset\\index.html", "secret.py", "health"):
            with self.subTest(name=name):
                catalog = copy.deepcopy(self.catalog)
                bundle = catalog["coffee-house"]
                bundle["files"][name] = base64.b64encode(b"bad").decode()
                bundle["checksum"] = sites.bundle_checksum(bundle["files"])
                with self.assertRaises(ValueError):
                    sites.validate_catalog(catalog)
        altered = copy.deepcopy(self.catalog)
        altered["coffee-house"]["files"]["index.html"] = base64.b64encode(b"tampered").decode()
        with self.assertRaisesRegex(ValueError, "checksum"):
            sites.validate_catalog(altered)

    def test_preview_only_allows_fresh_active_members(self):
        bundle = agent.template_bundle(self.req, None, set(), self.catalog)
        self.assertIs(bundle, self.catalog["coffee-house"])
        self.assertEqual(agent.deployment(self.req, None, self.group, set(), bundle),
                         ["172.24.4.101", "172.24.4.102"])
        for occupied in ({self.first}, {"172.24.4.102"}):
            with self.assertRaises(ValueError):
                agent.template_bundle(self.req, None, occupied, self.catalog)
        with self.assertRaises(ValueError):
            agent.template_bundle(self.req, self.group, set(), self.catalog)
        for key, value in (("template", "../coffee-house"), ("deploy", False), ("delete", True)):
            with self.assertRaises(ValueError):
                agent.template_bundle(dict(self.req, **{key: value}), None, set(), self.catalog)
        for member_change in (dict(drain=True), dict(port=80), dict(ip="172.24.4.102")):
            changed = copy.deepcopy(self.req)
            changed["group"]["members"][0].update(member_change)
            with self.assertRaises(ValueError):
                agent.template_bundle(changed, None, set(), self.catalog)

    def test_plan_bound_to_template_and_content(self):
        new = agent.render([self.group])
        a = agent.plan_id(self.req, "rev", new, self.catalog["coffee-house"])
        switched = dict(self.req, template="cloud-studio")
        b = agent.plan_id(switched, "rev", new, self.catalog["cloud-studio"])
        self.assertNotEqual(a, b)
        changed_bundle = dict(self.catalog["coffee-house"], checksum="f" * 64)
        self.assertNotEqual(a, agent.plan_id(self.req, "rev", new, changed_bundle))

    def test_apply_checks_fingerprints_and_uses_same_bundle(self):
        bundle = self.catalog["coffee-house"]
        apply = dict(self.req, op="apply")
        with patch.object(sites, "install_bundle") as install:
            with self.assertRaisesRegex(ValueError, "SSH identities"):
                agent.deployment(apply, None, self.group, set(), bundle)
            install.assert_not_called()
            apply["fingerprints"] = {self.first: "proof-1", self.second: "proof-2"}
            agent.deployment(apply, None, self.group, set(), bundle)
            selected, targets, proofs, source = install.call_args.args
            self.assertIs(selected, bundle)
            self.assertEqual([t["id"] for t in targets], [self.first, self.second])
            self.assertEqual(proofs, apply["fingerprints"])
            self.assertEqual(source, "template:coffee-house")

    def test_install_verifies_index_and_vm_identity_before_returning(self):
        bundle = self.catalog["coffee-house"]
        m = self.group["members"][0]
        target = {k: m[k] for k in ("id", "ip", "port")}
        target["label"] = target["id"]
        expected = json.dumps(dict(status="ok", instance=m["id"], server_id=m["id"])).encode()
        index = base64.b64decode(bundle["files"]["index.html"])

        with patch.object(sites, "guest", return_value={"checksum": bundle["checksum"]}) as guest, \
             patch.object(sites, "fetch", side_effect=[expected, index, expected, index]), \
             patch.object(sites.time, "sleep"):
            result = sites.install_bundle(bundle, [target], {m["id"]: "verified"}, "template:coffee-house")
            self.assertEqual(result["targets"], [m["ip"]])
            self.assertEqual(guest.call_args.args[2]["files"], bundle["files"])

        with patch.object(sites, "guest", return_value={"checksum": bundle["checksum"]}), \
             patch.object(sites, "fetch", side_effect=[expected, b"wrong page"]):
            with self.assertRaisesRegex(ValueError, "excluded"):
                sites.install_bundle(bundle, [target], {m["id"]: "verified"}, "template:coffee-house")

    def test_preview_and_apply_preserve_original_and_reject_changed_template(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, original = root / "pools.cfg", root / "original.cfg"
            old = agent.render([])
            cfg.write_bytes(old)
            original_bytes = b"""frontend cloudpilot_frontend
    bind 192.168.122.132:9000
backend cloudpilot_servers
    balance roundrobin
    option httpchk GET /health
    server web-01 172.24.4.72:8001 check
"""
            original.write_bytes(original_bytes)
            req = dict(self.req, revision=agent.digest(original_bytes + b"\0" + old))
            installer = Mock(return_value={"source": "template:coffee-house", "files": 1,
                                      "targets": ["172.24.4.101", "172.24.4.102"]})
            with patch.multiple(agent, ROOT=root, CFG=cfg, ORIGINAL=original), \
                 patch.object(sites, "load_catalog", return_value=self.catalog), \
                 patch.object(agent, "free", return_value=True), \
                 patch.object(agent.subprocess, "run", return_value=Mock(returncode=0)), \
                 patch.object(agent, "atomic", side_effect=lambda path, data: path.write_bytes(data)), \
                 patch.object(agent, "reload_service") as reload, \
                 patch.object(sites, "install_bundle", installer):
                read = agent.change({"op": "read"})
                self.assertEqual(read["template_version"], 1)
                self.assertEqual(len(read["templates"]), 3)
                preview = agent.change(req)
                self.assertEqual(preview["template"]["id"], "coffee-house")
                self.assertEqual(cfg.read_bytes(), old)
                installer.assert_not_called()
                reload.assert_not_called()
                apply = dict(req, op="apply", plan=preview["plan"],
                             fingerprints={self.first: "proof-1", self.second: "proof-2"})
                with self.assertRaisesRegex(ValueError, "Preview expired"):
                    agent.change(dict(apply, template="cloud-studio"))
                self.assertEqual(cfg.read_bytes(), old)
                installer.assert_not_called()
                result = agent.change(apply)
                self.assertEqual(result["deployed"]["source"], "template:coffee-house")
                self.assertEqual(cfg.read_bytes(), agent.render([self.group]))
                self.assertEqual(original.read_bytes(), original_bytes)
                installer.assert_called_once()
                reload.assert_called_once()

    def test_backend_model_disallows_paths(self):
        with self.assertRaises(ValueError):
            pools.Change(group=self.group, revision="a"*64, deploy=True, template="../coffee-house")
        self.assertEqual(pools.Change(group=self.group, revision="a"*64, deploy=True,
                                      template="coffee-house").template, "coffee-house")


if __name__ == "__main__":
    unittest.main()

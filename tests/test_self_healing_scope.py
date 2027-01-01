"""No OpenStack or libvirt calls: configurable recovery and listener selection."""
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from backend import controls, guarded_controls as guard, self_healing as sh


spec = importlib.util.spec_from_file_location("cloudpilot_lab_tests", Path(__file__).with_name("cloudpilot_tests.py"))
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class RecoveryScopeTest(unittest.TestCase):
    def setUp(self):
        self.key = str(uuid4())
        self.name = "Coffee 01"
        self.targets = {self.key: self.name}

    def test_defaults_override_and_explicit_disable(self):
        self.assertEqual(sh.configured_targets({}), sh.DEFAULT_TARGETS)
        self.assertEqual(sh.configured_targets({"CLOUDPILOT_SELF_HEAL_TARGETS": "{}"}), {})
        self.assertEqual(sh.configured_targets({"CLOUDPILOT_SELF_HEAL_TARGETS": json.dumps(self.targets)}),
                         self.targets)

    def test_invalid_scope_rejected(self):
        for value in ("[]", '{"not-a-uuid":"bad"}', json.dumps({self.key: ""}),
                      json.dumps({self.key: 1}), '{"%s":"A","%s":"B"}' % (self.key, self.key)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sh.configured_targets({"CLOUDPILOT_SELF_HEAL_TARGETS": value})

    def test_watch_arms_only_explicit_exact_vm_and_requires_four_observations(self):
        watch = sh.Watch(self.targets)
        other = {"id": str(uuid4()), "name": "Unrelated", "status": "SHUTOFF"}
        row = {"id": self.key, "name": self.name, "status": "ACTIVE"}
        self.assertEqual(watch.observe([row, other]), [])
        self.assertEqual(watch.observe([row, other]), [])
        off = dict(row, status="SHUTOFF")
        self.assertEqual(watch.observe([off, other]), [])
        self.assertEqual(watch.observe([off, other]), [self.key])
        self.assertEqual(watch.observe([dict(off, name="Different VM"), other]), [])
        self.assertEqual(watch.observe([off, other]), [])

    def test_automatic_start_checks_scope_again_and_preserves_manual_stop_and_cooldown(self):
        conn, store = Mock(), Mock()
        vm = SimpleNamespace(name=self.name, status="SHUTOFF")
        store.load.return_value = {}
        with patch.object(guard, "settings", return_value=({}, True)), \
             patch.object(guard, "project_id", return_value=sh.PROJECT), \
             patch.object(guard, "server", return_value=vm), \
             patch.object(guard, "validate") as validate, \
             patch.object(sh, "PAUSE", Mock(exists=Mock(return_value=False))), \
             patch.object(sh, "held", {}), \
             patch.object(controls, "get_controller", return_value=conn), \
             patch.object(controls, "start_server") as start, \
             patch.object(sh, "operator_stop", return_value=False) as operator_stop, \
             patch.object(sh, "configured_targets", return_value=self.targets) as configured:
            configured.return_value = {}
            self.assertEqual(sh.attempt(store, self.key, self.name), "manual")
            start.assert_not_called()
            configured.return_value = self.targets
            operator_stop.return_value = True
            self.assertEqual(sh.attempt(store, self.key, self.name), "manual")
            start.assert_not_called()
            operator_stop.return_value = False
            configured.side_effect = [self.targets, {}]
            self.assertEqual(sh.attempt(store, self.key, self.name), "manual")
            start.assert_not_called()
            configured.side_effect = None
            self.assertEqual(sh.attempt(store, self.key, self.name), "requested")
            validate.assert_called_once_with(conn, self.key, "start")
            start.assert_called_once_with(conn, self.key)
            store.save.assert_called_once()
            store.load.return_value = {self.key: sh.time.time()}
            self.assertEqual(sh.attempt(store, self.key, self.name), "cooldown")
            start.assert_called_once()


class ListenerSelectionTest(unittest.TestCase):
    def setUp(self):
        self.original = dict(id="original", company="CloudPilot", name="Original", port=9000, path="/health")
        self.coffee = dict(id=str(uuid4()), company="Coffee Shop", name="Coffee", port=9200, path="/health")
        self.url = f"http://{lab.HOST}:9200/health"

    def test_multiple_websites_can_select_coffee_listener(self):
        with patch("builtins.input", return_value="2"):
            selected = lab.choose_listener([self.original, self.coffee])
        self.assertEqual(lab.listener_url(selected), self.url)
        self.assertEqual(lab.choose_listener([self.coffee]), self.coffee)
        with patch("builtins.input", return_value="0"):
            self.assertIsNone(lab.choose_listener([self.original, self.coffee]))
        with self.assertRaises(RuntimeError):
            lab.listener_url(dict(self.coffee, port=22))
        with self.assertRaises(RuntimeError):
            lab.listener_url(dict(self.coffee, path="/"))

    def test_recorder_probes_selected_endpoint_and_records_it(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(lab, "probe", return_value=(200, "coffee-01", "", 10.0)) as probe:
            rec = lab.Recorder(Path(directory), 0.01, self.url)
            rec.limit = 1
            rec.thread.start()
            rec.thread.join(timeout=3)
            rec.report("distribution", "FINISHED")
            probe.assert_called_once_with(self.url)
            result = json.loads((Path(directory) / "summary.json").read_text())
            self.assertEqual(result["endpoint"], self.url)
            self.assertEqual(result["successful"], 1)

    def test_vm_outage_monitors_actual_pool_and_revalidates_membership(self):
        vm = SimpleNamespace(id=str(uuid4()), name="Coffee 01")
        conn, rec = Mock(), Mock()
        rec.rows = [(0, 0, "baseline", 200, "coffee-01", "", 1)] * 8
        with patch.object(lab, "choose", return_value=vm), \
             patch.object(lab, "check") as safety, \
             patch.object(lab, "vm_listeners", return_value=[self.coffee]), \
             patch.object(lab, "recorder", return_value=rec) as recorder, \
             patch.object(lab.time, "sleep"), patch("builtins.input", return_value="YES"), \
             patch.object(lab, "cut_power") as cut, patch.object(lab, "observe", return_value="mock"):
            lab.run_vm("3", conn)
            recorder.assert_called_once_with("self_healing", 0.2, self.url)
            self.assertEqual(safety.call_count, 2)
            cut.assert_called_once_with(vm)
        with patch.object(lab, "choose", return_value=vm), \
             patch.object(lab, "check"), patch.object(lab, "vm_listeners", side_effect=[[self.coffee], []]), \
             patch.object(lab, "recorder", return_value=rec), patch.object(lab.time, "sleep"), \
             patch("builtins.input", return_value="YES"), patch.object(lab, "cut_power") as cut:
            with self.assertRaisesRegex(RuntimeError, "membership changed"):
                lab.run_vm("3", conn)
            cut.assert_not_called()

    def test_power_cut_resolves_exact_uuid_not_a_domain_name(self):
        vm = SimpleNamespace(id=str(uuid4()), name="not-used")
        with patch.object(lab.subprocess, "run") as run:
            lab.cut_power(vm)
            cmd = run.call_args.args[0][-1]
            self.assertIn(f"domname {vm.id}", cmd)
            self.assertIn('domuuid "$domain"', cmd)
            self.assertIn(f"destroy {vm.id}", cmd)
            self.assertNotIn("not-used", cmd)
        with patch.object(lab.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                lab.cut_power(SimpleNamespace(id="bad; command"))
            run.assert_not_called()

    def test_power_cut_shell_verifies_domain_name_round_trip_before_destroy(self):
        key = str(uuid4())
        vm = SimpleNamespace(id=key, name="ignored")
        with patch.object(lab.subprocess, "run") as run:
            lab.cut_power(vm)
            command = run.call_args.args[0][-1]
        # Stub sudo/virsh in a shell. Never contact a real hypervisor.
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "calls"
            for actual, resolve, expected in ((key, True, True),
                                               (str(uuid4()), True, False),
                                               (key, False, False)):
                trace.write_text("")
                stub = f"""
sudo() {{
    shift 3
    printf '%s\n' "$*" >> '{trace}'
    case "$1" in
        domname) {"echo instance-" + key if resolve else "return 1"} ;;
        domuuid) test "$2" = 'instance-{key}' && echo '{actual}' ;;
        destroy) test "$2" = '{key}' ;;
        *) return 1 ;;
    esac
}}
"""
                result = subprocess.run(["sh", "-c", stub + command], capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, expected, result.stderr)
                self.assertEqual(f"destroy {key}" in trace.read_text(), expected)

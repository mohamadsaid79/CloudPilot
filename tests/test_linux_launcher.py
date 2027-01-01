"""No live OpenStack or SSH: exercise the launcher order and single-session forwarding."""
import ast
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

SCRIPT = Path(__file__).resolve().parents[1] / "Start-CloudPilot-Login.sh"
SOURCE = SCRIPT.read_text().split("# BEGIN PYTHON\n", 1)[1].rsplit("\nEND_CLOUDPILOT", 1)[0]


def launcher():
    # Load only the tested functions, without executing config or startup.
    selected = {"ssh_args", "mux", "authenticate", "cleanup_ssh", "manage", "launch"}
    tree = ast.parse(SOURCE)
    funcs = ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in selected], type_ignores=[])
    ns = dict(os=os, sys=SimpleNamespace(argv=[]), time=Mock(wraps=time),
              subprocess=SimpleNamespace(Popen=Mock(),run=Mock(),DEVNULL=subprocess.DEVNULL,TimeoutExpired=subprocess.TimeoutExpired), tempfile=tempfile,
              threading=Mock(wraps=threading), socket=MagicMock(), shutil=Mock(which=Mock(return_value="ssh")),
              USER="ubuntu", HOST="192.0.2.1", URL="http://127.0.0.1:8080/#servers",
              active_ssh=None, latest=(), stop=Mock(), changed=Mock(),
              occupied=Mock(return_value=False), dashboard=Mock(return_value=False),
              nova=SimpleNamespace(), collect=Mock(), inventory=Mock(),
              run_nova=Mock(), open_dashboard=Mock(), print=Mock())
    exec(compile(funcs, str(SCRIPT), "exec"), ns)
    return ns


class LauncherTest(unittest.TestCase):
    def test_login_is_foreground_before_any_dashboard_thread(self):
        ns = launcher()
        order = []
        ns["authenticate"] = Mock(side_effect=lambda *a: order.append("ssh"))
        ns["threading"].Thread.side_effect = lambda **kw: SimpleNamespace(start=lambda: order.append("thread"))
        ns["run_nova"].main.side_effect = lambda: order.append("dashboard")
        ns["cleanup_ssh"] = Mock(side_effect=lambda: order.append("cleanup"))
        ns["launch"]()
        self.assertEqual(order, ["ssh", "thread", "thread", "dashboard", "cleanup"])
        ns["stop"].set.assert_called_once()

    def test_failed_login_never_starts_dashboard(self):
        ns = launcher()
        ns["authenticate"] = Mock(side_effect=SystemExit("SSH failed"))
        ns["cleanup_ssh"] = Mock()
        with self.assertRaises(SystemExit):
            ns["launch"]()
        ns["threading"].Thread.assert_not_called()
        ns["run_nova"].main.assert_not_called()
        ns["cleanup_ssh"].assert_called_once()

    def test_auth_uses_controlling_tty_and_one_master_without_password_argument(self):
        ns = launcher()
        tty = MagicMock()
        tty.__enter__.return_value = tty
        tty.fileno.return_value = 9
        ns["open"] = Mock(return_value=tty)
        ns["os"] = Mock(wraps=os)
        ns["os"].tcgetpgrp.return_value = 100
        ns["os"].getpgrp.return_value = 100
        ns["os"].path.exists.return_value = True
        ns["mux"] = Mock(return_value=True)
        ns["occupied"].return_value = True
        process = Mock()
        process.poll.return_value = None
        ns["subprocess"].Popen.return_value = process
        ns["authenticate"]("ssh", "/tmp/test-master")
        args, kwargs = ns["subprocess"].Popen.call_args
        self.assertIn("-M", args[0])
        self.assertIn("BatchMode=no", args[0])
        self.assertIn("NumberOfPasswordPrompts=3", args[0])
        self.assertEqual(kwargs, dict(stdin=tty, stdout=tty, stderr=tty))
        self.assertIs(ns["active_ssh"], process)
        ns["mux"].assert_called_once_with("ssh", "/tmp/test-master", "check")

    def test_background_forward_checks_use_master_and_no_interactive_input(self):
        ns = launcher()
        ns["subprocess"].run.return_value.returncode = 0
        self.assertTrue(ns["mux"]("ssh", "/tmp/test-master", "forward", "-L", "127.0.0.1:9001:172.24.4.124:8001"))
        args, kwargs = ns["subprocess"].run.call_args
        self.assertIn("BatchMode=yes", args[0])
        self.assertIn("forward", args[0])
        self.assertIn("/tmp/test-master", args[0])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)

    def test_cleanup_terminates_master(self):
        ns = launcher()
        process = Mock()
        process.poll.return_value = None
        ns["active_ssh"] = process
        ns["cleanup_ssh"]()
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=5)
        self.assertIsNone(ns["active_ssh"])

"""Tests for how the dashboard launches strategy processes (app.py).

Item 2 of the LIVE_ORDER readiness review: on the systemd server, restarting the
dashboard's service must not stop running strategies.

    venv\\Scripts\\python.exe -m unittest discover -s scripts\\tests -p "test_strategy_launch.py" -v
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import app as webapp  # noqa: E402

CMD = ["/root/ai_algo_ui/venv/bin/python", "-u", "scripts/v30_strategy_main.py", "--mode", "LIVE_ORDER"]


class SystemdScopeTests(unittest.TestCase):
    def setUp(self):
        self._saved = webapp._SYSTEMD_SCOPE_OK
        webapp._SYSTEMD_SCOPE_OK = None

    def tearDown(self):
        webapp._SYSTEMD_SCOPE_OK = self._saved

    def linux(self, which="/usr/bin/systemd-run", systemd_dir=True, probe_rc=0):
        return (
            mock.patch.object(webapp.os, "name", "posix"),
            mock.patch.object(webapp.shutil, "which", return_value=which),
            mock.patch.object(webapp.os.path, "isdir", return_value=systemd_dir),
            mock.patch.object(webapp.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], probe_rc)),
        )

    def test_systemd_server_runs_strategy_in_its_own_scope(self):
        a, b, c, d = self.linux()
        with a, b, c, d as run:
            wrapped = webapp.detached_strategy_command(CMD, "live_v30")
            self.assertEqual(wrapped[:4], ["/usr/bin/systemd-run", "--scope", "--quiet", "--collect"])
            self.assertTrue(wrapped[4].startswith("--unit=ai-algo-live_v30-"))
            self.assertEqual(wrapped[5:], CMD)
            webapp.detached_strategy_command(CMD, "v28")
            self.assertEqual(run.call_count, 1)     # probed once, then cached

    def test_unit_name_is_sanitised(self):
        a, b, c, d = self.linux()
        with a, b, c, d:
            unit = webapp.detached_strategy_command(CMD, "my strat/1")[4]
        self.assertRegex(unit, r"^--unit=ai-algo-my_strat_1-\d{8}-\d{6}$")

    def test_falls_back_to_plain_command(self):
        for kwargs in (dict(which=None), dict(systemd_dir=False), dict(probe_rc=1)):
            with self.subTest(**kwargs):
                webapp._SYSTEMD_SCOPE_OK = None
                a, b, c, d = self.linux(**kwargs)
                with a, b, c, d:
                    self.assertEqual(webapp.detached_strategy_command(CMD, "v30"), CMD)

    def test_probe_error_falls_back(self):
        a, b, c, _ = self.linux()
        with a, b, c, mock.patch.object(webapp.subprocess, "run", side_effect=OSError("no dbus")):
            self.assertEqual(webapp.detached_strategy_command(CMD, "v30"), CMD)

    def test_windows_unchanged(self):
        with mock.patch.object(webapp.os, "name", "nt"):
            self.assertEqual(webapp.detached_strategy_command(CMD, "v30"), CMD)
            self.assertIn("creationflags", webapp.strategy_process_options())

    def test_posix_strategy_gets_its_own_session(self):
        with mock.patch.object(webapp.os, "name", "posix"):
            self.assertEqual(webapp.strategy_process_options(), {"start_new_session": True})


class StartNamedStrategyTests(unittest.TestCase):
    def test_start_uses_wrapped_command_and_records_strategy_pid(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fake_proc = mock.Mock(pid=4242)
            wrapped = ["/usr/bin/systemd-run", "--scope", "--quiet", "--collect", "--unit=x"] + CMD
            with mock.patch.object(webapp, "LOGS_DIR", tmp), \
                    mock.patch.object(webapp, "pid_path_for", return_value=str(Path(tmp) / "v30.pid")), \
                    mock.patch.object(webapp, "set_active_log_path"), \
                    mock.patch.object(webapp, "write_mode"), \
                    mock.patch.object(webapp, "live_strategy_lock_is_held", return_value=False), \
                    mock.patch.object(webapp, "detached_strategy_command", return_value=wrapped) as wrap, \
                    mock.patch.object(webapp.subprocess, "Popen", return_value=fake_proc) as popen:
                ok, msg = webapp.start_named_strategy("v30", "scripts/v30_strategy_main.py",
                                                      ["--mode", "LIVE_ORDER"], mode="LIVE_ORDER")
            self.assertEqual((ok, msg), (True, "started:4242"))
            self.assertEqual(wrap.call_args.args[1], "v30")
            self.assertEqual(popen.call_args.args[0], wrapped)
            self.assertEqual((Path(tmp) / "v30.pid").read_text(encoding="utf-8"), "4242")


class StalePidFileTests(unittest.TestCase):
    """A PID file can outlive its process (reboot, crash) and the OS reuses PIDs: a reused
    PID must not count as the strategy running, and Stop must never signal it."""

    PYTHON_STRATEGY = ["/root/ai_algo_ui/venv/bin/python", "-u", "/root/ai_algo_ui/scripts/v28_strategy_main.py"]

    def test_only_our_scripts_count_as_ours(self):
        cases = [
            (self.PYTHON_STRATEGY, True),
            (["/usr/bin/systemd-run", "--scope", "--unit=x"] + self.PYTHON_STRATEGY, True),
            (["python3", "-u", "scripts/paper_vs_backtest.py", "--date", "2026-12-04"], True),
            (["/usr/sbin/sshd", "-D"], False),
            (["python3", "/opt/other/v28_strategy_main_copy.py"], False),
            ([], False),   # kernel thread
            (None, True),  # unknown (Windows / unreadable): old behaviour
        ]
        for args, expected in cases:
            with self.subTest(args=args), mock.patch.object(webapp, "pid_command_line", return_value=args):
                self.assertEqual(webapp.runs_dashboard_script(1234), expected)

    def test_stop_never_signals_a_reused_pid(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "strategy_live_v28.pid"
            pidfile.write_text("1234", encoding="utf-8")
            with mock.patch.object(webapp, "pid_path_for", return_value=str(pidfile)), \
                    mock.patch.object(webapp, "remove_mode"), \
                    mock.patch.object(webapp, "is_pid_running", return_value=False), \
                    mock.patch.object(webapp.os, "kill") as kill:
                self.assertEqual(webapp.stop_named_strategy("live_v28"), (False, "not_running"))
            kill.assert_not_called()
            self.assertFalse(pidfile.exists())

    def test_start_is_not_fooled_by_a_reused_pid(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "v28.pid"
            pidfile.write_text("1234", encoding="utf-8")
            with mock.patch.object(webapp, "LOGS_DIR", tmp), \
                    mock.patch.object(webapp, "pid_path_for", return_value=str(pidfile)), \
                    mock.patch.object(webapp, "set_active_log_path"), \
                    mock.patch.object(webapp, "write_mode"), \
                    mock.patch.object(webapp, "live_strategy_lock_is_held", return_value=False), \
                    mock.patch.object(webapp, "detached_strategy_command", side_effect=lambda cmd, name: cmd), \
                    mock.patch.object(webapp.os, "name", "posix"), \
                    mock.patch.object(webapp.os, "kill"), \
                    mock.patch.object(webapp, "pid_command_line", return_value=["/usr/sbin/sshd", "-D"]), \
                    mock.patch.object(webapp.subprocess, "Popen", return_value=mock.Mock(pid=5555)):
                ok, msg = webapp.start_named_strategy("v28", "scripts/v28_strategy_main.py", [], mode="PAPERTRADE_LIVE")
            self.assertEqual((ok, msg), (True, "started:5555"))

    def test_stale_start_claim_is_cleared(self):
        import os
        import tempfile
        import time
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = str(Path(tmp) / "v28.pid")
            claim = pidfile + ".starting"
            Path(claim).touch()
            with self.assertRaises(RuntimeError):   # a fresh claim: a start really is in progress
                webapp.claim_start_slot(pidfile)
            old = time.time() - webapp.START_CLAIM_STALE_SECONDS - 5
            os.utime(claim, (old, old))
            self.assertEqual(webapp.claim_start_slot(pidfile), claim)   # left over from a crash: cleared
            self.assertTrue(Path(claim).exists())


class StopAllTests(unittest.TestCase):
    def test_stop_all_stops_live_sessions(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("live_v28", "v30", "my_runner", "bad name"):
                (Path(tmp) / f"strategy_{name}.pid").write_text("1", encoding="utf-8")
            (Path(tmp) / "strategy.pid").write_text("1", encoding="utf-8")   # legacy runner, stopped separately
            with mock.patch.object(webapp, "WORKDIR", tmp):
                names = webapp.managed_process_names()
            self.assertEqual(names[:2], ["live_v28", "live_v30"])            # live sessions first
            self.assertIn("my_runner", names)                                 # any other runner with a PID file
            self.assertNotIn("bad name", names)

            stopped = []
            with mock.patch.object(webapp, "WORKDIR", tmp), \
                    mock.patch.object(webapp, "stop_named_strategy",
                                      side_effect=lambda n: (stopped.append(n) or (n == "live_v28", "stopped" if n == "live_v28" else "not_running"))), \
                    mock.patch.object(webapp, "stop_strategy", return_value=(False, "not_running")), \
                    webapp.app.app_context():
                body = webapp.api_stop_all().get_json()
            self.assertIn("live_v28", stopped)
            self.assertIn("live_v30", stopped)
            self.assertEqual(body["stopped"], ["live_v28"])
            self.assertTrue(body["ok"])


if __name__ == "__main__":
    unittest.main()

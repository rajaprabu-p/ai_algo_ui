"""Unit tests for scripts/upload_to_server.py (pure helpers only; no server needed).

    venv\\Scripts\\python.exe -m unittest scripts.tests.test_upload_to_server -v
"""

import sys
import unittest
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import upload_to_server as up  # noqa: E402


def ist(text):
    return datetime.fromisoformat(text).replace(tzinfo=up.IST)


class MarketHoursTests(unittest.TestCase):
    def test_weekday_market_window(self):
        self.assertFalse(up.in_market_hours(ist("2026-12-04 08:59:59")))  # Friday
        self.assertTrue(up.in_market_hours(ist("2026-12-04 09:00:00")))
        self.assertTrue(up.in_market_hours(ist("2026-12-04 15:34:59")))
        self.assertFalse(up.in_market_hours(ist("2026-12-04 15:35:00")))

    def test_weekend_is_open_for_uploads(self):
        self.assertFalse(up.in_market_hours(ist("2026-12-05 11:00:00")))  # Saturday
        self.assertFalse(up.in_market_hours(ist("2026-12-06 11:00:00")))  # Sunday


class PlanTests(unittest.TestCase):
    def test_deployed_files_from_manifest(self):
        manifest = {
            "files": {"strategy/engine.py": "a", "editable_config.py": "b"},
            "app_files": {"app.py": "c", "templates/index.html": "d", "scripts/editable_config.json": "x"},
        }
        self.assertEqual(
            up.deployed_files(manifest),
            {"scripts/strategy/engine.py": "a", "scripts/editable_config.py": "b",
             "app.py": "c", "templates/index.html": "d"},
        )

    def test_plan_lists_new_and_changed_only(self):
        local = {"app.py": "1", "scripts/strategy/engine.py": "2", "templates/index.html": "3", "MANIFEST.json": "4"}
        remote = {"app.py": "1", "scripts/strategy/engine.py": "old", "templates/index.html": None, "MANIFEST.json": "old"}
        new, changed = up.plan_uploads(local, remote)
        self.assertEqual(new, ["templates/index.html"])
        self.assertEqual(changed, ["MANIFEST.json", "scripts/strategy/engine.py"])

    def test_restart_needed_for_dashboard_files_only(self):
        self.assertTrue(up.restart_needed(["templates/index.html"]))
        self.assertTrue(up.restart_needed(["app.py"]))
        self.assertFalse(up.restart_needed(["scripts/strategy/engine.py", "MANIFEST.json"]))


if __name__ == "__main__":
    unittest.main()

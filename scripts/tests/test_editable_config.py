"""Tests for scripts/editable_config.py: lots per run mode (LIVE_LOTS / PAPER_LOTS / BACKTEST_LOTS).

    venv\\Scripts\\python.exe -m unittest discover -s scripts\\tests -p "test_editable_config.py" -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import editable_config as ec  # noqa: E402


class LotsConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "editable_config.json")
        self.saved_path = ec.CONFIG_PATH
        ec.CONFIG_PATH = self.path   # never touch the real settings file
        self.addCleanup(setattr, ec, "CONFIG_PATH", self.saved_path)

    def write(self, values):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(values, fh)

    def test_defaults_are_one_lot(self):
        config = ec.load_editable_config()   # no file yet
        self.assertEqual([config[k] for k in ec.LOTS_KEYS], [1, 1, 1])
        self.write({"MAX_TRADES": 2})       # an older file without the lots keys
        self.assertEqual(ec.load_editable_config()["LIVE_LOTS"], 1)

    def test_lots_for_mode(self):
        config = {"LIVE_LOTS": 2, "PAPER_LOTS": 1, "BACKTEST_LOTS": 3}
        self.assertEqual(ec.lots_for_mode(config, "LIVE_ORDER"), 2)
        self.assertEqual(ec.lots_for_mode(config, "papertrade_live"), 1)
        self.assertEqual(ec.lots_for_mode(config, "BACKTEST"), 3)
        self.assertEqual(ec.lots_for_mode(config, "OTHER"), 1)
        self.assertEqual(ec.lots_for_mode({"LIVE_LOTS": 50}, "LIVE_ORDER"), 1)   # out of range: 1, never more
        self.assertEqual(ec.lots_for_mode({"LIVE_LOTS": "x"}, "LIVE_ORDER"), 1)

    def test_save_and_reload(self):
        saved = ec.save_editable_config({"LIVE_LOTS": "2", "PAPER_LOTS": 1, "BACKTEST_LOTS": 1})
        self.assertEqual(saved["LIVE_LOTS"], 2)
        self.assertEqual(ec.load_editable_config()["LIVE_LOTS"], 2)

    def test_save_rejects_bad_lots(self):
        for bad in (0, 11, -1, "2.5", "two", "", "inf", "1e400", "nan"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ec.save_editable_config({"LIVE_LOTS": bad})
        self.assertFalse(os.path.exists(self.path))   # nothing written

    def test_save_replaces_the_file_atomically(self):
        # Running sessions re-read the file on every tick: the save must swap in a complete
        # file (temp file + rename), never leave it truncated or leave the temp file behind.
        self.write({"MTF_MODE": "MANUAL"})
        real_replace, seen = os.replace, {}

        def checking_replace(src, dst):
            with open(dst, encoding="utf-8") as fh:
                seen["old"] = json.load(fh)   # the old file is intact until the rename
            with open(src, encoding="utf-8") as fh:
                seen["new"] = json.load(fh)   # the new file is complete before it
            real_replace(src, dst)

        ec.os.replace = checking_replace
        self.addCleanup(setattr, ec.os, "replace", real_replace)
        ec.save_editable_config({"MAX_TRADES": 3})
        self.assertEqual(seen["old"], {"MTF_MODE": "MANUAL"})
        self.assertEqual((seen["new"]["MAX_TRADES"], seen["new"]["MTF_MODE"]), (3, "MANUAL"))
        self.assertEqual(ec.load_editable_config()["MAX_TRADES"], 3)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_out_of_range_saved_value_falls_back_to_one_lot(self):
        self.write({"LIVE_LOTS": 99, "PAPER_LOTS": 0, "BACKTEST_LOTS": 3})
        config = ec.load_editable_config()
        self.assertEqual((config["LIVE_LOTS"], config["PAPER_LOTS"], config["BACKTEST_LOTS"]), (1, 1, 3))


if __name__ == "__main__":
    unittest.main()

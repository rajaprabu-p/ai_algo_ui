"""Unit tests for small, pure strategy functions (v28 and v30).

Fast (~20 s, mostly the import of the two 7,000-line modules). Settings that come
from the UI's editable_config.json are pinned with mock.patch so changing
settings in the UI never breaks these tests.

    venv\\Scripts\\python.exe -m unittest scripts.tests.test_pure_functions -v
    venv\\Scripts\\python.exe -m unittest discover -s scripts\\tests -v      (also runs the 2-minute snapshot)
"""

import importlib.util
import math
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent
# Offline kiteconnect first, then scripts/ so `editable_config` resolves.
for path in (str(SCRIPTS_DIR), str(TESTS_DIR / "fake_kite")):
    if path not in sys.path:
        sys.path.insert(0, path)
os.environ.setdefault("FAKE_KITE_SPOT_DIR", str(TESTS_DIR / "fixtures" / "spot"))

MODULES = {}
ENGINE_PATH = SCRIPTS_DIR / "strategy" / "engine.py"


def load_engine(variant: str):
    """Load a private copy of strategy/engine.py configured for one variant.

    The engine reads its variant once at import, so each variant gets its own
    module object (engine_v28, engine_v30) and both can be tested side by side.
    """
    from strategy import runtime

    runtime.configure(variant=variant, argv=[])
    spec = importlib.util.spec_from_file_location(f"engine_{variant}", ENGINE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setUpModule():
    for variant in ("v28", "v30"):
        MODULES[variant] = load_engine(variant)


class StrategyTestCase(unittest.TestCase):
    """Runs each test once per strategy variant."""

    def each_module(self):
        for name, module in MODULES.items():
            with self.subTest(variant=name):
                yield module


class VariantSettingsTests(unittest.TestCase):
    """The only settings that differ between variants (strategy/variants/*.py)."""

    def test_v28(self):
        m = MODULES["v28"]
        self.assertEqual(m.LOG_IDENTIFIER, "v28")
        self.assertEqual(m.ENTRY_SCORE_THRESHOLD, 5)
        self.assertEqual(m.TRAILING_PROFIT_STAGE1[0], (30, 10))
        self.assertEqual(m.TRAILING_PROFIT_STAGE2[0], (25, 20))
        self.assertIsNot(m.TRAILING_PROFIT_STAGE1, m.TRAILING_PROFIT_STAGE2)
        self.assertFalse(m.TRAIL_ON_CLOSE)   # v28 trails on intra-minute highs
        self.assertEqual(m.EARLY_LOCK_STEPS, [])   # no early lock for v28
        self.assertEqual(m.EARLY_ENTRY_SCORE_THRESHOLD, 0)   # same entry score all day
        self.assertEqual(m.entry_score_needed(pd.Timestamp("2026-12-11 09:20", tz="Asia/Kolkata")), 5)

    def test_v30(self):
        m = MODULES["v30"]
        self.assertEqual(m.LOG_IDENTIFIER, "v30")
        self.assertEqual(m.ENTRY_SCORE_THRESHOLD, 5)
        self.assertEqual(m.TRAILING_PROFIT_STAGE1[:2], [(25, 15), (30, 20)])
        self.assertEqual(len(m.TRAILING_PROFIT_STAGE1), 16)
        # Same values all day, but a separate list so logs show S1 before 10:30 and S2 after.
        self.assertEqual(m.TRAILING_PROFIT_STAGE1, m.TRAILING_PROFIT_STAGE2)
        self.assertIsNot(m.TRAILING_PROFIT_STAGE1, m.TRAILING_PROFIT_STAGE2)
        self.assertEqual(m.get_trailing_profit_status(26.0, "10:00"), "S1:1:25->15")
        self.assertEqual(m.get_trailing_profit_status(26.0, "10:45"), "S2:1:25->15")
        self.assertTrue(m.TRAIL_ON_CLOSE)    # v30 trails on completed candle closes
        # Early lock: an intra-minute high of +25 moves the stop to the entry price.
        self.assertEqual(m.EARLY_LOCK_STEPS, [(25, 0)])
        # Score 6 before 09:30, 5 from 09:30 (11 Dec 2026).
        self.assertEqual((m.EARLY_ENTRY_SCORE_THRESHOLD, m.EARLY_ENTRY_BEFORE), (6, "09:30"))

    def test_shared_settings_identical(self):
        differing = {"LOG_IDENTIFIER", "ENTRY_SCORE_THRESHOLD", "TRAILING_PROFIT_STAGE1", "TRAILING_PROFIT_STAGE2",
                     "TRAIL_ON_CLOSE", "EARLY_LOCK_STEPS",
                     "EARLY_ENTRY_SCORE_THRESHOLD", "EARLY_ENTRY_BEFORE", "_VARIANT", "_cli"}
        a, b = vars(MODULES["v28"]), vars(MODULES["v30"])
        for key in sorted(set(a) - differing):
            value = a[key]
            if key.startswith("__") or callable(value) or isinstance(value, type(os)):
                continue
            with self.subTest(setting=key):
                other = b[key]
                if isinstance(value, (set, frozenset)) and isinstance(other, (set, frozenset)):
                    # A set's repr order can differ between runs; compare the members.
                    self.assertEqual(sorted(map(repr, value)), sorted(map(repr, other)))
                else:
                    self.assertEqual(repr(value), repr(other))

    def test_unknown_variant_rejected(self):
        from strategy import variants

        with self.assertRaises(ValueError):
            variants.load("../evil")
        with self.assertRaises(ModuleNotFoundError):
            variants.load("v99")


LADDER_S1 = [(30, 10), (50, 45), (60, 55)]
LADDER_S2 = [(25, 20), (40, 35)]


class TrailingStopTests(StrategyTestCase):
    def patched(self, m):
        return mock.patch.multiple(
            m, TRAILING_PROFIT_STAGE1=LADDER_S1, TRAILING_PROFIT_STAGE2=LADDER_S2, TRAILING_PROFIT_STAGE2_TIME="10:30"
        )

    def test_no_change_below_first_rung(self):
        for m in self.each_module():
            with self.patched(m):
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 29.95, 75.0), 75.0)

    def test_highest_reached_rung_wins(self):
        for m in self.each_module():
            with self.patched(m):
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 30.0, 75.0), 110.0)
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 55.0, 75.0), 145.0)
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 99.0, 75.0), 155.0)

    def test_never_lowers_an_existing_stop(self):
        for m in self.each_module():
            with self.patched(m):
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 30.0, 130.0), 130.0)

    def test_stage2_ladder_from_switch_time(self):
        for m in self.each_module():
            with self.patched(m):
                before = pd.Timestamp("2026-10-14 10:29")
                at_switch = pd.Timestamp("2026-10-14 10:30")
                self.assertIs(m.get_active_trailing_stages(before), LADDER_S1)
                self.assertIs(m.get_active_trailing_stages(at_switch), LADDER_S2)
                self.assertIs(m.get_active_trailing_stages(None), LADDER_S1)
                # 25 pts is below stage 1's first rung but reaches stage 2's.
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 25.0, 75.0, before), 75.0)
                self.assertEqual(m.get_trailing_stop_for_profit(100.0, 25.0, 75.0, at_switch), 120.0)

    def test_status_lists_triggered_rungs(self):
        for m in self.each_module():
            with self.patched(m):
                self.assertEqual(m.get_trailing_profit_status(10.0), "")
                self.assertEqual(m.get_trailing_profit_status(52.0), "S1:1:30->10,S1:2:50->45")
                self.assertEqual(m.get_trailing_profit_status(26.0, "11:00"), "S2:1:25->20")

    def test_stage2_peak_only_counts_after_switch(self):
        for m in self.each_module():
            with self.patched(m):
                self.assertIsNone(m.update_stage2_peak(None, 150.0, "10:00"))
                self.assertEqual(m.update_stage2_peak(None, 150.0, "10:31"), 150.0)
                self.assertEqual(m.update_stage2_peak(160.0, 150.0, "10:31"), 160.0)
                self.assertEqual(m.get_trailing_peak_points(100.0, 170.0, 150.0, "10:31"), 50.0)
                self.assertEqual(m.get_trailing_peak_points(100.0, 170.0, None, "10:31"), 0.0)
                self.assertEqual(m.get_trailing_peak_points(100.0, 170.0, 150.0, "10:00"), 70.0)


class EarlyLockTests(StrategyTestCase):
    def test_off_without_steps(self):
        for m in self.each_module():
            with mock.patch.multiple(m, EARLY_LOCK_STEPS=[]):
                self.assertEqual(m.early_lock_stop(153.4, 200.0, 128.4), 128.4)

    def test_breakeven_once_high_reaches_trigger(self):
        for m in self.each_module():
            with mock.patch.multiple(m, EARLY_LOCK_STEPS=[(25.0, 0.0)]):
                # 11 Dec v30 PE: entry 153.40, high 178.55 (+25.15) -> stop at entry
                self.assertEqual(m.early_lock_stop(153.4, 178.55, 128.4), 153.4)
                self.assertEqual(m.early_lock_stop(153.4, 178.4, 128.4), 153.4)    # exactly +25
                self.assertEqual(m.early_lock_stop(153.4, 178.35, 128.4), 128.4)   # +24.95: not yet
                self.assertEqual(m.early_lock_stop(153.4, 190.0, 168.4), 168.4)    # never lowers a ladder stop
                self.assertEqual(m.early_lock_stop(0.0, 190.0, 0.0), 0.0)          # no entry price

    def test_two_steps(self):
        for m in self.each_module():
            for steps in ([(20.0, 0.0), (25.0, 5.0)], [(25.0, 5.0), (20.0, 0.0)]):   # order does not matter
                with mock.patch.multiple(m, EARLY_LOCK_STEPS=steps):
                    self.assertEqual(m.early_lock_stop(100.0, 119.95, 75.0), 75.0)     # +19.95: not yet
                    self.assertEqual(m.early_lock_stop(100.0, 120.0, 75.0), 100.0)     # +20 -> entry
                    self.assertEqual(m.early_lock_stop(100.0, 124.95, 100.0), 100.0)
                    self.assertEqual(m.early_lock_stop(100.0, 125.0, 100.0), 105.0)    # +25 -> +5
                    self.assertEqual(m.early_lock_stop(100.0, 140.0, 75.0), 105.0)     # both at once
                    self.assertEqual(m.early_lock_stop(100.0, 140.0, 115.0), 115.0)    # ladder stop kept
                    self.assertEqual(m.trailing_exit_step(100.0, 100.0), "early lock 20->0")
                    self.assertEqual(m.trailing_exit_step(100.0, 105.0), "early lock 25->5")

    def test_lock_points_and_tick_rounding(self):
        for m in self.each_module():
            with mock.patch.multiple(m, EARLY_LOCK_STEPS=[(25.0, 5.0)]):
                self.assertEqual(m.early_lock_stop(153.42, 180.0, 128.4), 158.4)

    def test_exit_step_label(self):
        for m in self.each_module():
            with mock.patch.multiple(m, EARLY_LOCK_STEPS=[(25.0, 0.0)]):
                self.assertEqual(m.trailing_exit_step(153.4, 153.4), "early lock 25->0")


class EarlyEntryScoreTests(StrategyTestCase):
    def test_stricter_only_before_cutoff(self):
        ist = lambda hm: pd.Timestamp(f"2026-12-11 {hm}", tz="Asia/Kolkata")
        for m in self.each_module():
            with mock.patch.multiple(m, ENTRY_SCORE_THRESHOLD=5, EARLY_ENTRY_SCORE_THRESHOLD=6, EARLY_ENTRY_BEFORE="09:30"):
                self.assertEqual(m.entry_score_needed(ist("09:15")), 6)
                self.assertEqual(m.entry_score_needed(ist("09:29")), 6)
                self.assertEqual(m.entry_score_needed(ist("09:30")), 5)
                self.assertEqual(m.entry_score_needed(ist("10:45")), 5)
                self.assertEqual(m.entry_score_needed(None), 5)
                self.assertIn("need=6", m.entry_check_line(ist("09:20"), 1, 5, 2, True, False, 120, 90, "SKIP"))
                self.assertIn("need=5", m.entry_check_line(ist("09:35"), 1, 5, 2, True, False, 120, 90, "BUY"))
            with mock.patch.multiple(m, ENTRY_SCORE_THRESHOLD=5, EARLY_ENTRY_SCORE_THRESHOLD=0):
                self.assertEqual(m.entry_score_needed(ist("09:15")), 5)


class EntryStopTests(StrategyTestCase):
    def test_fixed_points_below_entry(self):
        for m in self.each_module():
            with mock.patch.object(m, "FIXED_SL_POINTS", 25):
                self.assertEqual(m.get_entry_stop_price(165.15), 140.15)
                self.assertEqual(m.get_entry_stop_price(100.0), 75.0)

    def test_floors_at_one_tick(self):
        for m in self.each_module():
            with mock.patch.object(m, "FIXED_SL_POINTS", 25):
                self.assertEqual(m.get_entry_stop_price(10.0), 0.05)

    def test_invalid_entry_or_disabled_sl(self):
        for m in self.each_module():
            with mock.patch.object(m, "FIXED_SL_POINTS", 25):
                self.assertEqual(m.get_entry_stop_price(0), 0.0)
                self.assertEqual(m.get_entry_stop_price(None), 0.0)
            with mock.patch.object(m, "FIXED_SL_POINTS", 0):
                self.assertEqual(m.get_entry_stop_price(100.0), 0.05)  # 0 stop, then floored by round_to_tick

    def test_round_to_tick(self):
        for m in self.each_module():
            self.assertEqual(m.round_to_tick(100.03), 100.05)
            self.assertEqual(m.round_to_tick(100.02), 100.0)
            self.assertEqual(m.round_to_tick(0), 0.05)


class GapAndContextTests(StrategyTestCase):
    def test_gap_pct(self):
        for m in self.each_module():
            self.assertAlmostEqual(m.calculate_gap_pct(25250.0, 25000.0), 1.0)
            self.assertAlmostEqual(m.calculate_gap_pct(24900.0, 25000.0), -0.4)
            self.assertIsNone(m.calculate_gap_pct(25000.0, 0))
            self.assertIsNone(m.calculate_gap_pct(0, 25000.0))

    def test_gap_entry_policy(self):
        base = pd.Timestamp("2026-10-14 09:15", tz="Asia/Kolkata")
        delayed = pd.Timestamp("2026-10-14 09:31", tz="Asia/Kolkata")
        for m in self.each_module():
            with mock.patch.multiple(m, MTF_MODE="MANUAL", GAP_DELAY_THRESHOLD_PCT=0.40, GAP_DELAY_ENTRY_TIME="09:30"):
                self.assertEqual(m.apply_gap_entry_policy(None, base, "2026-10-14"), base)
                self.assertEqual(m.apply_gap_entry_policy(0.39, base, "2026-10-14"), base)
                self.assertEqual(m.apply_gap_entry_policy(0.40, base, "2026-10-14"), delayed)
                self.assertEqual(m.apply_gap_entry_policy(-0.75, base, "2026-10-14"), delayed)
                late_start = pd.Timestamp("2026-10-14 10:00", tz="Asia/Kolkata")
                self.assertEqual(m.apply_gap_entry_policy(1.2, late_start, "2026-10-14"), late_start)

    def test_auto_mtf_interval_from_gap(self):
        for m in self.each_module():
            with mock.patch.multiple(m, MTF_MODE="AUTO", MTF_INTERVAL="5min", GAP_CONFIRMATION_THRESHOLD_PCT=0.20):
                self.assertEqual(m.set_mtf_interval_from_gap(0.1), "1min")
                self.assertEqual(m.set_mtf_interval_from_gap(-0.3), "5min")
                self.assertEqual(m.set_mtf_interval_from_gap(None), "5min")
            with mock.patch.multiple(m, MTF_MODE="MANUAL", MTF_INTERVAL="5min"):
                self.assertEqual(m.set_mtf_interval_from_gap(0.1), "5min")

    def test_market_context_gap_and_cpr(self):
        day = pd.DataFrame({
            "spot_open": [25100.0, 25120.0], "spot_high": [25150.0, 25200.0],
            "spot_low": [25050.0, 25080.0], "spot_close": [25120.0, 25180.0],
        })
        for m in self.each_module():
            ctx = m.build_market_context(day, prev_high=25100.0, prev_low=24900.0, prev_close=25000.0)
            self.assertEqual(ctx["gap_type"], "GAP_UP")
            self.assertEqual(ctx["gap_points"], 100.0)
            self.assertAlmostEqual(ctx["gap_pct"], 0.4)
            self.assertEqual(ctx["nifty_change"], "+180 pts (+0.72%)")
            self.assertEqual((ctx["cpr_pivot"], ctx["cpr_bc"], ctx["cpr_tc"]), (25000.0, 25000.0, 25000.0))
            self.assertEqual(ctx["cpr_type"], "NARROW")
            self.assertEqual(m.build_market_context(None)["gap_type"], "")

    def test_market_context_prefers_true_day_open(self):
        # The merged table starts at 09:19; the backtest stores the true 09:15 open in attrs.
        day = pd.DataFrame({
            "spot_open": [22620.95], "spot_high": [22718.0], "spot_low": [22546.0], "spot_close": [22603.0],
        })
        day.attrs.update(nifty_day_open=22690.45, nifty_day_high=22760.0, nifty_day_low=22540.0)
        for m in self.each_module():
            ctx = m.build_market_context(day, prev_high=22800.0, prev_low=22600.0, prev_close=22776.0)
            self.assertEqual(ctx["nifty_open"], 22690)
            self.assertEqual((ctx["nifty_high"], ctx["nifty_low"]), (22760, 22540))
            self.assertAlmostEqual(ctx["gap_pct"], (22690 - 22776) / 22776 * 100)  # -0.38%, not -0.68%
            self.assertLess(abs(ctx["gap_pct"]), m.GAP_DELAY_THRESHOLD_PCT)  # so no 09:31 delay
            day_without = day.copy()
            day_without.attrs = {}
            self.assertEqual(m.build_market_context(day_without, prev_close=22776.0)["nifty_open"], 22621)


class BacktestCostsTests(StrategyTestCase):
    def test_slippage(self):
        for m in self.each_module():
            with mock.patch.multiple(m, BACKTEST_ENTRY_SLIPPAGE_POINTS=1.0, BACKTEST_EXIT_SLIPPAGE_POINTS=1.0):
                self.assertEqual(m.apply_backtest_entry_slippage(108.30), 109.30)
                self.assertEqual(m.apply_backtest_exit_slippage(83.30), 82.30)
                self.assertEqual(m.apply_backtest_exit_slippage(0.50), 0.05)  # never below one tick
                self.assertEqual(m.apply_backtest_entry_slippage(0), 0)

    def test_round_trip_charges_match_hand_calculation(self):
        # Buy 65 @ 100, sell 65 @ 125: buy 6,500, sell 8,125, turnover 14,625.
        rates = dict(OPTION_BROKERAGE_PER_ORDER_RS=20.0, OPTION_STT_SELL_PCT=0.15, OPTION_EXCHANGE_TXN_PCT=0.03503,
                     OPTION_SEBI_PER_CRORE_RS=10.0, OPTION_STAMP_BUY_PCT=0.003, OPTION_GST_PCT=18.0)
        brokerage, stt = 40.0, 8125 * 0.0015
        exchange, sebi, stamp = 14625 * 0.0003503, 14625 * 10 / 1e7, 6500 * 0.00003
        gst = (brokerage + exchange + sebi) * 0.18
        expected = brokerage + stt + exchange + sebi + stamp + gst  # ~65.6
        for m in self.each_module():
            with mock.patch.multiple(m, **rates):
                c = m.option_round_trip_charges(100.0, 125.0, 65)
            self.assertEqual(c["brokerage"], 40.0)
            self.assertAlmostEqual(c["stt"], stt, places=2)
            self.assertAlmostEqual(c["total"], expected, delta=0.03)
            self.assertAlmostEqual(c["total"], sum(v for k, v in c.items() if k != "total"), places=6)

    def test_web_app_charges_match_engine(self):
        # scripts/option_charges.py (used by the web app for older files) copies the
        # engine's rates and formula; this fails if one changes without the other.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from scripts import option_charges as oc
        names = ["OPTION_BROKERAGE_PER_ORDER_RS", "OPTION_STT_SELL_PCT", "OPTION_EXCHANGE_TXN_PCT",
                 "OPTION_SEBI_PER_CRORE_RS", "OPTION_STAMP_BUY_PCT", "OPTION_GST_PCT"]
        for m in self.each_module():
            self.assertEqual({n: getattr(oc, n) for n in names}, {n: getattr(m, n) for n in names})
            for entry, exit_, qty in [(100.0, 125.0, 65), (198.70, 212.35, 65), (194.30, 150.05, 130), (0, 0, 65)]:
                self.assertEqual(oc.option_round_trip_charges(entry, exit_, qty), m.option_round_trip_charges(entry, exit_, qty))

    def test_no_charges_without_a_trade(self):
        for m in self.each_module():
            self.assertEqual(m.option_round_trip_charges(0, 0, 65)["total"], 0.0)


class ExecutionProfitLockTests(StrategyTestCase):
    SETTINGS = dict(ENABLE_PROFIT_LOCK=True, PROFIT_LOCK_TRIGGER_RS=2500, PROFIT_LOCK_PERCENT=0.70,
                    PROFIT_LOCK_AFTER_TRADE_NO=1)

    def run_lock(self, m, armed_level, realized, completed, has_open_trade):
        state = dict(profit_lock_active=armed_level is not None, profit_lock_level=armed_level or 0.0,
                     committed_profit_lock_active=False, committed_profit_lock_level=0.0)
        with mock.patch.multiple(m, **self.SETTINGS, **state), mock.patch("builtins.print"):
            return m.execution_profit_lock_hit(realized, completed, has_open_trade), m.profit_lock_level

    def test_lock_armed_from_open_mtm_does_not_stop_open_trade(self):
        # 20 Nov v28 paper: the replay armed the lock at total MTM ~2617 (level ~1832) during
        # trade 2; realized was only 627.25, and the session must keep managing the trade.
        for m in self.each_module():
            self.assertEqual(self.run_lock(m, 1832.0, 627.25, 1, True), (False, 1832.0))

    def test_lock_stops_once_flat_at_or_below_level(self):
        for m in self.each_module():
            self.assertTrue(self.run_lock(m, 1832.0, 1500.0, 2, False)[0])
            self.assertFalse(self.run_lock(m, 1832.0, 2275.0, 2, False)[0])

    def test_arms_on_realized_after_first_trade(self):
        for m in self.each_module():
            self.assertEqual(self.run_lock(m, None, 3000.0, 1, False), (False, 2100.0))
            self.assertEqual(self.run_lock(m, None, 3000.0, 0, False), (False, 0.0))   # no completed trade
            with mock.patch.object(m, "ENABLE_PROFIT_LOCK", False):
                self.assertFalse(m.execution_profit_lock_hit(0.0, 5, False))


class ReplayProfitLockTests(StrategyTestCase):
    """A rebuild's profit-lock arming is kept only once every trade it replayed was
    really bought; a phantom rebuild trade must not arm the lock for the session."""

    CLEAN = dict(profit_lock_active=False, profit_lock_level=0.0,
                 committed_profit_lock_active=False, committed_profit_lock_level=0.0)

    def test_promotes_only_when_all_replayed_trades_were_bought(self):
        for m in self.each_module():
            replay = {"active": True, "level": 1832.0, "event_ids": ["CE|t1|A", "PE|t2|B"]}
            with mock.patch.multiple(m, **self.CLEAN), mock.patch("builtins.print"):
                self.assertFalse(m.promote_replay_profit_lock(replay, {"CE|t1|A"}))   # PE|t2 phantom
                m.restore_committed_profit_lock()
                self.assertEqual((m.profit_lock_active, m.profit_lock_level), (False, 0.0))
                self.assertTrue(m.promote_replay_profit_lock(replay, {"CE|t1|A", "PE|t2|B"}))
                m.restore_committed_profit_lock()
                self.assertEqual((m.profit_lock_active, m.profit_lock_level), (True, 1832.0))

    def test_unarmed_replay_and_committed_lock_are_left_alone(self):
        for m in self.each_module():
            with mock.patch.multiple(m, **self.CLEAN), mock.patch("builtins.print"):
                self.assertFalse(m.promote_replay_profit_lock({"active": False, "level": 0.0, "event_ids": []}, set()))
                self.assertFalse(m.promote_replay_profit_lock(None, set()))
                m.committed_profit_lock_active, m.committed_profit_lock_level = True, 2100.0
                # An armed lock keeps its level, as in the backtest.
                self.assertFalse(m.promote_replay_profit_lock({"active": True, "level": 3000.0, "event_ids": []}, set()))
                self.assertEqual(m.committed_profit_lock_level, 2100.0)

    def test_realized_arming_is_committed(self):
        for m in self.each_module():
            with mock.patch.multiple(m, **self.CLEAN, ENABLE_PROFIT_LOCK=True, PROFIT_LOCK_TRIGGER_RS=2500,
                                     PROFIT_LOCK_PERCENT=0.70, PROFIT_LOCK_AFTER_TRADE_NO=1),                     mock.patch("builtins.print"):
                m.execution_profit_lock_hit(3000.0, 1, False)
                m.profit_lock_active, m.profit_lock_level = False, 0.0   # a rebuild resets working state
                m.restore_committed_profit_lock()
                self.assertEqual((m.profit_lock_active, m.profit_lock_level), (True, 2100.0))

    def test_replay_trade_event_ids(self):
        for m in self.each_module():
            trades = pd.DataFrame([{"side": "CE", "entry_time": "2026-12-04 09:25:00+05:30", "option_symbol": "nifty1ce"}])
            trades.attrs["open_position"] = {"side": "PE", "entry_time": "2026-12-04 10:00:00+05:30", "option_symbol": "NIFTY1PE"}
            self.assertEqual(m.replay_trade_event_ids(trades), [
                "CE|2026-12-04 09:25:00+05:30|NIFTY1CE", "PE|2026-12-04 10:00:00+05:30|NIFTY1PE"])
            self.assertEqual(m.replay_trade_event_ids(pd.DataFrame()), [])


class StrikeSwitchReplayTests(StrategyTestCase):
    """25 Nov 2026: a strike switch replayed the morning on the new strike and
    reported trades the bot never took (25850CE "bought" at 09:39 at 199.75)."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-11-25 {hhmmss}", tz="Asia/Kolkata")

    def test_floor_is_the_switch_candle_and_only_moves_forward(self):
        for m in self.each_module():
            # 10:40:21 switch selected from the completed 10:39 spot candle.
            floor = m.strike_switch_entry_floor(self.ist("10:39:00"))
            self.assertEqual(floor, self.ist("10:39:00"))
            self.assertEqual(m.strike_switch_entry_floor(self.ist("11:00:00"), floor), self.ist("11:00:00"))
            self.assertEqual(m.strike_switch_entry_floor(self.ist("10:20:00"), floor), floor)
            self.assertEqual(m.strike_switch_entry_floor(None, floor), floor)
            self.assertIsNone(m.strike_switch_entry_floor(None, None))
            # A tick-time fallback is floored to its minute; naive times are IST.
            self.assertEqual(m.strike_switch_entry_floor(pd.Timestamp("2026-11-25 09:15:59")), self.ist("09:15:00"))

    def test_floor_keeps_rebuild_from_entering_before_the_switch(self):
        for m in self.each_module():
            start = m.strike_switch_entry_floor(self.ist("10:39:00"), self.ist("09:00:00"))
            self.assertGreater(start, self.ist("09:39:00"))   # the phantom 09:39 entry is skipped

    def test_replayed_trade_without_buy_is_stale(self):
        session_start = self.ist("09:00:00")
        with_age = dict(MAX_ENTRY_SIGNAL_AGE_SECONDS=150)
        for m in self.each_module():
            with mock.patch.multiple(m, **with_age):
                now = self.ist("10:40:21")
                self.assertTrue(m.is_stale_unannounced_trade(self.ist("09:39:00"), now, session_start, False))
                # Same trade, but its BUY was emitted live: a real trade.
                self.assertFalse(m.is_stale_unannounced_trade(self.ist("09:39:00"), now, session_start, True))
                # Entered on the latest candle: not stale.
                self.assertFalse(m.is_stale_unannounced_trade(self.ist("10:39:00"), now, session_start, False))
                # Entry before the session started (restart recovery) is left alone.
                self.assertFalse(m.is_stale_unannounced_trade(self.ist("09:20:00"), now, self.ist("10:00:00"), False))
                self.assertFalse(m.is_stale_unannounced_trade(None, now, session_start, False))


class BrokerExitReportFieldsTests(StrategyTestCase):
    """2 Dec 2026 live trade 2 closed by the raised broker stop (176.90 -> 221.75)
    and its row had no option_token, emergency_sl_price, strategy exit price,
    exit slippage or exit MTF label."""

    def entry(self, **kw):
        e = {"option_token": 10942978, "signal_option_price": 199.7, "entry_price_theoretical": 199.7,
             "emergency_sl_price": 176.8, "emergency_sl_trigger_price": 221.75, "trailing_stop_price": 221.75}
        e.update(kw)
        return e

    def test_trailing_stop_fill_reports_stop_level_and_slippage(self):
        for m in self.each_module():
            f = m.broker_exit_report_fields(self.entry(), "TRAILING_STOP_HIT", 201.75, 221.75, "BEARISH_5M")
            self.assertEqual(f["option_token"], 10942978)
            self.assertEqual(f["emergency_sl_price"], 176.8)
            self.assertEqual(f["exit_price_strategy"], 221.75)
            self.assertEqual(f["exit_signal_option_price"], 221.75)
            self.assertAlmostEqual(f["slippage_exit_points"], 0.0)
            self.assertAlmostEqual(f["slippage_total_points"], 2.05, places=2)
            self.assertEqual(f["mtf_exit_label"], "BEARISH_5M")

    def test_emergency_sl_uses_trigger_and_fill_below_it_is_negative_slippage(self):
        for m in self.each_module():
            f = m.broker_exit_report_fields(self.entry(emergency_sl_trigger_price=176.9, trailing_stop_price=176.8),
                                            "EMERGENCY_SL_HIT", 201.75, 175.0)
            self.assertEqual(f["exit_price_strategy"], 176.9)
            self.assertAlmostEqual(f["slippage_exit_points"], -1.9, places=2)

    def test_manual_exit_has_no_strategy_price_and_missing_token_is_blank(self):
        for m in self.each_module():
            f = m.broker_exit_report_fields(self.entry(option_token=None), "MANUAL_OR_EXTERNAL_EXIT", 201.75, 210.0)
            self.assertTrue(math.isnan(f["exit_price_strategy"]))
            self.assertTrue(math.isnan(f["slippage_exit_points"]))
            self.assertTrue(math.isnan(f["slippage_total_points"]))
            self.assertTrue(math.isnan(f["option_token"]))


class TradeHighAndTrailingStepTests(StrategyTestCase):
    """How high a trade ran before its exit, when, and which trailing step it exited on."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-12-02 {hhmmss}", tz="Asia/Kolkata")

    def test_merge_trade_high_keeps_time_of_first_reach(self):
        for m in self.each_module():
            self.assertEqual(m.merge_trade_high(204.0, "09:45", 204.9, "09:47"), (204.9, "09:47"))
            self.assertEqual(m.merge_trade_high(204.9, "09:47", 204.9, "09:48"), (204.9, "09:47"))
            self.assertEqual(m.merge_trade_high(204.9, "09:47", 200.0, "09:49"), (204.9, "09:47"))

    def test_high_fields_points_and_giveback(self):
        for m in self.each_module():
            # 2 Dec v28 backtest trade 2: 199.70 -> high 236.90 at 10:51 -> exit 224.70.
            t = m.fill_trade_high_fields({"entry_price": 199.7, "exit_price": 224.7, "high_during_trade": 236.9,
                                          "high_time": self.ist("10:51:00"), "entry_time": self.ist("10:11:00")})
            self.assertAlmostEqual(t["high_points"], 37.2, places=2)
            self.assertAlmostEqual(t["giveback_points"], 12.2, places=2)
            self.assertEqual(t["high_time"], self.ist("10:51:00"))

    def test_trade_that_never_rose_has_high_at_entry(self):
        for m in self.each_module():
            t = m.fill_trade_high_fields({"entry_price": 198.0, "exit_price": 190.0, "high_during_trade": 198.0,
                                          "entry_time": self.ist("09:39:00")})
            self.assertEqual(t["high_points"], 0.0)
            self.assertEqual(t["high_time"], self.ist("09:39:00"))

    def test_exit_fill_above_tracked_high_becomes_the_high(self):
        for m in self.each_module():
            t = m.fill_trade_high_fields({"entry_price": 194.3, "exit_price": 206.0, "high_during_trade": 204.9,
                                          "high_time": self.ist("09:47:00"), "exit_time": self.ist("09:52:00")})
            self.assertEqual(t["high_during_trade"], 206.0)
            self.assertEqual(t["high_time"], self.ist("09:52:00"))
            self.assertEqual(t["giveback_points"], 0.0)

    def test_trailing_step_from_stop(self):
        stage1 = [(30, 10), (40, 35), (50, 45)]
        stage2 = [(25, 20), (30, 25), (40, 35)]
        for m in self.each_module():
            with mock.patch.multiple(m, TRAILING_PROFIT_STAGE1=stage1, TRAILING_PROFIT_STAGE2=stage2,
                                     TRAILING_PROFIT_STAGE2_TIME="10:30"):
                # Live 2 Dec trade 2: fill 201.75, broker stop 221.75 at 10:48 -> stage2 25->20.
                self.assertEqual(m.trailing_exit_step(201.75, 221.75, self.ist("10:48:20")), "stage2 25->20")
                self.assertEqual(m.trailing_exit_step(199.7, 224.7, self.ist("10:52:00")), "stage2 30->25")
                # A stage-1 lock still in force after the switch.
                self.assertEqual(m.trailing_exit_step(200.0, 210.0, self.ist("10:45:00")), "stage1 30->10")
                # Before 10:30 the stage-1 ladder is read first: 40->35 exists in both.
                self.assertEqual(m.trailing_exit_step(200.0, 235.0, self.ist("10:10:00")), "stage1 40->35")
                self.assertEqual(m.trailing_exit_step(200.0, 235.0, self.ist("10:40:00")), "stage2 40->35")
                self.assertEqual(m.trailing_exit_step(200.0, 222.0, self.ist("10:40:00")), "locked +22.00")
                self.assertEqual(m.trailing_exit_step(0, 222.0), "")

    def test_step_only_for_trailing_exits_and_kept_when_recorded(self):
        for m in self.each_module():
            self.assertEqual(m.fill_trailing_exit_step({"exit_reason": "LOW_MFE_EXIT", "entry_price": 198.0,
                                                        "exit_price": 195.9})["trailing_step"], "")
            t = m.fill_trailing_exit_step({"exit_reason": "TRAILING_STOP_HIT", "trailing_step": "stage2 25->20",
                                           "entry_price": 201.75, "exit_price": 221.0})
            self.assertEqual(t["trailing_step"], "stage2 25->20")

    def test_broker_stop_exit_reports_step_against_fill(self):
        for m in self.each_module():
            with mock.patch.multiple(m, TRAILING_PROFIT_STAGE2=[(25, 20), (30, 25)], TRAILING_PROFIT_STAGE2_TIME="10:30"):
                f = m.broker_exit_report_fields({"emergency_sl_trigger_price": 221.75, "signal_option_price": 199.7},
                                                "TRAILING_STOP_HIT", 201.75, 221.75, "BEARISH_5M", self.ist("10:48:20"))
                self.assertEqual(f["trailing_step"], "stage2 25->20")

    def test_exit_log_suffix(self):
        for m in self.each_module():
            s = m.format_trade_high({"entry_price": 201.75, "exit_price": 221.75, "high_during_trade": 228.9,
                                     "high_time": self.ist("10:47:31"), "exit_reason": "TRAILING_STOP_HIT",
                                     "trailing_step": "stage2 25->20"})
            self.assertEqual(s, " high=228.90 at 10:47:31 (+27.15 pts, gave back 7.15) step=stage2 25->20")


class AfterExitCandleParityTests(StrategyTestCase):
    """After an exit the backtest counts everything from the exit candle. 2 Dec 2026:
    live counted the re-entry cooldown from the 09:52:00 broker fill (skipped 09:55),
    and v30 paper picked a strike from the 10:16 close after a 10:17:48 tick exit."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-12-02 {hhmmss}", tz="Asia/Kolkata")

    def test_exit_candle_is_the_minute_of_the_strategy_exit(self):
        for m in self.each_module():
            self.assertEqual(m.exit_candle_ts(self.ist("09:51:00")), self.ist("09:51:00"))
            self.assertEqual(m.exit_candle_ts(self.ist("10:17:48")), self.ist("10:17:00"))
            self.assertEqual(m.exit_candle_ts(pd.Timestamp("2026-12-02 10:17:48")), self.ist("10:17:00"))
            self.assertIsNone(m.exit_candle_ts(None))

    def test_reentry_cooldown_starts_from_exit_candle(self):
        for m in self.each_module():
            # Candle-close exit on 09:51: first entry candle 09:55, as in the backtest.
            start = m.after_exit_tracking_start(self.ist("09:51:00"), 3)
            self.assertEqual(start, self.ist("09:54:01"))
            self.assertLess(start, self.ist("09:55:00"))
            # Tick exit at 10:17:48: first entry candle 10:21.
            self.assertEqual(m.after_exit_tracking_start(self.ist("10:17:48"), 3), self.ist("10:20:01"))
            self.assertIsNone(m.after_exit_tracking_start(None, 3))

    def test_strike_pick_only_from_candles_after_the_exit_candle(self):
        for m in self.each_module():
            exit_candle = m.exit_candle_ts(self.ist("10:17:48"))
            self.assertFalse(m.strike_selection_allowed_after_exit(self.ist("10:16:00"), exit_candle))
            self.assertFalse(m.strike_selection_allowed_after_exit(self.ist("10:17:00"), exit_candle))
            self.assertTrue(m.strike_selection_allowed_after_exit(self.ist("10:18:00"), exit_candle))
            self.assertTrue(m.strike_selection_allowed_after_exit(self.ist("10:16:00"), None))
            self.assertTrue(m.strike_selection_allowed_after_exit(None, exit_candle))

    def test_same_symbol_cooldown_compares_signal_candle_with_exit_candle(self):
        for m in self.each_module():
            with mock.patch.object(m, "BLOCK_SAME_SYMBOL_REENTRY_WITHIN_MINUTES", 5):
                state = {}
                m.register_symbol_exit_cooldown(state, "NIFTY26D0825650PE", self.ist("09:51:00"), 195.9)
                # Backtest blocks signal candles <= 09:56; the old wall-clock check let 09:55 in.
                self.assertTrue(m.is_same_symbol_reentry_blocked(state, "nifty26d0825650pe", self.ist("09:55:00")))
                self.assertTrue(m.is_same_symbol_reentry_blocked(state, "NIFTY26D0825650PE", self.ist("09:56:00")))
                self.assertFalse(m.is_same_symbol_reentry_blocked(state, "NIFTY26D0825650PE", self.ist("09:57:00")))
                self.assertFalse(m.is_same_symbol_reentry_blocked(state, "NIFTY26D0825600PE", self.ist("09:55:00")))
                # Tick exit 10:17:48 -> exit candle 10:17: blocked through 10:22.
                m.register_symbol_exit_cooldown(state, "NIFTY26D0825650PE", self.ist("10:17:48"))
                self.assertTrue(m.is_same_symbol_reentry_blocked(state, "NIFTY26D0825650PE", self.ist("10:22:00")))
                self.assertFalse(m.is_same_symbol_reentry_blocked(state, "NIFTY26D0825650PE", self.ist("10:23:00")))
                self.assertEqual(state["symbol_last_exit_price"]["NIFTY26D0825650PE"], 195.9)


class RebuildLastExitSeedTests(StrategyTestCase):
    """Paper/live rebuilds start after the last exit, so they are seeded with it for
    the backtest's same-symbol gates. 4 Dec 2026: unseeded, the replay opened a 09:54
    CE on the symbol exited at 09:37 (backtest blocked it) and paper stopped trading."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-12-04 {hhmmss}", tz="Asia/Kolkata")

    def test_no_exit_yet_gives_no_seed(self):
        for m in self.each_module():
            self.assertEqual(m.last_exit_replay_seed({}), (None, None, None))

    def test_seed_is_the_most_recent_exit(self):
        for m in self.each_module():
            state = {}
            m.register_symbol_exit_cooldown(state, "nifty26d0825650ce", self.ist("09:37:27"), 173.75)
            self.assertEqual(
                m.last_exit_replay_seed(state),
                ("NIFTY26D0825650CE", self.ist("09:37:00"), 173.75),
            )
            # A later exit on another symbol replaces it, like the backtest's last trade.
            m.register_symbol_exit_cooldown(state, "NIFTY26D0825500PE", self.ist("10:06:35"), 127.75)
            self.assertEqual(
                m.last_exit_replay_seed(state),
                ("NIFTY26D0825500PE", self.ist("10:06:00"), 127.75),
            )

    def test_seed_without_exit_price(self):
        for m in self.each_module():
            state = {}
            m.register_symbol_exit_cooldown(state, "NIFTY26D0825650CE", self.ist("09:37:00"))
            self.assertEqual(m.last_exit_replay_seed(state), ("NIFTY26D0825650CE", self.ist("09:37:00"), None))


class HeartbeatHelperTests(StrategyTestCase):
    """[HEARTBEAT] log line helpers. 4 Dec 2026 paper was silent 10:04-14:50."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-12-04 {hhmmss}", tz="Asia/Kolkata")

    def test_one_slot_per_interval_on_the_clock(self):
        for m in self.each_module():
            self.assertEqual(m.heartbeat_slot(self.ist("10:17:42"), 15), self.ist("10:15:00"))
            self.assertEqual(m.heartbeat_slot(self.ist("10:15:00"), 15), self.ist("10:15:00"))
            self.assertEqual(m.heartbeat_slot(self.ist("10:29:59"), 15), self.ist("10:15:00"))
            self.assertEqual(m.heartbeat_slot(self.ist("10:30:05"), 15), self.ist("10:30:00"))
            self.assertIsNone(m.heartbeat_slot(None, 15))

    def test_entry_check_gap(self):
        for m in self.each_module():
            # 4 Dec paper at 10:15: last check 09:54, newest candle 10:14 -> 20 min.
            self.assertEqual(m.entry_check_stale_minutes(self.ist("09:54:00"), self.ist("10:14:00")), 20.0)
            self.assertEqual(m.entry_check_stale_minutes(self.ist("10:14:00"), self.ist("10:14:00")), 0.0)
            self.assertIsNone(m.entry_check_stale_minutes(None, self.ist("10:14:00")))
            self.assertIsNone(m.entry_check_stale_minutes(self.ist("10:14:00"), None))

    def test_last_entry_check_covers_printed_and_pending(self):
        for m in self.each_module():
            with mock.patch.object(m, "_ENTRY_CHECK_PENDING", {}), mock.patch.object(m, "_ENTRY_CHECK_PRINTED", set()):
                self.assertIsNone(m.last_entry_check_ts())
                m._ENTRY_CHECK_PRINTED.update({self.ist("09:53:00"), self.ist("09:52:00")})
                self.assertEqual(m.last_entry_check_ts(), self.ist("09:53:00"))
                m._ENTRY_CHECK_PENDING[self.ist("09:54:00")] = "[ENTRY CHECK] 09:54 ..."
                self.assertEqual(m.last_entry_check_ts(), self.ist("09:54:00"))


class PeriodicStrikeRefreshTests(StrategyTestCase):
    """2 Dec 2026: the paper refresh ran on a ">= 60 s" wall-clock timer that
    drifted (10:10:55, 10:11:56, 10:13:00) and never checked the 10:11 close, so
    paper v28 missed the 10:11 25600PE entry that live and the backtest took."""

    @staticmethod
    def ist(hhmmss):
        return pd.Timestamp(f"2026-12-02 {hhmmss}", tz="Asia/Kolkata")

    def test_every_completed_candle_is_checked_whatever_the_wall_clock(self):
        for m in self.each_module():
            # Refreshed on the 10:10 candle at 10:11:56; the 10:11 candle completes
            # at 10:12:00. Due at once, though only 4 s of wall clock have passed.
            self.assertTrue(m.periodic_refresh_due(self.ist("10:10:00"), self.ist("10:11:00"), 1,
                                                   last_refresh_wall_ts=self.ist("10:11:56"), now=self.ist("10:12:00")))
            # Same candle already checked: not due, however much wall clock has passed.
            self.assertFalse(m.periodic_refresh_due(self.ist("10:11:00"), self.ist("10:11:00"), 1,
                                                    last_refresh_wall_ts=self.ist("10:12:00"), now=self.ist("10:12:59")))
            self.assertTrue(m.periodic_refresh_due(None, self.ist("10:11:00"), 1))

    def test_longer_interval_counts_candles(self):
        for m in self.each_module():
            self.assertFalse(m.periodic_refresh_due(self.ist("10:10:00"), self.ist("10:14:00"), 5))
            self.assertTrue(m.periodic_refresh_due(self.ist("10:10:00"), self.ist("10:15:00"), 5))

    def test_wall_clock_fallback_before_first_candle(self):
        for m in self.each_module():
            self.assertTrue(m.periodic_refresh_due(None, None, 1))
            self.assertFalse(m.periodic_refresh_due(None, None, 1, last_refresh_wall_ts=self.ist("09:15:10"), now=self.ist("09:15:40")))
            self.assertTrue(m.periodic_refresh_due(None, None, 1, last_refresh_wall_ts=self.ist("09:15:10"), now=self.ist("09:16:10")))

    def test_latest_candle_ts_reads_last_sorted_row(self):
        for m in self.each_module():
            rows = [{"ts": pd.Timestamp("2026-12-02 10:10:00")}, {"ts": pd.Timestamp("2026-12-02 10:11:00")}]
            self.assertEqual(m.latest_candle_ts(rows), self.ist("10:11:00"))
            self.assertIsNone(m.latest_candle_ts([]))
            self.assertIsNone(m.latest_candle_ts(None))


class LiveRebuildThrottleTests(StrategyTestCase):
    """25 Nov 2026: a full-day rebuild on every tick batch fell 20-45 min behind the ticks."""

    @staticmethod
    def row(hhmm, close):
        return {"ts": pd.Timestamp(f"2026-11-25 {hhmm}", tz="Asia/Kolkata"), "open": close,
                "high": close, "low": close, "close": close, "volume": 0.0}

    def state(self):
        return {"current_ce_token": 1, "current_pe_token": 2,
                "spot_rows": [self.row("09:15", 25700.0), self.row("09:16", 25710.0)],
                "ce_rows": [self.row("09:15", 240.0), self.row("09:16", 245.0)],
                "pe_rows": [self.row("09:15", 220.0), self.row("09:16", 215.0)]}

    def test_signature_tracks_candle_changes_only(self):
        for m in self.each_module():
            base = self.state()
            sig = m.candle_data_signature(base)
            self.assertEqual(m.candle_data_signature(self.state()), sig)       # same candles
            appended = self.state()
            appended["spot_rows"].append(self.row("09:17", 25720.0))           # new completed candle
            self.assertNotEqual(m.candle_data_signature(appended), sig)
            rewritten = self.state()
            rewritten["ce_rows"][-1] = self.row("09:16", 246.0)                # same minute, new close
            self.assertNotEqual(m.candle_data_signature(rewritten), sig)
            switched = self.state()
            switched.update(current_ce_token=3, ce_rows=[self.row("09:15", 199.0), self.row("09:16", 245.0)])
            self.assertNotEqual(m.candle_data_signature(switched), sig)       # strike switch reload
            self.assertEqual(len(m.candle_data_signature({})), 5)              # empty state is fine

    def test_rebuild_due_on_new_data_or_heartbeat(self):
        for m in self.each_module():
            self.assertTrue(m.live_rebuild_due("a", None, 100.0, None, 3))     # first rebuild
            self.assertTrue(m.live_rebuild_due("b", "a", 100.5, 100.0, 3))     # new candle data
            self.assertFalse(m.live_rebuild_due("a", "a", 101.0, 100.0, 3))    # quiet tick batch
            self.assertTrue(m.live_rebuild_due("a", "a", 103.0, 100.0, 3))     # heartbeat

    def test_tick_lag_seconds(self):
        for m in self.each_module():
            now = pd.Timestamp("2026-11-25 11:39:28", tz="Asia/Kolkata")
            # Kite exchange timestamps are naive IST: 11:01:06 handled at 11:39:28.
            self.assertEqual(m.tick_processing_lag_seconds(pd.Timestamp("2026-11-25 11:01:06"), now), 2302.0)
            self.assertEqual(m.tick_processing_lag_seconds(now + pd.Timedelta(seconds=2), now), 0.0)
            self.assertEqual(m.tick_processing_lag_seconds(None, now), 0.0)


class ShutdownPaperPositionTests(StrategyTestCase):
    """25 Nov 2026 v30: events were BUY/SELL/BUY/SELL, yet shutdown closed the rebuild's
    leftover 09:53 25900CE position at 281 for a fake +6201."""

    @staticmethod
    def event(kind, side="CE", symbol="NIFTY26D0125900CE", time="09:53"):
        return {"event_type": kind, "side": side, "option_symbol": symbol,
                "event_time": pd.Timestamp(f"2026-11-25 {time}", tz="Asia/Kolkata"), "option_price": 185.6}

    def test_open_only_when_a_buy_has_no_sell(self):
        for m in self.each_module():
            closed_day = [self.event("BUY", symbol="NIFTY26D0125850CE", time="09:39"), self.event("SELL"),
                          self.event("BUY"), self.event("SELL")]
            self.assertIsNone(m.confirmed_open_paper_buy(closed_day))
            self.assertIsNone(m.confirmed_open_paper_buy([]))
            self.assertIsNone(m.confirmed_open_paper_buy(None))
            open_day = closed_day + [self.event("BUY", side="PE", symbol="NIFTY26D0125900PE", time="11:05")]
            self.assertEqual(m.confirmed_open_paper_buy(open_day)["side"], "PE")

    def test_rebuilt_position_must_match_the_open_buy(self):
        for m in self.each_module():
            buy = self.event("BUY")
            self.assertTrue(m.paper_position_matches_buy({"side": "ce", "option_symbol": "nifty26d0125900ce"}, buy))
            self.assertTrue(m.paper_position_matches_buy({"side": "CE"}, buy))      # rebuild without a symbol
            self.assertFalse(m.paper_position_matches_buy({"side": "PE", "option_symbol": "NIFTY26D0125900PE"}, buy))
            self.assertFalse(m.paper_position_matches_buy({"side": "CE", "option_symbol": "NIFTY26D0125850CE"}, buy))
            self.assertFalse(m.paper_position_matches_buy(None, buy))


class SymbolHelperTests(StrategyTestCase):
    def test_extract_option_strike(self):
        for m in self.each_module():
            self.assertEqual(m.extract_option_strike("NIFTY26O1922700CE"), 22700)
            self.assertEqual(m.extract_option_strike("NIFTY2660923500PE"), 23500)
            self.assertEqual(m.extract_option_strike("nifty26n0925050pe"), 25050)
            self.assertEqual(m.extract_option_strike("NIFTY26NOVFUT"), 0)
            self.assertEqual(m.extract_option_strike(None), 0)

    def test_round_to_step(self):
        for m in self.each_module():
            self.assertEqual(m.round_to_step(25024.9, 50), 25000)
            self.assertEqual(m.round_to_step(25025.1, 50), 25050)
            with self.assertRaises(ValueError):
                m.round_to_step(25000, 0)

    def test_safe_number_parsing(self):
        for m in self.each_module():
            self.assertEqual(m.safe_float("12.5"), 12.5)
            self.assertEqual(m.safe_float(None, 7.0), 7.0)
            self.assertEqual(m.safe_float(float("nan"), 3.0), 3.0)
            self.assertEqual(m.safe_float("abc", 1.0), 1.0)
            self.assertEqual(m.safe_int("12.9"), 12)
            self.assertEqual(m.safe_int(None, 4), 4)

    def test_backtest_opening_spot_is_first_open_not_last_close(self):
        # 30 Nov 2026: the backtest started from the 15:29 close (25971 -> 25950 strike)
        # while live started at the open (25766); the first entry traded another strike.
        spot = pd.DataFrame({
            "ts": pd.to_datetime(["2026-11-30 09:16", "2026-11-30 09:15", "2026-11-30 15:29"]).tz_localize("Asia/Kolkata"),
            "open": [25790.0, 25785.7, 25960.0],
            "close": [25800.0, 25777.35, 25971.55],
        })
        for m in self.each_module():
            price, ts = m.backtest_opening_spot(spot)
            self.assertEqual((price, ts.strftime("%H:%M")), (25785.7, "09:15"))
            no_open = spot.drop(columns=["open"])
            self.assertEqual(m.backtest_opening_spot(no_open)[0], 25777.35)     # falls back to the close
            with self.assertRaises(ValueError):
                m.backtest_opening_spot(pd.DataFrame())


class ExpirySelectionTests(StrategyTestCase):
    """Expiry choice on an expiry day (TRADE_SAME_DAY_EXPIRY)."""

    EXPIRY_DAY = "2026-11-03"
    NEXT_EXPIRY = "2026-11-09"

    def instruments(self):
        rows = []
        token = 1000
        for expiry, code in ((self.EXPIRY_DAY, "26N03"), (self.NEXT_EXPIRY, "26N09")):
            for strike in (23750.0, 23800.0, 23850.0):
                for kind in ("CE", "PE"):
                    token += 1
                    rows.append({
                        "name": "NIFTY", "segment": "NFO-OPT", "instrument_type": kind,
                        "tradingsymbol": f"NIFTY{code}{int(strike)}{kind}", "instrument_token": token,
                        "strike": strike, "expiry": pd.Timestamp(expiry),
                    })
        return pd.DataFrame(rows)

    def select_live(self, m, trade_date, same_day):
        with mock.patch.multiple(m, TRADE_SAME_DAY_EXPIRY=same_day, RUN_MODE="BACKTEST", TRADE_DATE=trade_date,
                                 AUTO_SELECT_EXPIRY="", _LAST_AUTOSELECT_EXPIRY_LOG_KEY=None,
                                 _LAST_AUTOSELECT_SYMBOLS_LOG_KEY=None), \
                mock.patch.object(m, "get_instruments_df", return_value=self.instruments()), \
                mock.patch("builtins.print"):
            return m.auto_select_ce_pe_symbols(kite=None, spot_ltp=23810.0)

    def test_cutoff(self):
        import datetime as dt
        day = dt.date(2026, 11, 3)
        for m in self.each_module():
            with mock.patch.object(m, "TRADE_SAME_DAY_EXPIRY", True):
                self.assertEqual(m.option_expiry_cutoff(day), dt.date(2026, 11, 2))
            with mock.patch.object(m, "TRADE_SAME_DAY_EXPIRY", False):
                self.assertEqual(m.option_expiry_cutoff(day), day)

    def test_default_is_same_day(self):
        for m in self.each_module():
            self.assertTrue(m.TRADE_SAME_DAY_EXPIRY)

    def test_live_selection_on_expiry_day(self):
        for m in self.each_module():
            ce, pe, _, _ = self.select_live(m, self.EXPIRY_DAY, same_day=True)
            self.assertEqual((ce, pe), ("NIFTY26N0323800CE", "NIFTY26N0323800PE"))
            ce, pe, _, _ = self.select_live(m, self.EXPIRY_DAY, same_day=False)
            self.assertEqual((ce, pe), ("NIFTY26N0923800CE", "NIFTY26N0923800PE"))

    def test_live_selection_on_normal_day_unchanged(self):
        for m in self.each_module():
            for same_day in (True, False):
                ce, _, _, _ = self.select_live(m, "2026-11-02", same_day)
                self.assertEqual(ce, "NIFTY26N0323800CE")  # nearest expiry either way

    def test_backtest_csv_selection_on_expiry_day(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            for expiry, code in ((self.EXPIRY_DAY, "26N03"), (self.NEXT_EXPIRY, "26N09")):
                rows = [{
                    "timestamp": f"{self.EXPIRY_DAY}T09:15:00+05:30", "tradingsymbol": f"NIFTY{code}{s}{k}",
                    "strike": float(s), "option_type": k, "expiry": expiry,
                    "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1,
                } for s in (23750, 23800, 23850) for k in ("CE", "PE")]
                pd.DataFrame(rows).to_csv(Path(tmp) / f"nifty_weekly_{expiry}_{self.EXPIRY_DAY}.csv", index=False)
            spot = pd.DataFrame({"ts": [pd.Timestamp(f"{self.EXPIRY_DAY} 09:15", tz="Asia/Kolkata")], "close": [23810.0]})
            for m in self.each_module():
                for same_day, code in ((True, "26N03"), (False, "26N09")):
                    with mock.patch.multiple(m, TRADE_SAME_DAY_EXPIRY=same_day, OPTION_DAILY_DIR=Path(tmp), AUTO_SELECT_EXPIRY=""), \
                            mock.patch("builtins.print"):
                        ce, pe = m.select_downloaded_option_symbols(spot, self.EXPIRY_DAY)
                    with self.subTest(same_day=same_day):
                        self.assertEqual((ce, pe), (f"NIFTY{code}23800CE", f"NIFTY{code}23800PE"))


class ExpiryDayTradeLimitTests(StrategyTestCase):
    """EXPIRY_DAY_MAX_TRADES caps entries on an expiry day."""

    def make_files(self, tmp, names):
        from pathlib import Path

        for name in names:
            (Path(tmp) / name).write_text("timestamp\n", encoding="utf-8")

    def check(self, m, tmp, trade_date, kite=None, **settings):
        from pathlib import Path

        patches = dict(OPTION_DAILY_DIR=Path(tmp), _EXPIRY_DAY_CACHE={}, MAX_TRADES=2, EXPIRY_DAY_MAX_TRADES=1)
        patches.update(settings)
        with mock.patch.multiple(m, **patches), mock.patch.dict(vars(m), {"kite": kite}), mock.patch("builtins.print"):
            return m.is_expiry_day(trade_date), m.get_effective_max_trades(trade_date)

    def test_downloaded_files_decide(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.make_files(tmp, ["nifty_weekly_2026-11-03_2026-11-03.csv", "nifty_weekly_2026-11-09_2026-11-03.csv",
                                  "nifty_weekly_2026-11-09_2026-11-04.csv"])
            for m in self.each_module():
                self.assertEqual(self.check(m, tmp, "2026-11-03"), (True, 1))
                self.assertEqual(self.check(m, tmp, "2026-11-04"), (False, 2))

    def test_kite_instruments_when_no_files(self):
        import tempfile

        class FakeKite:
            def instruments(self, exchange):
                return [
                    {"name": "NIFTY", "segment": "NFO-OPT", "expiry": "2026-11-17", "tradingsymbol": "X", "instrument_token": 1, "strike": 1},
                    {"name": "BANKNIFTY", "segment": "NFO-OPT", "expiry": "2026-11-12", "tradingsymbol": "Y", "instrument_token": 2, "strike": 1},
                ]

        with tempfile.TemporaryDirectory() as tmp:
            for m in self.each_module():
                with mock.patch.dict(m._instruments_cache, {}, clear=True):
                    self.assertEqual(self.check(m, tmp, "2026-11-17", kite=FakeKite()), (True, 1))
                with mock.patch.dict(m._instruments_cache, {}, clear=True):
                    self.assertEqual(self.check(m, tmp, "2026-11-12", kite=FakeKite()), (False, 2))  # BANKNIFTY only

    def test_unknown_falls_back_to_max_trades(self):
        import tempfile

        class BrokenKite:
            def instruments(self, exchange):
                raise RuntimeError("down")

        with tempfile.TemporaryDirectory() as tmp:
            for m in self.each_module():
                self.assertEqual(self.check(m, tmp, "2026-11-17"), (False, 2))  # no files, no kite
                with mock.patch.dict(m._instruments_cache, {}, clear=True):
                    self.assertEqual(self.check(m, tmp, "2026-11-17", kite=BrokenKite()), (False, 2))

    def test_limit_settings(self):
        for m in self.each_module():
            self.assertEqual(m.EXPIRY_DAY_MAX_TRADES, 1)
            with mock.patch.multiple(m, MAX_TRADES=2, EXPIRY_DAY_MAX_TRADES=0):
                self.assertEqual(m.get_effective_max_trades_for(True), 2)   # 0 disables the expiry limit
            with mock.patch.multiple(m, MAX_TRADES=1, EXPIRY_DAY_MAX_TRADES=3):
                self.assertEqual(m.get_effective_max_trades_for(True), 1)   # never raises MAX_TRADES
            with mock.patch.multiple(m, MAX_TRADES=0, EXPIRY_DAY_MAX_TRADES=1):
                self.assertEqual(m.get_effective_max_trades_for(True), 1)
                self.assertEqual(m.get_effective_max_trades_for(False), 0)


class EntryDiagnosticsDedupeTests(StrategyTestCase):
    def capture(self, m, rebuilds, dedupe=True):
        import contextlib
        import io

        out = io.StringIO()
        with mock.patch.object(m, "ENTRY_DIAGNOSTICS_DEDUPE", dedupe), \
                mock.patch.object(m, "_ENTRY_DIAG_SEEN", set()), contextlib.redirect_stdout(out):
            for lines in rebuilds:
                for line in lines:
                    m.print_entry_diag(line)
        return out.getvalue().splitlines()

    def test_live_rebuilds_print_each_candle_once(self):
        # Each live rebuild replays the whole day so far, plus one new candle.
        rebuilds = [
            ["[ENTRY PARITY] spot_ts=09:20 bull=0"],
            ["[ENTRY PARITY] spot_ts=09:20 bull=0", "[ENTRY PARITY] spot_ts=09:21 bull=4"],
            ["[ENTRY PARITY] spot_ts=09:20 bull=0", "[ENTRY PARITY] spot_ts=09:21 bull=4", "[ENTRY BLOCK] premium=288.90 time=09:22"],
        ]
        for m in self.each_module():
            self.assertEqual(self.capture(m, rebuilds), [
                "[ENTRY PARITY] spot_ts=09:20 bull=0",
                "[ENTRY PARITY] spot_ts=09:21 bull=4",
                "[ENTRY BLOCK] premium=288.90 time=09:22",
            ])

    def test_changed_values_print_again(self):
        for m in self.each_module():
            lines = self.capture(m, [["[ENTRY PARITY] spot_ts=09:20 bull=3"], ["[ENTRY PARITY] spot_ts=09:20 bull=4"]])
            self.assertEqual(len(lines), 2)

    def test_dedupe_can_be_turned_off(self):
        for m in self.each_module():
            self.assertEqual(len(self.capture(m, [["x"], ["x"]], dedupe=False)), 2)


class EntryCheckLogTests(StrategyTestCase):
    """[ENTRY CHECK]: one line per candle with its final verdict, even when live replays the day."""

    def run_notes(self, m, notes, flush=False):
        import contextlib
        import io

        out = io.StringIO()
        with mock.patch.object(m, "_ENTRY_CHECK_PENDING", {}), mock.patch.object(m, "_ENTRY_CHECK_PRINTED", set()), \
                contextlib.redirect_stdout(out):
            for ts, msg in notes:
                m.note_entry_check(pd.Timestamp(ts), msg)
            if flush:
                m.flush_entry_checks()
        return out.getvalue().splitlines()

    def test_live_replays_print_each_candle_once_with_latest_verdict(self):
        notes = [
            ("2026-11-12 10:41", "10:41 no signal"),
            ("2026-11-12 10:42", "10:42 no signal"),             # forming candle, first tick
            ("2026-11-12 10:41", "10:41 replayed"),               # rebuild replays the day: ignored
            ("2026-11-12 10:42", "10:42 BLOCKED premium"),        # same candle, later tick: replaces
            ("2026-11-12 10:43", "10:43 no signal"),              # new candle -> 10:42 is final, printed
        ]
        for m in self.each_module():
            self.assertEqual(self.run_notes(m, notes), ["10:41 no signal", "10:42 BLOCKED premium"])

    def test_backtest_flush_prints_the_last_candle(self):
        for m in self.each_module():
            self.assertEqual(self.run_notes(m, [("2026-11-12 11:59", "a"), ("2026-11-12 12:00", "b")], flush=True), ["a", "b"])

    def test_line_format(self):
        for m in self.each_module():
            line = m.entry_check_line(pd.Timestamp("2026-11-12 10:42", tz="Asia/Kolkata"), 1, 6, 1, True, False,
                                      231.5, 180.25, "BLOCKED CE premium 231.50 > 200 (signal ready)")
            self.assertTrue(line.startswith("[ENTRY CHECK] 10:42 trend=BULL bull=6 bear=1 need="))
            self.assertIn("ce=231.50 ce_conf=Y pe=180.25 pe_conf=N -> BLOCKED CE premium", line)


class TradeChargesFillTests(StrategyTestCase):
    """Paper exit paths that build their own records must still get charges (12 Nov: first trade had none)."""

    def trade(self, **kw):
        t = {"run_mode": "PAPERTRADE_LIVE", "entry_price": 198.70, "exit_price": 212.35, "qty": 65, "pnl_rs": 887.25}
        t.update(kw)
        return t

    def test_missing_charges_are_filled(self):
        for m in self.each_module():
            t = m.ensure_trade_charges(self.trade())
            expected = m.option_round_trip_charges(198.70, 212.35, 65)["total"]
            self.assertEqual(t["charges_rs"], expected)
            self.assertAlmostEqual(t["net_pnl_rs"], 887.25 - expected, places=2)

    def test_nan_counts_as_missing_and_existing_values_are_kept(self):
        for m in self.each_module():
            self.assertFalse(math.isnan(m.ensure_trade_charges(self.trade(charges_rs=float("nan")))["charges_rs"]))
            self.assertEqual(m.ensure_trade_charges(self.trade(charges_rs=12.5, net_pnl_rs=1.0))["charges_rs"], 12.5)

    def test_live_order_records_get_charges(self):
        # 1 Dec live summary showed gross P&L as "Net" because live trades had no charges.
        for m in self.each_module():
            t = m.ensure_trade_charges(self.trade(run_mode="LIVE_ORDER"))
            self.assertEqual(t["charges_rs"], m.option_round_trip_charges(198.70, 212.35, 65)["total"])

    def test_incomplete_records_are_left_alone(self):
        for m in self.each_module():
            self.assertNotIn("charges_rs", m.ensure_trade_charges(self.trade(exit_price=0)))

    def test_live_fills_replace_signal_price_charges(self):
        # 2 Dec: live trade 1 filled 194.30 -> 194.60 (+19.5) but kept the signal
        # trade's charges/net (198.0 -> 195.9: net -213.81).
        for m in self.each_module():
            t = self.trade(run_mode="LIVE_ORDER", entry_price=194.30, exit_price=194.60, pnl_rs=19.5,
                           charges_rs=77.31, net_pnl_rs=-213.81)
            m.recompute_trade_charges(t)
            expected = m.option_round_trip_charges(194.30, 194.60, 65)["total"]
            self.assertEqual(t["charges_rs"], expected)
            self.assertAlmostEqual(t["net_pnl_rs"], 19.5 - expected, places=2)
            self.assertGreater(t["net_pnl_rs"], -100)   # not paper's -213.81

    def test_dataframe_fill_keeps_attrs_and_sums_both_trades(self):
        for m in self.each_module():
            df = pd.DataFrame([self.trade(charges_rs=float("nan")),
                               self.trade(entry_price=199.6, exit_price=198.0, pnl_rs=-104.0, charges_rs=77.6, net_pnl_rs=-181.6)])
            df.attrs["guard_stop_reason"] = "MAX_TRADES_REACHED"
            out = m.fill_missing_trade_charges(df)
            self.assertEqual(out.attrs["guard_stop_reason"], "MAX_TRADES_REACHED")
            self.assertEqual(list(out.columns[:len(df.columns)]), list(df.columns))
            self.assertAlmostEqual(out["charges_rs"].sum(), m.option_round_trip_charges(198.70, 212.35, 65)["total"] + 77.6, places=2)


class LiveGapContextTests(StrategyTestCase):
    """12 Nov: paper logged GAP_UP +41 (09:19 candle open vs rounded prev close); the real gap was -41."""

    def live_day(self, m):
        # Merged live table starts at the 09:19 candle (open 25296), like prepare_merged_day output.
        day = pd.DataFrame({"spot_open": [25296.0], "spot_high": [25300.0], "spot_low": [25290.0], "spot_close": [25295.45]})
        ctx = m.build_market_context(pd.DataFrame({"spot_open": [25214.05]}), prev_high=25290.0, prev_low=25223.3, prev_close=25255.05)
        for k, v in ctx.items():          # what the live rebuild copied before the fix (rounded display values)
            day.attrs[k] = v
        return day

    def test_without_raw_attrs_the_09_19_open_gives_the_wrong_sign(self):
        for m in self.each_module():
            day = self.live_day(m)
            ctx = m.build_market_context(day, prev_close=float(day.attrs["nifty_prev_close"]))
            self.assertEqual(ctx["gap_type"], "GAP_UP")   # documents the old bug

    def test_raw_attrs_give_the_real_gap_and_cpr(self):
        for m in self.each_module():
            day = self.live_day(m)
            day.attrs.update({"nifty_prev_close": 25255.05, "nifty_prev_high": 25290.0,
                              "nifty_prev_low": 25223.3, "nifty_day_open": 25214.05})
            ctx = m.build_market_context(day, prev_high=day.attrs["nifty_prev_high"],
                                         prev_low=day.attrs["nifty_prev_low"], prev_close=day.attrs["nifty_prev_close"])
            self.assertEqual(ctx["gap_type"], "GAP_DOWN")
            self.assertAlmostEqual(ctx["gap_points"], -41.05, places=2)
            self.assertNotEqual(ctx["cpr_type"], "")


class TrailOnCloseLiveTests(StrategyTestCase):
    """Live/paper trailing peak input for TRAIL_ON_CLOSE: newest completed candle close of the position's strike."""

    def test_last_completed_option_close(self):
        state = {"current_pe_symbol": "NIFTY26N1725350PE", "pe_rows": [{"close": 212.35}, {"close": 215.25}],
                 "current_ce_symbol": "NIFTY26N1725350CE", "ce_rows": []}
        for m in self.each_module():
            self.assertEqual(m.last_completed_option_close(state, "PE", "NIFTY26N1725350PE"), 215.25)
            self.assertEqual(m.last_completed_option_close(state, "PE"), 215.25)
            # rows of another strike, no rows, or a bad side -> 0 (the stop is not raised)
            self.assertEqual(m.last_completed_option_close(state, "PE", "NIFTY26N1725300PE"), 0.0)
            self.assertEqual(m.last_completed_option_close(state, "CE", "NIFTY26N1725350CE"), 0.0)
            self.assertEqual(m.last_completed_option_close(state, "XX"), 0.0)

    def test_a_wick_does_not_arm_a_rung_on_closes(self):
        # 12 Nov: entry 198.70, a wick to 223.80 (+25.1) inside a candle that closed at 212.35 (+13.65).
        m = MODULES["v30"]
        on_high = m.get_trailing_stop_for_profit(198.70, 223.80 - 198.70, 173.70, current_time="11:10")
        on_close = m.get_trailing_stop_for_profit(198.70, 212.35 - 198.70, 173.70, current_time="11:10")
        self.assertGreater(on_high, 173.70)   # the high arms +25 -> lock
        self.assertEqual(on_close, 173.70)    # the close does not

    def test_raised_stop_skips_its_own_candle(self):
        # 13 Nov v30 paper: the 09:56 close armed +25 -> stop 200 (entry 185); the 09:56
        # candle's low (~199) must be tested against the stop before that raise (170).
        for m in self.each_module():
            ts = m.pd.Timestamp("2026-11-13 09:56", tz=m.IST)
            rec = m.candle_raise_updates({}, {}, ts, 170.0, 200.0)
            self.assertEqual(rec, {"stop_before_candle": {"2026-11-13 09:56": 170.0}})
            # a later raise attributed to the same candle keeps the first 'before' value
            self.assertEqual(m.candle_raise_updates(rec, {}, ts, 200.0, 205.0), rec)
            self.assertEqual(m.candle_raise_updates({}, {}, ts, 200.0, 200.0), {})   # no raise
            prev = {"side": "CE", "trailing_stop_price": 200.0, **rec}
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", ts), 170.0)
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", "2026-11-13 09:56:00+05:30"), 170.0)
            # next candle or another side -> the raised stop / nothing
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", ts + m.pd.Timedelta(minutes=1)), 200.0)
            self.assertEqual(m.paper_candle_check_stop(prev, "PE", ts), 0.0)
            self.assertEqual(m.paper_candle_check_stop(None, "CE", ts), 0.0)

    def test_close_raise_survives_repeated_rebuilds(self):
        # 18 Nov v30 paper: PE entry 169.60, emergency stop 145.60; the 09:39 close 199.60
        # armed +30 -> stop 189.60. The rebuild runs on every tick batch and builds a fresh
        # position each time; the second rebuild of 09:39 lost the record and tested the
        # 09:39 low (185.10) against 189.60 -> exit at the open 185.20 (backtest 09:47).
        for m in self.each_module():
            ts = m.pd.Timestamp("2026-11-18 09:39:00", tz=m.IST)
            # rebuild 1 (no tick since the close): the rebuild itself raises 145.60 -> 189.60
            prev0 = {"side": "PE", "trailing_stop_price": 145.6}
            self.assertEqual(m.paper_candle_check_stop(prev0, "PE", ts), 145.6)
            rebuilt1 = {"side": "PE", "trailing_stop_price": 189.6,
                        **m.candle_raise_updates(prev0, {}, ts, 145.6, 189.6)}
            # rebuild 2 of the same candle: previous stop is already 189.60 (no raise now)
            self.assertEqual(m.paper_candle_check_stop(rebuilt1, "PE", ts), 145.6)
            rebuilt2 = {"side": "PE", "trailing_stop_price": 189.6,
                        **m.candle_raise_updates(rebuilt1, {}, ts, 189.6, 189.6)}
            self.assertEqual(m.paper_candle_check_stop(rebuilt2, "PE", ts), 145.6)
            # record kept from the persisted copy when the previous position lacks it
            tick_rec = {"stop_before_candle": {"2026-11-18 09:39": 145.6}}
            self.assertEqual(m.candle_raise_updates({"side": "PE"}, tick_rec, ts, 189.6, 189.6), tick_rec)
            # the next candle is tested against the raised stop
            nxt = ts + m.pd.Timedelta(minutes=1)
            self.assertEqual(m.paper_candle_check_stop(rebuilt2, "PE", nxt), 189.6)

    def test_trade_trailing_status_matches_backtest_rule(self):
        # 19 Nov paper rows said stage1_hit for EMERGENCY_SL_HIT exits.
        for m in self.each_module():
            first = float(m.TRAILING_PROFIT_STAGE1[0][0])
            t = "2026-11-19 09:37:59+05:30"
            self.assertEqual(m.trade_trailing_status("TRAILING_STOP_HIT", t, 100.0, 101.0), "stage1_hit")
            self.assertEqual(m.trade_trailing_status("EMERGENCY_SL_HIT", t, 100.0, 100.0 + first), "stage1_armed")
            self.assertEqual(m.trade_trailing_status("EMERGENCY_SL_HIT", t, 100.0, 100.0 + first - 0.05), "not_reached_target")
            self.assertEqual(m.trade_trailing_status("TRAILING_STOP_HIT", "2026-11-19 11:00:00+05:30", 100.0, 101.0), "stage2_hit")

    def test_later_candle_raise_not_applied_to_earlier_candle(self):
        # 19 Nov v28 paper: CE entry 146.05, stop 156.05 (+30 rung). A 10:00 tick at 197.40
        # armed +50 -> 191.05 while 09:59 was still the newest completed candle; the next
        # rebuild tested 09:59's low (~180) against 191.05 and exited at its open 184.00.
        for m in self.each_module():
            c0959 = m.pd.Timestamp("2026-11-19 09:59", tz=m.IST)
            c1000 = c0959 + m.pd.Timedelta(minutes=1)
            prev = {"side": "CE", "trailing_stop_price": 191.05,
                    **m.candle_raise_updates({}, {}, c1000, 156.05, 191.05)}
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", c0959), 156.05)
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", c1000), 156.05)  # its own candle
            self.assertEqual(m.paper_candle_check_stop(prev, "CE", c1000 + m.pd.Timedelta(minutes=1)), 191.05)
            # two raises in later candles -> the lowest (the stop in place at 09:59)
            prev2 = {"side": "CE", "trailing_stop_price": 199.15,
                     "stop_before_candle": {"2026-11-19 10:00": 156.05, "2026-11-19 10:01": 191.05}}
            self.assertEqual(m.paper_candle_check_stop(prev2, "CE", c0959), 156.05)
            self.assertEqual(m.paper_candle_check_stop(prev2, "CE", c1000 + m.pd.Timedelta(minutes=1)), 191.05)

    def test_tick_raise_skips_its_own_candle(self):
        # 18 Nov v28 paper: PE entry 177.35; a tick at 228 during the 09:45 candle armed
        # +50 -> stop 222.35 (stop before: 187.35). The candle check tested 09:45's low
        # (215.60, printed before the high) against 222.35 and exited at 215.60; the market
        # crossed 222.35 at 09:46. Rebuilds of 09:45 keep running while 09:46 ticks raise
        # the stop further, so both candles' records must be kept.
        for m in self.each_module():
            c45 = m.pd.Timestamp("2026-11-18 09:45:00", tz=m.IST)
            tick = m.pd.Timestamp("2026-11-18 09:45:41", tz=m.IST)   # tick time -> forming candle
            pos = {"side": "PE", "trailing_stop_price": 222.35,
                   **m.candle_raise_updates({}, {}, tick, 187.35, 222.35)}
            self.assertEqual(m.paper_candle_check_stop(pos, "PE", c45), 187.35)
            # rebuild of 09:45 (its high also gives 222.35): record carried, no new entry
            rebuilt = {"side": "PE", "trailing_stop_price": 222.35,
                       **m.candle_raise_updates(pos, pos, c45, 222.35, 222.35)}
            self.assertEqual(m.paper_candle_check_stop(rebuilt, "PE", c45), 187.35)
            # a 09:46 tick raises again; 09:45 is still tested against 187.35
            t46 = m.pd.Timestamp("2026-11-18 09:46:05", tz=m.IST)
            later = {"side": "PE", "trailing_stop_price": 232.35,
                     **m.candle_raise_updates(rebuilt, rebuilt, t46, 222.35, 232.35)}
            self.assertEqual(m.paper_candle_check_stop(later, "PE", c45), 187.35)
            self.assertEqual(m.paper_candle_check_stop(later, "PE", t46.floor("min")), 222.35)
            # only the newest few candles are kept
            stop, rec = 150.0, {}
            for i in range(m.CANDLE_RAISE_KEEP + 3):
                rec = m.candle_raise_updates(rec, {}, c45 + m.pd.Timedelta(minutes=i), stop, stop + 1)
                stop += 1
            self.assertEqual(len(rec["stop_before_candle"]), m.CANDLE_RAISE_KEEP)
            self.assertIn(m.candle_minute_key(c45 + m.pd.Timedelta(minutes=m.CANDLE_RAISE_KEEP + 2)),
                          rec["stop_before_candle"])


class PapertradeNiftySummaryTests(StrategyTestCase):
    """Paper/live Excel summary: NIFTY prev close, open, high/low (+ times), close, change."""

    def test_summary_from_spot_candles(self):
        for m in self.each_module():
            ts = m.pd.date_range("2026-11-13 09:15", periods=4, freq="min", tz=m.IST)
            spot = m.pd.DataFrame({"ts": ts, "open": [25080.0, 25060, 25050, 25040],
                                   "high": [25095.0, 25070, 25060, 25050], "low": [25055.0, 25040, 24990.4, 25010],
                                   "close": [25062.0, 25052, 25041, 25020]})
            out = m.papertrade_nifty_summary(spot, {"nifty_prev_close": 25170.35, "nifty_day_open": 25081.0})
            self.assertEqual(out, {
                "nifty_prev_close": 25170, "nifty_open": 25081, "nifty_high": 25095, "nifty_high_time": "09:15",
                "nifty_low": 24990, "nifty_low_time": "09:17", "nifty_close": 25020,
                "nifty_change": "-150 pts (-0.60%)",
            })

    def test_missing_data_gives_blanks(self):
        for m in self.each_module():
            out = m.papertrade_nifty_summary(m.pd.DataFrame(), {"nifty_prev_close": 25170.35})
            self.assertEqual(out["nifty_prev_close"], 25170)
            self.assertEqual({out[k] for k in out if k != "nifty_prev_close"}, {""})
            self.assertEqual(set(m.papertrade_nifty_summary(None)), set(m.PAPERTRADE_NIFTY_SUMMARY_KEYS))

    def test_written_to_the_summary_sheet(self):
        for m in self.each_module():
            ctx = {"nifty_open": 25081, "nifty_high": 25095, "nifty_high_time": "09:15", "gap_type": "GAP_DOWN"}
            df = m.build_papertrade_summary_df([], market_context=ctx)
            values = dict(zip(df["metric"], df["value"]))
            self.assertEqual((values["nifty_open"], values["nifty_high_time"], values["gap_type"]), (25081, "09:15", "GAP_DOWN"))
            self.assertEqual(values["nifty_low"], "")


class AdoptedPositionProtectionTests(StrategyTestCase):
    """LIVE_ORDER restart with an open broker position: cancel the old stop, arm a new one."""

    class FakeKite:
        TRANSACTION_TYPE_SELL = "SELL"

        def __init__(self, reject_sl=False):
            self.cancelled, self.placed, self.reject_sl = [], [], reject_sl

        def cancel_order(self, variety, order_id):
            self.cancelled.append((variety, order_id))

        def place_order(self, **params):
            if self.reject_sl:
                raise RuntimeError("RMS: rejected")
            self.placed.append(params)
            return "NEW-SL-1"

    ORDERS = [
        {"order_id": "OLD-SL", "tradingsymbol": "NIFTY26N1725150CE", "transaction_type": "SELL",
         "status": "TRIGGER PENDING", "tag": "RP_ALGO", "variety": "regular", "order_type": "SL-M"},
        {"order_id": "ENTRY", "tradingsymbol": "NIFTY26N1725150CE", "transaction_type": "BUY",
         "status": "COMPLETE", "tag": "RP_ALGO"},
        {"order_id": "MANUAL", "tradingsymbol": "NIFTY26N1725150CE", "transaction_type": "SELL",
         "status": "TRIGGER PENDING", "tag": ""},                                  # user's own order: kept
        {"order_id": "OTHER", "tradingsymbol": "NIFTY26N1725100PE", "transaction_type": "SELL",
         "status": "TRIGGER PENDING", "tag": "RP_ALGO"},                           # other symbol: kept
        {"order_id": "DONE", "tradingsymbol": "NIFTY26N1725150CE", "transaction_type": "SELL",
         "status": "CANCELLED", "tags": ["RP_ALGO"]},                              # not pending: kept
    ]

    def test_cancels_old_stop_and_places_new_one(self):
        for m in self.each_module():
            kite = self.FakeKite()
            with mock.patch("builtins.print"), mock.patch.object(m, "ENABLE_LIVE_ORDERS", True), \
                    mock.patch.object(m, "ENABLE_EMERGENCY_SL_ORDER", True), mock.patch.object(m, "FIXED_SL_POINTS", 25):
                out = m.rearm_adopted_position_protection(kite, "NIFTY26N1725150CE", 65, 186.0, self.ORDERS)
            self.assertEqual(kite.cancelled, [("regular", "OLD-SL")])
            self.assertEqual(len(kite.placed), 1)
            sl = kite.placed[0]
            self.assertEqual((sl["tradingsymbol"], sl["transaction_type"], sl["quantity"], sl["order_type"]),
                             ("NIFTY26N1725150CE", "SELL", 65, "SL-M"))
            self.assertEqual((out["emergency_sl_order_id"], out["emergency_sl_price"], out["trailing_stop_price"]),
                             ("NEW-SL-1", 161.0, 161.0))
            self.assertEqual(out["adopt_cancelled_order_ids"], "OLD-SL")

    def test_rejected_stop_keeps_a_software_stop(self):
        for m in self.each_module():
            kite = self.FakeKite(reject_sl=True)
            with mock.patch("builtins.print"), mock.patch.object(m, "ENABLE_LIVE_ORDERS", True), \
                    mock.patch.object(m, "ENABLE_EMERGENCY_SL_ORDER", True), mock.patch.object(m, "FIXED_SL_POINTS", 25):
                out = m.rearm_adopted_position_protection(kite, "NIFTY26N1725150CE", 65, 186.0, [])
            self.assertEqual((out["emergency_sl_order_id"], out["emergency_sl_price"], out["trailing_stop_price"]),
                             ("", 161.0, 161.0))

    def test_keeps_a_raised_stop_from_the_previous_session(self):
        for m in self.each_module():
            kite = self.FakeKite()
            orders = [dict(self.ORDERS[0], trigger_price=200.0)]          # old stop locked +14
            with mock.patch("builtins.print"), mock.patch.object(m, "ENABLE_LIVE_ORDERS", True), \
                    mock.patch.object(m, "ENABLE_EMERGENCY_SL_ORDER", True), mock.patch.object(m, "FIXED_SL_POINTS", 25):
                out = m.rearm_adopted_position_protection(kite, "NIFTY26N1725150CE", 65, 186.0, orders)
            self.assertEqual(kite.placed[0]["trigger_price"], 200.0)
            self.assertEqual((out["trailing_stop_price"], out["emergency_sl_price"], out["broker_stop_raised"]),
                             (200.0, 161.0, True))

    def test_own_pending_exit_order(self):
        for m in self.each_module():
            own = [o["order_id"] for o in self.ORDERS if m.is_own_pending_exit_order(o, "nifty26n1725150ce")]
            self.assertEqual(own, ["OLD-SL"])


class BrokerStopFollowsTrailingTests(StrategyTestCase):
    """LIVE_ORDER: the broker stop follows the trailing stop and is the exit."""

    class FakeKite:
        TRANSACTION_TYPE_SELL = "SELL"

        def __init__(self, fail_modify=False):
            self.modified, self.cancelled, self.placed, self.fail_modify = [], [], [], fail_modify

        def modify_order(self, **params):
            if self.fail_modify:
                raise RuntimeError("Trigger price invalid")
            self.modified.append(params)

        def cancel_order(self, variety, order_id):
            self.cancelled.append(order_id)

        def orders(self):
            return [{"order_id": oid, "status": "CANCELLED"} for oid in self.cancelled]

        def order_history(self, order_id):
            return []

        def place_order(self, **params):
            self.placed.append(params)
            return "SL-2"

    def entry(self, **kw):
        base = {"option_symbol": "NIFTY26N1725150CE", "qty": 65, "broker_open_qty": 65,
                "emergency_sl_order_id": "SL-1", "emergency_sl_order_status": "TRIGGER PENDING",
                "emergency_sl_price": 160.0, "emergency_sl_trigger_price": 160.05}
        base.update(kw)
        return base

    def test_raises_the_trigger_once_per_level(self):
        for m in self.each_module():
            kite = self.FakeKite()
            with mock.patch("builtins.print"), mock.patch.object(m, "ENABLE_MARKET_PROTECTION", False):
                up = m.raise_broker_stop(kite, self.entry(), 200.0, 211.9)
                self.assertEqual(kite.modified, [{"variety": "regular", "order_id": "SL-1", "order_type": "SL-M", "trigger_price": 200.0}])
                self.assertEqual((up["emergency_sl_trigger_price"], up["broker_stop_modify_count"], up["broker_stop_raised"]),
                                 (200.0, 1, True))
                e = self.entry(**up)
                self.assertEqual(m.raise_broker_stop(kite, e, 200.0, 212.0), {})        # same level: no change
                self.assertEqual(m.raise_broker_stop(kite, e, 195.0, 212.0), {})        # never lowered
                self.assertEqual(m.raise_broker_stop(kite, e, 205.0, 204.0), {})        # at/above the price: no
                self.assertEqual(m.raise_broker_stop(kite, self.entry(emergency_sl_order_status="COMPLETE"), 200.0, 211.9), {})
                self.assertEqual(len(kite.modified), 1)

    def test_change_sends_market_protection(self):
        # 30 Nov 2026: Zerodha rejected the SL-M change ("SL-M blocked for F&O ... with market
        # protection enabled") because modify_order did not send market_protection.
        for m in self.each_module():
            kite = self.FakeKite()
            with mock.patch("builtins.print"), mock.patch.object(m, "ENABLE_MARKET_PROTECTION", True), \
                    mock.patch.object(m, "LIVE_ORDER_MARKET_PROTECTION", -1):
                up = m.raise_broker_stop(kite, self.entry(), 200.0, 211.9)
            self.assertEqual(kite.modified, [{"variety": "regular", "order_id": "SL-1", "order_type": "SL-M",
                                              "trigger_price": 200.0, "market_protection": -1}])
            self.assertEqual(up["emergency_sl_trigger_price"], 200.0)

    def test_failed_change_is_not_retried_at_the_same_level(self):
        for m in self.each_module():
            kite = self.FakeKite(fail_modify=True)
            with mock.patch("builtins.print"):
                up = m.raise_broker_stop(kite, self.entry(), 200.0, 211.9)
                self.assertEqual(up, {"broker_stop_failed_trigger": 200.0})
                self.assertEqual(m.raise_broker_stop(kite, self.entry(**up), 200.0, 211.9), {})

    def test_order_is_replaced_after_too_many_changes(self):
        for m in self.each_module():
            kite = self.FakeKite()
            with mock.patch("builtins.print"), mock.patch.object(m, "BROKER_STOP_MAX_MODIFICATIONS", 20), \
                    mock.patch.object(m.time, "sleep"):
                up = m.raise_broker_stop(kite, self.entry(broker_stop_modify_count=20, emergency_sl_trigger_price=200.0), 205.0, 215.0)
            self.assertEqual(kite.cancelled, ["SL-1"])
            self.assertEqual((kite.placed[0]["order_type"], kite.placed[0]["trigger_price"], kite.placed[0]["quantity"]),
                             ("SL-M", 205.0, 65))
            self.assertEqual((up["emergency_sl_order_id"], up["broker_stop_modify_count"]), ("SL-2", 0))

    def test_waits_for_the_broker_stop_then_falls_back(self):
        for m in self.each_module():
            e = self.entry(emergency_sl_trigger_price=200.0)
            with mock.patch("builtins.print"):
                wait, up = m.broker_stop_exit_pending(e, 200.0, 1000.0, grace_seconds=3.0)
                self.assertTrue(wait)
                wait, _ = m.broker_stop_exit_pending(dict(e, **up), 200.0, 1002.0, grace_seconds=3.0)
                self.assertTrue(wait)
                wait, _ = m.broker_stop_exit_pending(dict(e, **up), 200.0, 1003.5, grace_seconds=3.0)
                self.assertFalse(wait)                                   # not filled in 3 s: software exit
                # broker stop below this level (change failed) or not working: exit right away
                self.assertFalse(m.broker_stop_exit_pending(self.entry(emergency_sl_trigger_price=160.05), 200.0, 1000.0)[0])
                self.assertFalse(m.broker_stop_exit_pending(self.entry(emergency_sl_order_id=""), 160.0, 1000.0)[0])

    def test_raised_stop_fill_is_a_trailing_exit(self):
        for m in self.each_module():
            class K:
                def positions(self):
                    return {"net": [], "day": []}

                def orders(self):
                    return [{"order_id": "SL-1", "status": "COMPLETE", "average_price": 199.5,
                             "order_timestamp": "2026-11-13 09:58:00"}]

            out = m.sync_broker_position_state(K(), self.entry(broker_stop_raised=True))
            self.assertEqual((out["broker_exit_reason"], out["broker_exit_avg_price"]), ("TRAILING_STOP_HIT", 199.5))
            self.assertEqual(m.sync_broker_position_state(K(), self.entry())["broker_exit_reason"], "EMERGENCY_SL_HIT")


class GiftNiftyTests(StrategyTestCase):
    class OkKite:
        def __init__(self):
            self.calls = 0

        def quote(self, keys):
            self.calls += 1
            return {"NSEIX:GIFT NIFTY": {"last_price": 25120.5, "ohlc": {"close": 25000.0}}}

    class BrokenKite:
        def quote(self, keys):
            raise RuntimeError("boom")

    def reset_cache(self, m):
        m._gift_nifty_cache.update({"snapshot": None, "fetched_at": 0.0, "last_error_log_at": 0.0})

    def test_snapshot_values_and_cache(self):
        for m in self.each_module():
            self.reset_cache(m)
            kite = self.OkKite()
            snap = m.get_gift_nifty_snapshot(kite, spot_price=25080.0)
            self.assertEqual(snap, {
                "gift_nifty_ltp": 25120.5, "gift_nifty_change_pts": 120.5,
                "gift_nifty_change_pct": 0.482, "gift_nifty_premium": 40.5,
            })
            m.get_gift_nifty_snapshot(kite, spot_price=25080.0)
            self.assertEqual(kite.calls, 1, "second call within cache window should not hit the API")

    def test_failure_returns_blanks_and_never_raises(self):
        for m in self.each_module():
            self.reset_cache(m)
            with mock.patch("builtins.print"):
                snap = m.get_gift_nifty_snapshot(self.BrokenKite(), spot_price=25080.0)
            self.assertTrue(all(math.isnan(v) for v in snap.values()))
            with mock.patch.object(m, "ENABLE_GIFT_NIFTY_LOG", False):
                self.reset_cache(m)
                kite = self.OkKite()
                self.assertTrue(math.isnan(m.get_gift_nifty_snapshot(kite)["gift_nifty_ltp"]))
                self.assertEqual(kite.calls, 0)


if __name__ == "__main__":
    unittest.main()

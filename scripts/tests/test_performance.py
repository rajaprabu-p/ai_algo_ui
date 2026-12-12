"""Tests for the performance page (/performance, /api/performance and its pure helpers).

    venv\\Scripts\\python.exe -m unittest discover -s scripts\\tests -p "test_performance.py" -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import app as webapp  # noqa: E402


def t(pnl, net=None, reason="TRAILING_STOP_HIT", entry="2026-10-05 09:30:00"):
    return {"entry_time": entry, "side": "CE", "symbol": "X", "exit_reason": reason,
            "pnl_rs": pnl, "pnl_points": pnl / 65, "net_pnl_rs": net}


class ClassifyTests(unittest.TestCase):
    def test_file_names(self):
        c = webapp.classify_result_file
        self.assertEqual(c("backtest_30102026_mtf5min_mfe_max2_sl25_v28_csv.xlsx"),
                         {"source": "backtest", "date": "2026-10-30", "variant": "v28", "settings": "mtf5min_mfe_max2_sl25 (csv)"})
        self.assertEqual(c("backtest_01102026_v28_mtf5min_sl25.xlsx")["settings"], "mtf5min_sl25")
        self.assertEqual(c("backtest_01092026_v30_main_mtf1min_strict1_sl50.xlsx")["variant"], "v30")
        self.assertEqual(c("papertrade_21102026_102400_mtf5min_max2_sl25_v28.xlsx"),
                         {"source": "paper", "date": "2026-10-21", "variant": "v28", "settings": "mtf5min_max2_sl25"})
        self.assertEqual(c("livetrade_11112026_090012_mtf5min_mfe_max2_sl25_v28.xlsx"),
                         {"source": "live", "date": "2026-11-11", "variant": "v28", "settings": "mtf5min_mfe_max2_sl25"})
        self.assertEqual(c("livetrade_11112026_090012_v30.xlsx")["source"], "live")
        self.assertIsNone(c("papertrade_09112026_112809_v30.txt"))
        self.assertIsNone(c("strategy_v28.log"))
        self.assertIsNone(c("backtest_31022026_v28_x.xlsx"))  # invalid date


class ComputeTests(unittest.TestCase):
    def test_kpis_equity_drawdown(self):
        days = [
            {"date": "2026-10-05", "trades": [t(2000), t(-1625, reason="EMERGENCY_SL_HIT")], "gap_type": "GAP_UP", "cpr_type": "NARROW"},
            {"date": "2026-10-06", "trades": [t(-3250, reason="EMERGENCY_SL_HIT")], "gap_type": "GAP_DOWN", "cpr_type": "WIDE"},
            {"date": "2026-10-07", "trades": [t(5000)], "gap_type": "GAP_UP", "cpr_type": "WIDE"},
        ]
        r = webapp.compute_performance(days)
        k = r["kpis"]
        self.assertEqual(k["basis"], "gross")
        self.assertEqual((k["net_pnl"], k["trades"], k["trading_days"], k["losing_days"]), (2125, 4, 3, 1))
        self.assertEqual(k["win_rate"], 50.0)
        self.assertEqual(k["profit_factor"], round(7000 / 4875, 2))
        self.assertEqual([d["equity"] for d in r["daily"]], [375, -2875, 2125])
        self.assertEqual([d["drawdown"] for d in r["daily"]], [0, -3250, 0])
        self.assertEqual(k["max_drawdown"], -3250)
        weekdays = [g["label"] for g in r["breakdowns"]["weekday"]]
        self.assertEqual(weekdays, ["Mon", "Tue", "Wed"])  # weekday order, not by count
        gap = {g["label"]: g for g in r["breakdowns"]["gap_type"]}
        self.assertEqual((gap["GAP_UP"]["count"], gap["GAP_UP"]["total"]), (2, 5375))

    def test_monthly_stats(self):
        days = [
            {"date": "2026-10-30", "trades": [t(2000, 1900), t(-1625, -1700)]},
            {"date": "2026-11-02", "trades": [t(-3250, -3400)]},
            {"date": "2026-11-03", "trades": []},
            {"date": "2026-11-04", "trades": [t(1000, 930), t(500, 430)]},
            {"date": "2026-11-05", "trades": [t(-200, -270)]},
        ]
        r = webapp.compute_performance(days)
        oct_, nov = r["monthly"]
        self.assertEqual(oct_["month"], "2026-10")
        self.assertEqual((oct_["days"], oct_["trades"], oct_["wins"], oct_["losses"], oct_["win_rate"]), (1, 2, 1, 1, 50.0))
        self.assertEqual((oct_["gross"], oct_["charges"], oct_["pnl"], oct_["equity"]), (375, 175, 200, 200))
        self.assertEqual(nov["month"], "2026-11")
        self.assertEqual((nov["days"], nov["traded_days"], nov["trades"], nov["wins"], nov["losses"]), (4, 3, 4, 2, 2))
        self.assertEqual((nov["winning_days"], nov["losing_days"]), (1, 2))
        self.assertEqual((nov["pnl"], nov["best_day"], nov["worst_day"]), (-2310, 1360, -3400))
        # in-month drawdown: -3400 from the month's start, then +1360, then -270
        self.assertEqual(nov["max_drawdown"], -3400)
        self.assertEqual(nov["equity"], r["daily"][-1]["equity"])
        self.assertEqual(sum(m["pnl"] for m in r["monthly"]), r["kpis"]["net_pnl"])
        gross = webapp.compute_performance([{"date": "2026-11-02", "trades": [t(300)]}])
        self.assertIsNone(gross["monthly"][0]["charges"])
        self.assertEqual(webapp.compute_performance([])["monthly"], [])

    def test_yearly_stats(self):
        days = [
            {"date": "2025-12-30", "trades": [t(2000, 1900)]},
            {"date": "2026-01-02", "trades": [t(-3250, -3400)]},
            {"date": "2026-02-03", "trades": [t(1000, 930), t(-500, -570)]},
        ]
        r = webapp.compute_performance(days)
        y25, y26 = r["yearly"]
        self.assertEqual((y25["year"], y25["days"], y25["trades"], y25["pnl"], y25["equity"]), ("2025", 1, 1, 1900, 1900))
        self.assertEqual((y26["year"], y26["days"], y26["trades"], y26["wins"], y26["losses"]), ("2026", 2, 3, 1, 2))
        self.assertEqual((y26["pnl"], y26["best_day"], y26["worst_day"], y26["max_drawdown"]), (-3040, 360, -3400, -3400))
        self.assertEqual(y26["equity"], -1140)
        # a year's figures equal the sum of its months
        months26 = [m for m in r["monthly"] if m["month"].startswith("2026")]
        self.assertEqual(round(sum(m["pnl"] for m in months26), 2), y26["pnl"])
        self.assertEqual(webapp.compute_performance([])["yearly"], [])

    def test_net_basis_only_when_every_trade_has_it(self):
        net_days = [{"date": "2026-10-05", "trades": [t(1000, 930), t(-500, -570)]}]
        k = webapp.compute_performance(net_days)["kpis"]
        self.assertEqual((k["basis"], k["net_pnl"], k["charges"]), ("net", 360, 140))
        mixed = [{"date": "2026-10-05", "trades": [t(1000, 930), t(-500, None)]}]
        k = webapp.compute_performance(mixed)["kpis"]
        self.assertEqual((k["basis"], k["net_pnl"], k["charges"]), ("gross", 500, None))

    def test_gross_charges_and_net_per_range_and_day(self):
        # gross - charges = net, for the whole range and for each day; no charges -> None.
        net = webapp.compute_performance([{"date": "2026-11-02", "trades": [t(300, 250), t(200, 110)]}])
        self.assertEqual((net["kpis"]["gross_pnl"], net["kpis"]["charges"], net["kpis"]["net_pnl"]), (500, 140, 360))
        d = net["daily"][0]
        self.assertEqual((d["gross"], d["charges"], d["pnl"]), (500, 140, 360))
        gross = webapp.compute_performance([{"date": "2026-11-02", "trades": [t(300, 250), t(200, None)]}])
        self.assertEqual((gross["kpis"]["gross_pnl"], gross["kpis"]["net_pnl"]), (500, 500))
        self.assertIsNone(gross["daily"][0]["charges"])

    def test_empty(self):
        r = webapp.compute_performance([])
        self.assertEqual((r["kpis"]["trades"], r["daily"]), (0, []))

    def test_day_trade_list_for_the_calendar(self):
        trades = [
            {**t(-1266, -1340, reason="PROFIT_LOCK_HIT"), "entry_time": "2026-11-06 09:53:00", "exit_time": "2026-11-06 09:57:00",
             "side": "CE", "symbol": "NIFTY26N0924650CE", "entry_price": 164.6, "exit_price": 146.2, "pnl_points": -18.4},
            {**t(2784, 2700), "entry_time": "2026-11-06 09:34:00", "exit_time": "2026-11-06 09:49:00",
             "side": "CE", "symbol": "NIFTY26N0924550CE", "entry_price": 151.4, "exit_price": 195.4, "pnl_points": 44.0},
        ]
        day = webapp.compute_performance([{"date": "2026-11-06", "trades": trades}])["daily"][0]
        tl = day["trade_list"]
        self.assertEqual([x["entry_time"] for x in tl], ["09:34", "09:53"])          # sorted by entry time
        self.assertEqual((tl[0]["exit_time"], tl[0]["entry_price"], tl[0]["exit_price"]), ("09:49", 151.4, 195.4))
        self.assertEqual([x["pnl"] for x in tl], [2700, -1340])                       # same (net) basis as the day total
        self.assertEqual(sum(x["pnl"] for x in tl), day["pnl"])


class LotScaleTests(unittest.TestCase):
    def test_trade_lot_count(self):
        c = webapp.trade_lot_count
        self.assertEqual(c(130, 1, 65), 2)       # quantity / the file's lot size wins
        self.assertEqual(c(75, 1, 75), 1)        # another exchange lot size
        self.assertEqual(c(None, 3, None), 3)    # no quantity: the file's lot count
        self.assertEqual(c(0, None, None), 1)    # nothing known: 1

    def test_per_lot_fields_recompute_charges_for_one_lot(self):
        entry, exit_ = 144.90, 179.70
        one = {"pnl_rs": 2262.0, "entry_price": entry, "exit_price": exit_}
        one["net_pnl_rs"] = round(2262.0 - webapp.estimate_trade_charges(entry, exit_, 65), 2)
        two = {"pnl_rs": 4524.0, "entry_price": entry, "exit_price": exit_}
        two["net_pnl_rs"] = round(4524.0 - webapp.estimate_trade_charges(entry, exit_, 130), 2)
        f2 = webapp.per_lot_fields(two, 130, 2, 65)
        self.assertEqual((f2["lots"], f2["qty"], f2["pnl_rs_lot"]), (2, 130, 2262.0))
        self.assertEqual(f2["net_pnl_rs_lot"], one["net_pnl_rs"])   # not half of the 2-lot net
        # No prices: the net is divided like the gross.
        f = webapp.per_lot_fields({"pnl_rs": 200.0, "net_pnl_rs": 100.0}, None, 2, None)
        self.assertEqual((f["pnl_rs_lot"], f["net_pnl_rs_lot"]), (100.0, 50.0))

    def test_scale_days_and_daily_lots(self):
        a = dict(t(2000, 1900, entry="2026-10-05 09:30:00"), lots=2, pnl_rs_lot=1000.0, net_pnl_rs_lot=925.0)
        b = dict(t(500, 450, entry="2026-10-06 09:30:00"), lots=1, pnl_rs_lot=500.0, net_pnl_rs_lot=450.0)
        days = [{"date": "2026-10-05", "trades": [a]}, {"date": "2026-10-06", "trades": [b]}]
        actual = webapp.compute_performance(webapp.scale_days(days, "actual"))
        self.assertEqual([d["lots"] for d in actual["daily"]], [2, 1])
        self.assertEqual((actual["kpis"]["net_pnl"], actual["kpis"]["lots_min"], actual["kpis"]["lots_max"]), (2350.0, 1, 2))
        per_lot = webapp.compute_performance(webapp.scale_days(days, "lot"))
        self.assertEqual([d["lots"] for d in per_lot["daily"]], [1, 1])
        # The lots actually traded stay visible in the per-lot view (daily table, day trades, equity markers).
        self.assertEqual([d["lots_traded"] for d in per_lot["daily"]], [2, 1])
        self.assertEqual([d["trade_list"][0]["lots"] for d in per_lot["daily"]], [2, 1])
        self.assertEqual([d["lots_traded"] for d in actual["daily"]], [2, 1])
        self.assertEqual((per_lot["kpis"]["gross_pnl"], per_lot["kpis"]["net_pnl"]), (1500.0, 1375.0))
        self.assertEqual(days[0]["trades"][0]["pnl_rs"], 2000)   # input left unchanged


class LiveFilesTests(unittest.TestCase):
    def test_all_settings_for_paper_and_live_only(self):
        import shutil
        import tempfile

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_all_")
        try:
            def write(name, sheet, rows):
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([{"metric": "gap_type", "value": "GAP_UP"}]).to_excel(xw, sheet_name="summary", index=False)
                    pd.DataFrame(rows).to_excel(xw, sheet_name=sheet, index=False)
            a = {"entry_time": "2026-10-19 10:25:00", "side": "CE", "option_symbol": "X25000CE",
                 "exit_reason": "TRAILING_STOP_HIT", "pnl_rs": 1000.0, "pnl_points": 15.0}
            b = {"entry_time": "2026-10-19 13:04:00", "side": "PE", "option_symbol": "X25000PE",
                 "exit_reason": "SL_HIT", "pnl_rs": -650.0, "pnl_points": -10.0}
            # 19 Oct: one session restarted with another stop setting at 13:00.
            write("papertrade_19102026_102559_mtf1min_max2_sl25_v28.xlsx", "live_trade_events", [a])
            write("papertrade_19102026_130500_mtf1min_max2_sl10_v28.xlsx", "live_trade_events", [b])
            write("backtest_19102026_mtf1min_max2_sl25_v28_csv.xlsx", "trades", [a])
            write("backtest_19102026_mtf1min_max2_sl10_v28_csv.xlsx", "trades", [b])
            paper = webapp.compute_performance(webapp.collect_performance_days(tmp, "paper", "v28", webapp.ALL_SETTINGS))
            self.assertEqual((paper["kpis"]["trades"], paper["kpis"]["net_pnl"]), (2, 350.0))
            one = webapp.compute_performance(webapp.collect_performance_days(tmp, "paper", "v28", "mtf1min_max2_sl25"))
            self.assertEqual(one["kpis"]["trades"], 1)
            # Backtests are never mixed: "All" matches no backtest group.
            self.assertEqual(webapp.collect_performance_days(tmp, "backtest", "v28", webapp.ALL_SETTINGS), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_older_files_without_charges_get_estimated_charges(self):
        import shutil
        import tempfile

        import pandas as pd

        from scripts.option_charges import option_round_trip_charges

        tmp = tempfile.mkdtemp(prefix="perf_est_")
        try:
            def write(name, rows):
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([{"metric": "gap_type", "value": "GAP_UP"}]).to_excel(xw, sheet_name="summary", index=False)
                    pd.DataFrame(rows).to_excel(xw, sheet_name="live_trade_events", index=False)
            old = {"entry_time": "2026-10-21 10:00:00", "side": "CE", "option_symbol": "X25000CE", "exit_reason": "SL_HIT",
                   "entry_price": 194.30, "exit_price": 150.05, "qty": 65, "pnl_rs": -2876.25, "pnl_points": -44.25}
            new = {"entry_time": "2026-11-27 09:40:00", "side": "PE", "option_symbol": "X26000PE",
                   "exit_reason": "TRAILING_STOP_HIT", "entry_price": 100.0, "exit_price": 125.0, "qty": 65,
                   "pnl_rs": 1625.0, "pnl_points": 25.0, "charges_rs": 65.6, "net_pnl_rs": 1559.4}
            write("papertrade_21102026_093200_mtf5min_max2_sl25_v28.xlsx", [old])     # before the charges columns
            write("papertrade_27112026_092500_mtf5min_max2_sl25_v28.xlsx", [new])
            res = webapp.compute_performance(webapp.collect_performance_days(tmp, "paper", "v28", webapp.ALL_SETTINGS))
            est = option_round_trip_charges(194.30, 150.05, 65)["total"]
            self.assertEqual(res["kpis"]["basis"], "net")
            self.assertAlmostEqual(res["kpis"]["charges"], round(est + 65.6, 2), places=2)
            self.assertEqual(res["kpis"]["charges_estimated_trades"], 1)
            self.assertAlmostEqual(res["daily"][0]["charges"], est, places=2)

            # Dashboard trade details: the old file now has charges too.
            from unittest import mock
            with mock.patch.object(webapp, "LOGS_DIR", tmp):
                payload, err = webapp.parse_trade_details_from_xlsx("papertrade_21102026_093200_mtf5min_max2_sl25_v28.xlsx")
            self.assertIsNone(err)
            self.assertEqual(payload["summary"]["total_charges_rs"], est)
            self.assertTrue(payload["summary"]["charges_estimated"])
            self.assertAlmostEqual(payload["summary"]["total_net_pnl_rs"], -2876.25 - est, places=2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_live_charges_recomputed_from_fill_prices(self):
        # 2 Dec 2026 live file: broker fills replaced pnl_rs (19.50) but charges_rs / net_pnl_rs
        # stayed from the signal prices (77.31 / -213.81), so the page showed 233 of charges.
        import shutil
        import tempfile
        from unittest import mock

        import pandas as pd

        from scripts.option_charges import option_round_trip_charges

        tmp = tempfile.mkdtemp(prefix="perf_livech_")
        try:
            name = "livetrade_02122026_094003_mtf5min_mfe_max2_sl25_v28.xlsx"
            rows = [{"entry_time": "2026-12-02 09:40:02", "side": "PE", "option_symbol": "X", "exit_reason": "LOW_MFE_EXIT",
                     "entry_price": 194.30, "exit_price": 194.60, "qty": 65, "pnl_rs": 19.5, "pnl_points": 0.3,
                     "charges_rs": 77.31, "net_pnl_rs": -213.81}]
            with pd.ExcelWriter(Path(tmp) / name) as xw:
                pd.DataFrame([{"metric": "gap_type", "value": "GAP_DOWN"}]).to_excel(xw, sheet_name="summary", index=False)
                pd.DataFrame(rows).to_excel(xw, sheet_name="live_trade_events", index=False)
            fill = option_round_trip_charges(194.30, 194.60, 65)["total"]
            res = webapp.compute_performance(webapp.collect_performance_days(tmp, "live", "v28", webapp.ALL_SETTINGS))
            self.assertAlmostEqual(res["kpis"]["charges"], fill, places=2)
            self.assertAlmostEqual(res["kpis"]["net_pnl"], round(19.5 - fill, 2), places=2)
            with mock.patch.object(webapp, "LOGS_DIR", tmp):
                payload, _ = webapp.parse_trade_details_from_xlsx(name)
            self.assertEqual(payload["summary"]["total_charges_rs"], fill)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_live_both_strategies_combined_paper_not(self):
        import shutil
        import tempfile

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_both_")
        try:
            def write(name, rows):
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([{"metric": "gap_type", "value": "GAP_UP"}]).to_excel(xw, sheet_name="summary", index=False)
                    pd.DataFrame(rows).to_excel(xw, sheet_name="live_trade_events", index=False)
            v30 = {"entry_time": "2026-11-27 09:40:00", "side": "CE", "option_symbol": "X26000CE",
                   "exit_reason": "EMERGENCY_SL_HIT", "pnl_rs": -1625.0, "pnl_points": -25.0}
            v28 = {"entry_time": "2026-11-30 10:12:00", "side": "PE", "option_symbol": "X25600PE",
                   "exit_reason": "TRAILING_STOP_HIT", "pnl_rs": 1300.0, "pnl_points": 20.0}
            write("livetrade_27112026_094003_mtf5min_mfe_max2_sl25_v30.xlsx", [v30])
            write("livetrade_30112026_101300_mtf5min_mfe_max2_sl25_v28.xlsx", [v28])
            write("papertrade_30112026_101300_mtf5min_mfe_max2_sl25_v30.xlsx", [v30])
            both = webapp.compute_performance(webapp.collect_performance_days(tmp, "live", webapp.BOTH_VARIANTS, webapp.ALL_SETTINGS))
            self.assertEqual((both["kpis"]["trades"], both["kpis"]["net_pnl"], both["kpis"]["trading_days"]), (2, -325.0, 2))
            # Paper runs both strategies at once, so "both" matches nothing there.
            self.assertEqual(webapp.collect_performance_days(tmp, "paper", webapp.BOTH_VARIANTS, webapp.ALL_SETTINGS), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_live_sessions_merged_per_day(self):
        import shutil
        import tempfile

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_live_")
        try:
            def write(name, rows):
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([{"metric": "gap_type", "value": "GAP_UP"}, {"metric": "cpr_type", "value": "WIDE"}]).to_excel(
                        xw, sheet_name="summary", index=False)
                    pd.DataFrame(rows).to_excel(xw, sheet_name="live_trade_events", index=False)
            a = {"entry_time": "2026-11-11 09:25:00", "side": "CE", "option_symbol": "NIFTY26N1724900CE",
                 "exit_reason": "TRAILING_STOP_HIT", "pnl_rs": 1950.0, "pnl_points": 30.0}
            b = {"entry_time": "2026-11-11 10:40:00", "side": "PE", "option_symbol": "NIFTY26N1724900PE",
                 "exit_reason": "EMERGENCY_SL_HIT", "pnl_rs": -1625.0, "pnl_points": -25.0}
            write("livetrade_11112026_090012_mtf5min_mfe_max2_sl25_v28.xlsx", [a])
            write("livetrade_11112026_101500_mtf5min_mfe_max2_sl25_v28.xlsx", [a, b])  # restart repeats trade a
            write("papertrade_11112026_090012_mtf5min_mfe_max2_sl25_v28.xlsx", [b])    # paper: not live
            days = webapp.collect_performance_days(tmp, "live", "v28", "mtf5min_mfe_max2_sl25")
            r = webapp.compute_performance(days)
            self.assertEqual((r["kpis"]["trades"], r["kpis"]["net_pnl"], r["kpis"]["basis"]), (2, 325.0, "gross"))
            self.assertEqual(r["daily"][0]["gap_type"], "GAP_UP")
        finally:
            webapp._PERF_CACHE.clear()
            shutil.rmtree(tmp, ignore_errors=True)


class PaperVsBacktestTests(unittest.TestCase):
    def test_common_days_and_same_basis(self):
        paper = [{"date": "2026-11-12", "trades": [t(887.0)]}, {"date": "2026-11-13", "trades": [t(-741.0)]},
                 {"date": "2026-11-14", "trades": [t(100.0)]}]                       # no backtest that day
        backtest = [{"date": "2026-11-05", "trades": [t(500.0, 450.0)]},             # before paper started
                    {"date": "2026-11-12", "trades": [t(1000.0, 920.0)]},
                    {"date": "2026-11-13", "trades": [t(-780.0, -927.0)]}]
        r = webapp.compare_paper_backtest(paper, backtest)
        self.assertEqual((r["common_days"], r["only_paper"], r["only_backtest"]), (2, ["2026-11-14"], []))
        # paper has no charges, so both sides are gross
        self.assertEqual(r["basis"], "gross")
        self.assertEqual((r["paper"]["kpis"]["net_pnl"], r["backtest"]["kpis"]["net_pnl"]), (146.0, 220.0))
        self.assertEqual(r["backtest"]["kpis"]["basis"], "gross")
        # with charges on both sides, both are net
        paper_net = [dict(d, trades=[t(x["pnl_rs"], x["pnl_rs"] - 70)]) for d, x in ((d, d["trades"][0]) for d in paper)]
        self.assertEqual(webapp.compare_paper_backtest(paper_net, backtest)["basis"], "net")
        self.assertIsNone(webapp.compare_paper_backtest(paper[2:], backtest)["paper"])   # no common day

    def test_backtest_days_inside_the_paper_span_are_listed(self):
        paper = [{"date": "2026-11-11", "trades": []}, {"date": "2026-11-13", "trades": [t(10.0)]}]
        backtest = [{"date": d, "trades": [t(5.0)]} for d in ("2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13")]
        r = webapp.compare_paper_backtest(paper, backtest)
        self.assertEqual((r["common_days"], r["only_backtest"]), (2, ["2026-11-12"]))

    def test_late_paper_start_left_out_unless_asked(self):
        # 9 Nov: paper restarted at 11:28 and missed the backtest's 09:25 trade; 13 Nov restarted
        # before the open (harmless); 12 Nov has no session logs (kept).
        paper = [{"date": "2026-11-09", "sessions": ["08:47", "11:28"], "trades": [t(3253.0)]},
                 {"date": "2026-11-12", "trades": []},
                 {"date": "2026-11-13", "sessions": ["08:50", "09:12"], "trades": [t(-702.0)]}]
        backtest = [{"date": "2026-11-09", "trades": [t(-1690.0)]}, {"date": "2026-11-12", "trades": []},
                    {"date": "2026-11-13", "trades": [t(-455.0)]}]
        r = webapp.compare_paper_backtest(paper, backtest)
        self.assertEqual((r["common_days"], r["late_start"]), (2, [{"date": "2026-11-09", "start": "08:47, 11:28"}]))
        self.assertEqual(r["paper"]["kpis"]["net_pnl"], -702.0)
        r = webapp.compare_paper_backtest(paper, backtest, include_late=True)
        self.assertEqual((r["common_days"], r["paper"]["kpis"]["net_pnl"]), (3, 2551.0))

    def test_first_session_from_file_names(self):
        import shutil
        import tempfile

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_pvb_")
        try:
            row = {"entry_time": "2026-11-09 11:28:00", "side": "CE", "option_symbol": "X", "exit_reason": "TRAILING_STOP_HIT",
                   "pnl_rs": 3253.25, "pnl_points": 50.05}
            with pd.ExcelWriter(Path(tmp) / "papertrade_09112026_113819_mtf5min_mfe_max2_sl25_v28.xlsx") as xw:
                pd.DataFrame([row]).to_excel(xw, sheet_name="live_trade_events", index=False)
            for name in ("papertrade_09112026_112806_v28.txt", "papertrade_09112026_084734_v28.txt",
                         "papertrade_09112026_084736_v30.txt", "papertrade_01092026_091006_v28_main.txt"):
                (Path(tmp) / name).write_text("log", encoding="utf-8")
            days = webapp.collect_performance_days(tmp, "paper", "v28", "mtf5min_mfe_max2_sl25")
            self.assertEqual(days[0]["sessions"], ["08:47", "11:28"])   # the Excel's 11:38 is not a session start
            self.assertEqual(webapp.session_starts(tmp, "paper", "v28")["2026-09-01"], ["09:10"])
        finally:
            webapp._PERF_CACHE.clear()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_route(self):
        user = webapp.app.test_client()
        with user.session_transaction() as s:
            s["logged_in"] = True
        j = user.get("/api/performance/paper-vs-backtest?variant=v30&from=bad").get_json()
        self.assertTrue(j["ok"])
        self.assertEqual(j["selected"]["from"] if j["selected"] else "", "")
        self.assertEqual(webapp.app.test_client().get("/api/performance/paper-vs-backtest").status_code, 401)


class EntryTimeAndPeakTests(unittest.TestCase):
    def test_buckets(self):
        self.assertEqual([webapp.entry_time_bucket(f"2026-11-16 {hm}:00") for hm in ("09:24", "09:30", "10:29", "10:30", "13:05")],
                         ["09:15-09:29", "09:30-09:59", "10:00-10:29", "10:30-10:59", "11:00 or later"])
        self.assertEqual(webapp.entry_time_bucket(""), "")
        self.assertEqual([webapp.peak_bucket(p) for p in (0, 9.99, 10, 25.95, 30, 50, None)],
                         ["under +10", "under +10", "+10 to +20", "+20 to +30", "+30 to +50", "+50 or more", ""])
        self.assertEqual(webapp.trade_peak_points({"high": 134.5, "entry_price": 108.55}), 25.95)
        self.assertIsNone(webapp.trade_peak_points({"entry_price": 108.55}))           # old file: no high column

    def test_breakdowns_and_gave_back(self):
        def trade(entry, entry_price, high, pnl):
            return dict(t(pnl, entry=entry), entry_price=entry_price, high=high, exit_time=entry)
        days = [{"date": "2026-11-16", "trades": [
            trade("2026-11-16 09:24:00", 105.55, 127.05, -1690.0),     # peak +21.5, full stop loss
            trade("2026-11-16 09:44:00", 108.55, 134.50, 910.0),       # peak +25.95, a win
            trade("2026-11-16 10:40:00", 100.0, 105.0, -300.0),        # never well in profit
        ]}]
        r = webapp.compute_performance(days)
        self.assertEqual([(g["label"], g["count"]) for g in r["breakdowns"]["entry_time"]],
                         [("09:15-09:29", 1), ("09:30-09:59", 1), ("10:30-10:59", 1)])
        peak = {g["label"]: g for g in r["breakdowns"]["peak"]}
        self.assertEqual((peak["+20 to +30"]["count"], peak["+20 to +30"]["total"], peak["under +10"]["count"]), (2, -780.0, 1))
        gb = r["gave_back"]
        self.assertEqual((len(gb["trades"]), gb["total"], gb["trades"][0]["peak_points"], gb["trades"][0]["entry_time"]),
                         (1, -1690.0, 21.5, "09:24"))
        # files without a high column: no peak, nothing listed, the rest still works
        self.assertEqual(webapp.compute_performance([{"date": "2026-10-05", "trades": [t(-500)]}])["gave_back"]["trades"], [])


class StreakAndRollingTests(unittest.TestCase):
    def test_longest_run_and_recovery(self):
        self.assertEqual(webapp.longest_run([True, False, True, True, False]), 2)
        self.assertEqual(webapp.longest_run([]), 0)
        days = [{"date": f"2026-10-{n:02d}", "trades": [t(p, entry=f"2026-10-{n:02d} 09:30:00")]}
                for n, p in ((5, 1000), (6, -400), (7, -300), (8, 200), (9, 600), (12, -100))]
        r = webapp.compute_performance(days)
        k = r["kpis"]
        self.assertEqual((k["longest_losing_days"], k["longest_losing_trades"], k["max_drawdown"]), (2, 2, -700))
        # peak on the 5th, low on the 7th, back above the peak on the 9th: 4 trading days after the peak
        self.assertEqual(k["drawdown_recovery"], {"trough_date": "2026-10-07", "recovery_days": 4, "recovered": True})
        self.assertEqual([d["rolling"] for d in r["daily"]], [1000, 600, 300, 500, 1100, 1000])
        # still under water at the end
        k2 = webapp.compute_performance(days[:3])["kpis"]
        self.assertEqual((k2["drawdown_recovery"]["recovered"], k2["drawdown_recovery"]["recovery_days"]), (False, None))
        # a first-day loss counts from the start
        k3 = webapp.compute_performance([days[1], days[4]])["kpis"]
        self.assertEqual(k3["drawdown_recovery"]["recovery_days"], 2)

    def test_rolling_uses_ten_days(self):
        days = [{"date": f"2026-10-{n:02d}", "trades": [t(100, entry=f"2026-10-{n:02d} 09:30:00")]} for n in range(1, 13)]
        self.assertEqual([d["rolling"] for d in webapp.compute_performance(days)["daily"]][-3:], [1000, 1000, 1000])

    def test_trade_number_and_side(self):
        def trade(entry, side, pnl):
            return dict(t(pnl, entry=entry), side=side)
        days = [{"date": "2026-11-16", "trades": [trade("2026-11-16 09:44:00", "CE", 910.0), trade("2026-11-16 09:24:00", "PE", -1690.0)]},
                {"date": "2026-11-17", "trades": [trade("2026-11-17 09:30:00", "CE", 500.0)]}]
        b = webapp.compute_performance(days)["breakdowns"]
        self.assertEqual([(g["label"], g["count"], g["total"]) for g in b["trade_number"]],
                         [("1st trade of the day", 2, -1190.0), ("2nd trade of the day", 1, 910.0)])
        self.assertEqual([(g["label"], g["count"], g["total"]) for g in b["side"]], [("CE", 2, 1410.0), ("PE", 1, -1690.0)])


class LiveComparisonTests(unittest.TestCase):
    def test_pairs(self):
        import shutil
        import tempfile
        from unittest import mock

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_live_")
        try:
            def write(name, sheet, pnl):
                row = {"entry_time": "2026-11-27 09:30:00", "exit_time": "2026-11-27 09:45:00", "side": "CE",
                       "option_symbol": "X", "exit_reason": "TRAILING_STOP_HIT", "pnl_rs": pnl, "pnl_points": pnl / 65}
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([row]).to_excel(xw, sheet_name=sheet, index=False)
            write("livetrade_27112026_090012_mtf5min_mfe_max2_sl25_v30.xlsx", "live_trade_events", 900.0)
            write("papertrade_27112026_090012_mtf5min_mfe_max2_sl25_v30.xlsx", "live_trade_events", 965.0)
            write("backtest_27112026_mtf5min_mfe_max2_sl25_v30_csv.xlsx", "trades", 910.0)
            user = webapp.app.test_client()
            with user.session_transaction() as s:
                s["logged_in"] = True
            with mock.patch.object(webapp, "LOGS_DIR", tmp):
                def get(pair):
                    j = user.get(f"/api/performance/paper-vs-backtest?variant=v30&pair={pair}").get_json()
                    c = j["comparison"]
                    return (j["selected"]["actual"], j["selected"]["reference"],
                            c["paper"]["kpis"]["net_pnl"], c["backtest"]["kpis"]["net_pnl"])
                self.assertEqual(get("live-backtest"), ("live", "backtest", 900.0, 910.0))
                self.assertEqual(get("live-paper"), ("live", "paper", 900.0, 965.0))
                self.assertEqual(get("paper-backtest"), ("paper", "backtest", 965.0, 910.0))
                self.assertEqual(get("nonsense")[:2], ("paper", "backtest"))        # unknown pair: the default
                # v28 has no live results: nothing to compare, no error
                none = user.get("/api/performance/paper-vs-backtest?variant=v28&pair=live-backtest").get_json()
                self.assertEqual((none["selected"]["paper_settings"], none["comparison"]), ("", None))
        finally:
            webapp._PERF_CACHE.clear()
            shutil.rmtree(tmp, ignore_errors=True)


class CompareSettingsTests(unittest.TestCase):
    def test_common_days_and_basis(self):
        with_mfe = [{"date": "2026-11-11", "trades": [t(1000.0, 920.0)]}, {"date": "2026-11-12", "trades": [t(-500.0, -580.0)]}]
        without = [{"date": "2026-11-12", "trades": [t(-1700.0, -1780.0)]}, {"date": "2026-11-13", "trades": [t(300.0, 220.0)]}]
        r = webapp.compare_settings_days(with_mfe, without)
        self.assertEqual((r["common_days"], r["only_a"], r["only_b"], r["basis"]), (1, ["2026-11-11"], ["2026-11-13"], "net"))
        self.assertEqual((r["a"]["kpis"]["net_pnl"], r["b"]["kpis"]["net_pnl"]), (-580.0, -1780.0))
        self.assertIsNone(webapp.compare_settings_days(with_mfe[:1], without[1:])["a"])     # no common day

    def test_route_picks_two_different_groups(self):
        import shutil
        import tempfile
        from unittest import mock

        import pandas as pd

        tmp = tempfile.mkdtemp(prefix="perf_cs_")
        try:
            row = {"entry_time": "2026-11-12 09:30:00", "exit_time": "2026-11-12 09:45:00", "side": "CE", "option_symbol": "X",
                   "exit_reason": "TRAILING_STOP_HIT", "pnl_rs": 650.0, "pnl_points": 10.0, "net_pnl_rs": 570.0}
            for name, pnl in (("backtest_12112026_mtf5min_mfe_max2_sl25_v28_csv.xlsx", 650.0),
                              ("backtest_12112026_mtf5min_max2_sl25_v28_csv.xlsx", -1625.0),
                              ("backtest_12112026_mtf5min_mfe_max2_sl25_v30_csv.xlsx", 100.0)):
                with pd.ExcelWriter(Path(tmp) / name) as xw:
                    pd.DataFrame([dict(row, pnl_rs=pnl, net_pnl_rs=pnl - 80)]).to_excel(xw, sheet_name="trades", index=False)
            user = webapp.app.test_client()
            with user.session_transaction() as s:
                s["logged_in"] = True
            with mock.patch.object(webapp, "LOGS_DIR", tmp):
                j = user.get("/api/performance/compare-settings?source=backtest&variant=v28").get_json()
                sel = j["selected"]
                self.assertEqual({sel["a"], sel["b"]}, {"mtf5min_mfe_max2_sl25 (csv)", "mtf5min_max2_sl25 (csv)"})
                self.assertEqual(j["comparison"]["common_days"], 1)
                # asking for the same group twice still compares two different ones
                same = user.get("/api/performance/compare-settings?variant=v28&a=mtf5min_max2_sl25 (csv)&b=mtf5min_max2_sl25 (csv)").get_json()
                self.assertNotEqual(same["selected"]["a"], same["selected"]["b"])
                # v30 has one group only: nothing to compare
                one = user.get("/api/performance/compare-settings?variant=v30").get_json()
                self.assertEqual((one["selected"]["b"], one["comparison"]), ("", None))
            self.assertEqual(webapp.app.test_client().get("/api/performance/compare-settings").status_code, 401)
        finally:
            webapp._PERF_CACHE.clear()
            shutil.rmtree(tmp, ignore_errors=True)


class DeleteResultsTests(unittest.TestCase):
    KEEP = ["backtest_12112026_v30_vendor_base2.xlsx", "backtest_12112026_v28_vendor_base.xlsx",
            "backtest_12112026_mtf5min_sl25_v30_csv.xlsx", "papertrade_12112026_093200_vendor_base_v30.xlsx",
            "livetrade_12112026_093200_vendor_base_v30.xlsx", "strategy_v30.log"]
    GROUP = ["backtest_12112026_v30_vendor_base.xlsx", "backtest_13112026_v30_vendor_base.xlsx"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for name in self.KEEP + self.GROUP:
            path = Path(self.tmp) / name
            path.write_bytes(b"x")
            os.utime(path, (1_700_000_000, 1_700_000_000))
        patcher = mock.patch.object(webapp, "LOGS_DIR", self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = webapp.app.test_client()
        with self.user.session_transaction() as s:
            s["logged_in"] = True

    def files(self):
        return sorted(p.name for p in Path(self.tmp).iterdir() if p.is_file())

    def post(self, client=None, **body):
        return (client or self.user).post("/api/performance/delete", json={"source": "backtest", "variant": "v30",
                                                                          "settings": "vendor_base", **body})

    def test_moves_only_the_selected_group(self):
        r = self.post()
        j = r.get_json()
        self.assertEqual((r.status_code, j["ok"], j["moved"], j["failed"]), (200, True, 2, []))
        self.assertEqual(self.files(), sorted(self.KEEP))
        self.assertEqual(sorted(os.listdir(j["folder"])), self.GROUP)   # recoverable
        self.assertTrue(Path(j["folder"]).is_relative_to(Path(self.tmp) / "deleted_results"))
        self.assertNotIn("vendor_base", [g["settings"] for g in webapp.performance_groups(self.tmp)
                                         if g["source"] == "backtest" and g["variant"] == "v30"])
        self.assertEqual(self.post().status_code, 409)   # nothing left

    def test_refuses_paper_live_unknown_and_anonymous(self):
        for body in ({"source": "paper"}, {"source": "live"}, {"source": ""}, {"settings": ""}, {"variant": ""}):
            self.assertEqual(self.post(**body).status_code, 400)
        for body in ({"settings": "__all__"}, {"settings": "../x"}, {"variant": "v99"}):
            self.assertEqual(self.post(**body).status_code, 409)
        self.assertEqual(self.user.post("/api/performance/delete", json=["x"]).status_code, 400)
        self.assertEqual(self.user.get("/api/performance/delete").status_code, 405)
        self.assertEqual(self.post(client=webapp.app.test_client()).status_code, 401)
        self.assertEqual(self.files(), sorted(self.KEEP + self.GROUP))

    def test_nothing_moved_while_the_run_is_still_writing(self):
        os.utime(Path(self.tmp) / self.GROUP[1])
        r = self.post()
        self.assertEqual(r.status_code, 409)
        self.assertIn("last 2 minutes", r.get_json()["msg"])
        self.assertEqual(self.files(), sorted(self.KEEP + self.GROUP))

    def test_folder_name_is_safe_for_odd_settings(self):
        name = "backtest_12112026_mtf5min_max2_sl25_v28_csv.xlsx"
        (Path(self.tmp) / name).write_bytes(b"x")
        os.utime(Path(self.tmp) / name, (1_700_000_000, 1_700_000_000))
        j = self.post(variant="v28", settings="mtf5min_max2_sl25 (csv)").get_json()
        self.assertEqual(j["moved"], 1)
        self.assertRegex(os.path.basename(j["folder"]), r"^\d{8}_\d{6}_v28_mtf5min_max2_sl25_csv_?$")


class RouteTests(unittest.TestCase):
    def test_login_required_and_page(self):
        anon = webapp.app.test_client()
        self.assertEqual(anon.get("/api/performance").status_code, 401)
        self.assertEqual(anon.get("/performance").status_code, 302)
        user = webapp.app.test_client()
        with user.session_transaction() as s:
            s["logged_in"] = True
        html = user.get("/performance").get_data(as_text=True)
        self.assertIn("Equity curve", html)
        j = user.get("/api/performance?source=backtest&variant=v28&from=bad-date").get_json()
        self.assertTrue(j["ok"])
        self.assertEqual(j["selected"]["from"], "")  # invalid dates are ignored
        self.assertIn('href="/performance"', user.get("/").get_data(as_text=True))
        self.assertEqual(j["holidays"].get("2026-11-10"), "Diwali-Balipratipada")


class HolidayTests(unittest.TestCase):
    def test_load_market_holidays(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# header\n\n2026-11-10  # Diwali\n2026-12-25\nnot-a-date  # junk\n")
            self.assertEqual(webapp.load_market_holidays(path),
                             {"2026-11-10": "Diwali", "2026-12-25": "Market holiday"})
            self.assertEqual(webapp.load_market_holidays(os.path.join(tmp, "missing.txt")), {})


if __name__ == "__main__":
    unittest.main()

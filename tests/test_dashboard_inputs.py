"""The 2026-12-10 dashboard input fixes.

1. rebuild_dashboard reads data/panel.csv and never writes it; it scores through the last day the heat inputs
   (BTC price, ETH funding) exist, not the last basis day, and writes reports/heat_data.json atomically.
2. build_data_json: a day heat was not scored has no zone and no reliable flag. ATM IV is one helper for the chart
   and the health row: the refill file and the daily files, the daily files winning a shared day, averaged over the
   tenors both carry, and never the hourly atm_iv_*_p/t files. data_health reports the shipped series' last day,
   the raw day beside it, and ok/lag/ahead.
3. regime_tester.panel reads the three Coinalyze files by exact name, so coinalyze_ohlcv_1h.json is ignored; the alt
   basket drops a missing close instead of booking 0%; alt funding with no alt funding is a gap, not 0; a stale
   panel names where each input ends; panel.csv goes through a per-process tmp, so a failed write keeps the old file.
4. macro_pull declares nothing to data_guard and keeps exit 0 / 2; a download cut short keeps yesterday's file.
5. alt_ls_board writes the key, an unstamped record with its reason, and exits 3 when write_result raises; the
   ledger, the key and the record are all written tmp, synced and renamed.
6. results_io skips *.tmp files and tolerates a file that vanishes while inputs are hashed; a result is synced
   before it is renamed in.

The 2026-12-11 dashboard audit (item 13):
7. alt_ls_board shows funding and OI that are not yet on the newest close from at most two days before, with the
   day each value is from (fund_date, oi_date); an older value is not shown, and the rule's filter is unchanged.
"""

import ast
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

DAY = 86400


def _ms(day):
    return int(pd.Timestamp(day, tz="UTC").timestamp()) * 1000


def _heat_panel(days, seed=5):
    idx = pd.date_range(end="2026-12-07", periods=days, freq="D", tz="UTC")
    rng = np.random.default_rng(seed)
    price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, days))), index=idx)
    return pd.DataFrame({
        "btc_price": price,
        "eth_price": price * 0.05,
        "btc_funding": rng.normal(0, 0.01, days),
        "eth_funding": rng.normal(0, 0.01, days),
        "alt_funding": rng.normal(0, 0.01, days),
        "oi_spread": rng.normal(0, 0.1, days),
        "btc_oi_share": rng.uniform(0.3, 0.5, days),
        "basis_btc": rng.normal(5, 2, days),
        "basis_eth": rng.normal(5, 2, days),
        "alt_price": price * 0.3,
        "dispersion_14": rng.normal(0.05, 0.02, days),
    }, index=idx)


class RebuildDashboardLeavesThePanel(unittest.TestCase):
    def setUp(self):
        import rebuild_dashboard as rb
        self.rb = rb
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        self.panel_path = root / "data" / "panel.csv"
        self.out = root / "reports" / "heat_data.json"
        self.patches = [mock.patch.object(rb, "ROOT", root), mock.patch.object(rb, "PANEL", self.panel_path),
                        mock.patch.object(rb, "OUT", self.out)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_scores_through_heat_inputs_and_never_writes_the_panel(self):
        panel = _heat_panel(1200)
        panel.iloc[-10:, panel.columns.get_loc("basis_btc")] = np.nan  # basis stopped 10 days before the end
        panel.iloc[-10:, panel.columns.get_loc("basis_eth")] = np.nan
        panel.iloc[-2:, panel.columns.get_loc("eth_funding")] = np.nan  # the heat input ends 2 days before
        panel.to_csv(self.panel_path)
        before = self.panel_path.read_bytes(), self.panel_path.stat().st_mtime_ns

        with redirect_stdout(io.StringIO()) as printed:
            self.rb.main()

        self.assertEqual((self.panel_path.read_bytes(), self.panel_path.stat().st_mtime_ns), before)
        self.assertEqual(sorted(p.name for p in (Path(self.tmp.name) / "data").iterdir()), ["panel.csv"])
        heat = json.loads(self.out.read_text())
        self.assertEqual(heat["dates"][-1], panel.index[-3].date().isoformat())  # past the basis stop
        self.assertEqual(len(heat["dates"]), len(heat["heat"]))
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["heat_data.json"])  # no tmp left behind
        text = printed.getvalue()
        for line in ("ledger_heat", "ledger_forecast", "ledger_price"):
            self.assertIn(line, text)

    def test_a_failed_write_keeps_the_old_heat_file(self):
        self.out.parent.mkdir()
        self.out.write_text('{"dates": ["2026-11-28"]}')
        with mock.patch.object(self.rb.os, "fsync", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.rb.write_atomic(self.out, '{"dates": []}')
        self.assertEqual(self.out.read_text(), '{"dates": ["2026-11-28"]}')  # build_data_json can still read it
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["heat_data.json"])

    def test_clean_overlap_skips_a_missing_file(self):
        raw = Path(self.tmp.name) / "data" / "raw"
        raw.mkdir()
        (raw / "basis_btc_d.json").write_text(json.dumps([{"date": 1, "x": 1.0}, {"date": 1, "x": 2.0}, {"date": 2, "x": 3.0}]))
        with redirect_stdout(io.StringIO()):
            self.rb.clean_overlap()  # basis_eth_d.json does not exist
        self.assertEqual(json.loads((raw / "basis_btc_d.json").read_text()), [{"date": 2, "x": 3.0}])
        self.assertFalse((raw / "basis_eth_d.json").exists())


class Headline(unittest.TestCase):
    def setUp(self):
        import build_data_json as b
        self.b = b

    def test_no_zone_for_a_day_heat_was_not_scored(self):
        dates = ["2026-12-05", "2026-12-06", "2026-12-07"]
        regime, outlook = self.b.headline(dates, [0.1, 0.5, None], [1.0, 2.0, None])
        self.assertIsNone(regime["score"])
        self.assertIsNone(regime["zone"])
        self.assertIsNone(outlook["reliable"])
        self.assertIsNone(outlook["btc_10d"])
        self.assertEqual(regime["scored_through"], "2026-12-06")

    def test_scored_day_keeps_its_zone(self):
        dates = ["2026-12-06", "2026-12-07"]
        regime, outlook = self.b.headline(dates, [0.1, 0.5], [1.0, 2.0])
        self.assertEqual((regime["zone"], regime["score"], regime["scored_through"]), ("hot", 0.5, "2026-12-07"))
        self.assertIs(outlook["reliable"], False)  # the holdout failed
        self.assertEqual(self.b.headline(dates, [0.1, 0.1], [None, None])[0]["zone"], "middle")
        self.assertEqual(self.b.headline(dates, [0.1, -0.4], [None, None])[0]["zone"], "cold")


class AtmIvAndHealth(unittest.TestCase):
    def setUp(self):
        import build_data_json as b
        self.b = b
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self.tmp.name)
        self.patches = [mock.patch.object(b, "RAW", self.raw), mock.patch.object(b, "ROOT", self.raw)]
        for p in self.patches:
            p.start()
        days = pd.date_range("2026-11-20", "2026-12-09", freq="D")
        self.days = [d.date().isoformat() for d in days]
        # daily history through 11-28; "1" is a tenor only the old files carry
        old = [{"date": _ms(d), "1": 10.0, "7": 50.0, "30": 52.0, "90": 54.0} for d in self.days if d <= "2026-11-28"]
        old.append({"date": _ms("2026-11-27")})  # a later empty row is a gap, not a blank
        (self.raw / "atmiv_btc_1.json").write_text(json.dumps(old))
        # refills overlap the last two old days and run to 12-09
        gap = [{"date": _ms(d), "7": 60.0, "30": 62.0, "90": 64.0} for d in self.days if d >= "2026-11-27"]
        (self.raw / "atm_iv_btc_gap.json").write_text(json.dumps(gap))
        # an hourly window file under the refill stem: must not be read
        (self.raw / "atm_iv_btc_p1.json").write_text(json.dumps([{"date": _ms("2026-12-12"), "7": 999.0}]))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_old_files_win_shared_days_over_shared_tenors(self):
        got = self.b.atm_iv("btc")
        self.assertEqual(max(got), "2026-12-09")  # not 12-12 from the hourly file
        self.assertAlmostEqual(got["2026-11-20"], 52.0)  # mean of 7/30/90, without the old-only "1"
        self.assertAlmostEqual(got["2026-11-27"], 52.0)  # shared day: the old file, not blanked by its empty row
        self.assertAlmostEqual(got["2026-11-28"], 52.0)
        self.assertAlmostEqual(got["2026-11-29"], 62.0)  # first refill-only day
        self.assertEqual(self.b.atm_iv("eth"), {})

    def test_no_tenor_in_common_is_not_spliced(self):
        for keys in ({"60": 70.0, "180": 72.0}, {"7d": 70.0}):
            rows = [{"date": _ms(d), **keys} for d in self.days if d >= "2026-11-27"]
            (self.raw / "atm_iv_btc_gap.json").write_text(json.dumps(rows))
            got = self.b.atm_iv("btc")
            self.assertEqual(max(got), "2026-11-28", keys)  # the history stays, the refills stay out
            self.assertAlmostEqual(got["2026-11-28"], (10.0 + 50.0 + 52.0 + 54.0) / 4)  # its own tenors, unspliced

    def test_health_row_reads_what_the_chart_reads(self):
        dates = self.days[:-2]  # the panel ends 12-07
        shipped = [self.b.round_or_none(self.b.atm_iv("btc").get(d), 4) for d in dates]
        series = {"date": dates, "atm_iv_btc": shipped, "rr_btc": [1.0] * (len(dates) - 3) + [None] * 3}
        rows = {r["series"]: r for r in self.b.data_health(dates, series)}
        atm = rows["ATM IV"]
        self.assertEqual((atm["last"], atm["raw_last"], atm["status"]), ("2026-12-07", "2026-12-09", "ahead"))
        self.assertEqual(rows["Risk reversal 25d"]["last"], dates[-4])
        self.assertEqual(rows["Risk reversal 25d"]["status"], "lag")
        self.assertEqual(rows["Basis 90d"]["status"], "lag")  # nothing shipped
        # the old call still works and reports the raw day
        old_call = {r["series"]: r for r in self.b.data_health(self.days)}
        self.assertEqual((old_call["ATM IV"]["last"], old_call["ATM IV"]["status"]), ("2026-12-09", "ok"))

    def test_coinalyze_rows_compare_dates(self):
        def write(name, last):
            stamps = range(int(pd.Timestamp("2026-12-01", tz="UTC").timestamp()),
                           int(pd.Timestamp(last, tz="UTC").timestamp()) + 1, DAY)
            payload = {"symbols": {"BTC": "BTCUSDT_PERP.A"},
                       "data": [{"symbol": "BTCUSDT_PERP.A", "history": [{"t": t, "c": 1.0} for t in stamps]}]}
            (self.raw / name).write_text(json.dumps(payload))
        write("coinalyze_ohlcv-history.json", "2026-12-09")
        write("coinalyze_funding-rate-history.json", "2026-12-07")
        dates = [d for d in self.days if d <= "2026-12-07"]
        series = {"btc": [1.0] * len(dates), "btc_funding": [0.01] * len(dates)}
        rows = {r["series"]: r for r in self.b.data_health(dates, series)}
        self.assertEqual(rows["BTC, ETH, alt OHLCV"]["status"], "ahead")
        self.assertEqual(rows["Funding"]["status"], "ok")
        self.assertEqual(rows["Funding"]["rows"], 7)
        self.assertEqual(rows["Open interest"]["status"], "lag")  # no file, nothing shipped


class PanelInputs(unittest.TestCase):
    def setUp(self):
        from regime_tester import panel
        self.p = panel
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self.tmp.name) / "raw"
        self.raw.mkdir()
        self.patches = [mock.patch.object(panel, "RAW", self.raw),
                        mock.patch.object(panel, "OUT", Path(self.tmp.name) / "panel.csv")]
        for p in self.patches:
            p.start()
        self.start = int(pd.Timestamp("2026-11-01", tz="UTC").timestamp())

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write(self, name, values, days):
        """values: token -> function of day number, or None for no bar that day."""
        symbols = {tok: f"{tok}USDT_PERP.A" for tok in values}
        data = []
        for tok, fn in values.items():
            history = [{"t": self.start + i * DAY, "c": fn(i)} for i in range(days) if fn(i) is not None]
            data.append({"symbol": symbols[tok], "history": history})
        (self.raw / name).write_text(json.dumps({"symbols": symbols, "data": data}))

    def standard(self, price_days=30, funding_days=30, oi_days=30):
        self.write("coinalyze_ohlcv-history.json", {"BTC": lambda i: 100.0 + i, "ETH": lambda i: 10.0,
                                                    "A1": lambda i: 1.1 ** i, "A2": lambda i: None if i == 10 else 1.0},
                   price_days)
        self.write("coinalyze_funding-rate-history.json", {"BTC": lambda i: 0.01, "ETH": lambda i: 0.01,
                                                          "A1": lambda i: 0.02, "A2": lambda i: None if i == 5 else 0.04},
                   funding_days)
        self.write("coinalyze_open-interest-history.json", {"BTC": lambda i: 100.0, "ETH": lambda i: 50.0,
                                                           "A1": lambda i: 10.0, "A2": lambda i: 10.0}, oi_days)

    def test_a_series_the_map_does_not_name_is_skipped(self):
        self.standard()
        path = self.raw / "coinalyze_funding-rate-history.json"
        payload = json.loads(path.read_text())
        payload["data"].append({"symbol": "1000PEPEUSDT_PERP.A",
                                 "history": [{"t": self.start + i * DAY, "c": 9.0} for i in range(30)]})
        path.write_text(json.dumps(payload))
        inputs = self.p.load_inputs()
        self.assertNotIn("1000PEPEUSDT_PERP.A", inputs["funding"].columns)
        self.assertIn("BTC", inputs["funding"].columns)
        panel = self.p.build()
        self.assertEqual(float(panel["btc_funding"].iloc[-1]), 0.01)

    def test_exact_names_ignore_the_hourly_file(self):
        self.standard()
        # the hourly file sorts after the daily one and carries other closes and a token of its own
        self.write("coinalyze_ohlcv_1h.json", {"BTC": lambda i: 999.0, "ZZZ": lambda i: 5.0 * (i + 1)}, 30)
        self.write("coinalyze_funding_1h.json", {"BTC": lambda i: 9.0}, 30)
        panel = self.p.build()
        self.assertEqual(float(panel["btc_price"].iloc[0]), 100.0)
        self.assertEqual(float(panel["btc_funding"].iloc[-1]), 0.01)
        self.assertNotIn("ZZZ", self.p.load_inputs()["price"].columns)

    def test_alt_basket_and_alt_funding_leave_gaps_out(self):
        self.standard()
        panel = self.p.build()
        ret = panel["alt_price"].pct_change(fill_method=None)
        day = panel.index
        # A2 has no close on day 10: days 10 and 11 are A1's 10% alone, not (10% + 0%) / 2
        self.assertAlmostEqual(float(ret.loc[day[10]]), 0.10)
        self.assertAlmostEqual(float(ret.loc[day[11]]), 0.10)
        self.assertAlmostEqual(float(ret.loc[day[12]]), 0.05)
        # A2 has OI but no funding on day 5: its weight leaves too, so A1's 0.02, not (0.02 * 10) / 20
        self.assertAlmostEqual(float(panel.loc[day[5], "alt_funding"]), 0.02)
        self.assertAlmostEqual(float(panel.loc[day[6], "alt_funding"]), 0.03)

    def test_no_alt_funding_is_a_gap_not_zero(self):
        self.write("coinalyze_ohlcv-history.json", {"BTC": lambda i: 100.0, "ETH": lambda i: 10.0, "A1": lambda i: 1.0}, 10)
        self.write("coinalyze_funding-rate-history.json", {"BTC": lambda i: 0.01, "ETH": lambda i: 0.01,
                                                          "A1": lambda i: None if i == 5 else 0.02}, 10)
        self.write("coinalyze_open-interest-history.json", {"BTC": lambda i: 100.0, "ETH": lambda i: 50.0, "A1": lambda i: 10.0}, 10)
        panel = self.p.build()
        self.assertEqual(len(panel), 10)  # the row gate is btc_price and btc_funding; an interior gap stays a row
        self.assertTrue(np.isnan(panel["alt_funding"].iloc[5]))
        self.assertAlmostEqual(float(panel["alt_funding"].iloc[6]), 0.02)

    def test_stale_message_names_each_input_end(self):
        self.standard(price_days=30, funding_days=28, oi_days=27)
        other = Path(self.tmp.name) / "panel.csv.tmp"  # another build's file in flight under the old shared name
        other.write_text("half a panel")
        price_end = date(2026, 11, 30)
        with redirect_stdout(io.StringIO()) as printed:
            with self.assertRaises(SystemExit) as stop:
                self.p.main(today=price_end + timedelta(days=4))
        message = str(stop.exception.code)
        # 11-28 has BTC price and funding but no OI at all: a partial day, so the panel ends 11-27
        self.assertTrue(message.startswith("STALE: panel is 7 days behind"), message)
        for part in ("btc_price 2026-11-30", "btc_funding 2026-11-28", "btc_oi 2026-11-27"):
            self.assertIn(part, message)
            self.assertIn(part, printed.getvalue())
        written = pd.read_csv(self.p.OUT, index_col=0)
        self.assertEqual(written.index[-1][:10], "2026-11-27")  # written before the check
        self.assertEqual(other.read_text(), "half a panel")  # its own tmp is per process, so another's is untouched
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["panel.csv", "panel.csv.tmp", "raw"])

    def test_a_day_with_only_btc_and_eth_is_dropped_from_the_tail(self):
        # a refresh cut short after the BTC/ETH chunks: the newest day has no alt price, funding or OI
        tokens = ["BTC", "ETH"] + [f"A{k}" for k in range(1, 11)]
        def frame(base, last_alt_day):
            return {t: (lambda i, t=t: base) if t in ("BTC", "ETH") else (lambda i, t=t: None if i > last_alt_day else base)
                    for t in tokens}
        self.write("coinalyze_ohlcv-history.json", frame(100.0, 28), 30)
        self.write("coinalyze_funding-rate-history.json", frame(0.01, 28), 30)
        self.write("coinalyze_open-interest-history.json", frame(10.0, 28), 30)
        panel = self.p.build()
        self.assertEqual(panel.index[-1], pd.Timestamp(self.start + 28 * DAY, unit="s", tz="UTC"))
        self.assertFalse(panel[["alt_price", "oi_spread", "btc_oi_share", "alt_funding"]].iloc[-1].isna().any())
        # a full day is kept, and an interior thin day is never touched
        self.write("coinalyze_ohlcv-history.json", {t: (lambda i: 100.0) for t in tokens}, 30)
        self.write("coinalyze_funding-rate-history.json", {t: (lambda i: 0.01) for t in tokens}, 30)
        self.write("coinalyze_open-interest-history.json",
                   {t: (lambda i, t=t: None if (t != "BTC" and t != "ETH" and i == 12) else 10.0) for t in tokens}, 30)
        self.assertEqual(len(self.p.build()), 30)

    def test_a_failed_write_keeps_the_old_panel(self):
        self.standard()
        self.p.OUT.write_text("the previous panel\n")
        with mock.patch.object(self.p.os, "fsync", side_effect=OSError(28, "No space left on device")), \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError):
                self.p.main(today=date(2026, 12, 1))
        self.assertEqual(self.p.OUT.read_text(), "the previous panel\n")
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["panel.csv", "raw"])


class MacroPull(unittest.TestCase):
    def setUp(self):
        import macro_pull as mp
        self.mp = mp
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dash = root / "data.json"
        self.dash.write_text(json.dumps({"series": {"date": ["2026-12-01", "2026-12-02", "2026-12-03"]}}))
        self.patches = [mock.patch.object(mp, "OUT", str(root / "macro")), mock.patch.object(mp, "DASH", str(self.dash)),
                        mock.patch.object(mp, "FAILED", []),
                        # never declare to the real ops/manifests: the box's data/macro manifest is tracked in git
                        mock.patch.object(mp, "declare_writes", lambda *_a, **_k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    TODAY = date(2026, 12, 3)

    def fake_pull(self, fail=()):
        def pull(names):
            for name in names:
                path = Path(self.mp.path_of(name))
                if name in fail:
                    self.mp.FAILED.append(f"{name}: URLError: stubbed")
                elif path.suffix == ".csv":
                    path.write_text(f"observation_date,{name}\n2026-11-30,1.5\n2026-12-02,2.5\n")
                else:
                    path.write_text(json.dumps([{"date": str(int(pd.Timestamp(d, tz="UTC").timestamp())),
                                                 "totalCirculating": {"peggedUSD": 1e9}}
                                                for d in ("2026-12-01", "2026-12-02", "2026-12-03")]))
        return pull

    def test_no_utcnow(self):
        tree = ast.parse((REPO / "scripts" / "macro_pull.py").read_text())
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
                {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertNotIn("utcnow", names)

    def test_a_failed_declaration_is_a_partial_not_a_dead_run(self):
        # the files are written before the declaration; data_guard raising SystemExit (no manifest) used to kill the
        # run with exit 1, and recover reported macro as failed every day (2026-12-08 to 12-10)
        def refuse(*_a, **_k):
            raise SystemExit("data/macro: no manifest")
        with mock.patch.object(self.mp, "pull", self.fake_pull()), mock.patch.object(self.mp, "declare_writes", refuse), \
                redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as stop:
                self.mp.main(self.TODAY)
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("data_guard: data/macro: no manifest", out.getvalue())
        self.assertEqual(json.loads(self.dash.read_text())["series"]["macro_dxy"], [1.5, 2.5, 2.5])

    def test_all_fresh_exits_zero_and_stamps_the_dashboard(self):
        with mock.patch.object(self.mp, "pull", self.fake_pull()), redirect_stdout(io.StringIO()):
            self.mp.main(self.TODAY)  # returns: exit 0
        dash = json.loads(self.dash.read_text())
        self.assertEqual(dash["series"]["macro_dxy"], [1.5, 2.5, 2.5])
        self.assertTrue(dash["meta"]["as_of"]["macro"].endswith("Z"))
        self.assertEqual(dash["series"]["macro_stable_supply"], [2e9, 2e9, 2e9])

    def test_one_failed_source_exits_two(self):
        os.makedirs(self.mp.OUT)
        Path(self.mp.OUT, "VIXCLS.csv").write_text("observation_date,VIXCLS\n2026-11-30,20\n")
        with mock.patch.object(self.mp, "pull", self.fake_pull(fail=("VIXCLS",))), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as stop:
                self.mp.main(self.TODAY)
        self.assertEqual(stop.exception.code, 2)

    def test_a_download_cut_short_keeps_yesterdays_file(self):
        os.makedirs(self.mp.OUT)
        path = os.path.join(self.mp.OUT, "DGS10.csv")
        Path(path).write_text("observation_date,DGS10\n2026-11-28,4.1\n")
        body = ("observation_date,DGS10\n" + "".join(f"2026-11-{d:02d},4.{d}\n" for d in range(1, 30))).encode()

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(self.mp.urllib.request, "urlopen", side_effect=lambda req, timeout: Response(body)), \
                mock.patch.object(self.mp.time, "sleep"):
            with mock.patch.object(self.mp.os, "fsync", side_effect=OSError(28, "No space left on device")):
                self.mp.pull(["DGS10"])
                self.assertEqual(self.mp.saved("DGS10").iloc[-1], 4.1)  # the old file is still usable
            self.assertEqual(Path(path).read_text(), "observation_date,DGS10\n2026-11-28,4.1\n")
            self.assertEqual(os.listdir(self.mp.OUT), ["DGS10.csv"])  # no tmp left behind
            self.assertEqual(len(self.mp.FAILED), 1)
            self.mp.pull(["DGS10"])
            self.assertEqual(len(self.mp.FAILED), 1)
        self.assertEqual(Path(path).read_bytes(), body)
        self.assertEqual(os.listdir(self.mp.OUT), ["DGS10.csv"])


def _xs_panel(folder, days=420, gap_day=None):
    idx = pd.date_range(end="2026-12-07", periods=days, freq="D")
    rng = np.random.default_rng(11)
    for i, sym in enumerate(["BTC", "AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]):
        close = 10 * np.exp(np.cumsum(rng.normal(0.001 * (i - 3), 0.03, days)))
        frame = pd.DataFrame({"date": idx.strftime("%Y-%m-%d"), "close": close, "volume_usd": 5e7,
                              "funding_rate": rng.normal(0.0002, 0.0001, days), "oi_usd": 5e7})
        if gap_day is not None:
            frame = frame[frame["date"] != gap_day]
        frame.to_csv(os.path.join(folder, f"binance_{sym}USDT.csv"), index=False)
    return idx


class LsBoardUnstamped(unittest.TestCase):
    def setUp(self):
        import alt_ls_board as board
        from regime_tester import results_io
        self.board, self.results_io = board, results_io
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.panel = os.path.join(root, "panel_xs")
        os.makedirs(self.panel)
        self.key = os.path.join(root, "keys", "ls_board.json")
        self.patches = [mock.patch.object(board, "ROOT", root), mock.patch.object(board, "PANEL", self.panel),
                        mock.patch.object(board, "KEY", self.key),
                        mock.patch.object(board, "LEDGER", os.path.join(root, "results", "ls_ledger.csv")),
                        mock.patch.object(board, "is_crypto", lambda sym: True),
                        mock.patch.object(sys, "argv", ["alt_ls_board.py", "--mode", "xs"])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_write_result_failure_keeps_the_key_records_the_reason_and_exits_3(self):
        _xs_panel(self.panel)
        boom = ValueError("Out of range float values are not JSON compliant")
        with mock.patch.object(self.results_io, "write_result", side_effect=boom), \
                redirect_stdout(io.StringIO()) as printed:
            with self.assertRaises(SystemExit) as stop:
                self.board.main()
        self.assertEqual(stop.exception.code, 3)
        self.assertTrue(os.path.exists(self.key))
        day = datetime.now(timezone.utc).date().isoformat()
        record = json.loads(Path(self.tmp.name, "results", f"{day}_ls_board.unstamped.json").read_text())
        self.assertEqual(record["unstamped_reason"], "ValueError: Out of range float values are not JSON compliant")
        self.assertIn("ValueError: Out of range float values", printed.getvalue().strip().splitlines()[-1])

    def test_ledger_key_and_record_go_through_the_synced_writer(self):
        _xs_panel(self.panel)
        real, written = self.board.write_atomic, []

        def spy(path, write):
            written.append(os.path.relpath(path, self.tmp.name))
            real(path, write)

        with mock.patch.object(self.board, "write_atomic", side_effect=spy), \
                mock.patch.object(self.results_io, "write_result", side_effect=RuntimeError("no stamp")), \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.board.main()
        day = datetime.now(timezone.utc).date().isoformat()
        self.assertEqual(written, [os.path.join("results", "ls_ledger.csv"), os.path.join("keys", "ls_board.json"),
                                   os.path.join("results", f"{day}_ls_board.unstamped.json")])

    def test_a_write_cut_short_keeps_the_old_ledger(self):
        ledger = os.path.join(self.tmp.name, "results", "ls_ledger.csv")
        os.makedirs(os.path.dirname(ledger))
        Path(ledger).write_text("week,side,symbol\n2026-11-30,long,AAA\n")

        def half(fh):
            fh.write("week,side")
            raise OSError(28, "No space left on device")

        with self.assertRaises(OSError):
            self.board.write_atomic(ledger, half)
        with mock.patch.object(self.board.os, "fsync", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.board.write_atomic(ledger, lambda fh: fh.write("week\n"))
        self.assertEqual(Path(ledger).read_text(), "week,side,symbol\n2026-11-30,long,AAA\n")
        self.assertEqual(os.listdir(os.path.dirname(ledger)), ["ls_ledger.csv"])

    def test_a_missing_close_seven_days_back_is_null_and_the_stamp_holds(self):
        idx = _xs_panel(self.panel, gap_day=(pd.Timestamp("2026-12-07") - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
        seen = {}

        def fake_write_result(name, payload, inputs):
            self.results_io.payload_sha256(payload)  # allow_nan=False: raises on any NaN or inf left in
            seen["payload"] = payload
            return os.path.join(self.tmp.name, "results", "stamped.json")

        with mock.patch.object(self.results_io, "write_result", side_effect=fake_write_result), \
                redirect_stdout(io.StringIO()):
            self.board.main()  # no exit 3
        listed = seen["payload"]["longs"] + seen["payload"]["shorts"]
        self.assertTrue(listed)
        self.assertTrue(all(r["rs7"] is None for r in listed))
        self.assertEqual(seen["payload"]["as_of"], idx[-1].date().isoformat())
        self.assertEqual(json.loads(Path(self.key).read_text())["as_of"], seen["payload"]["as_of"])

    def test_funding_and_oi_not_yet_on_the_newest_close_are_shown_from_the_day_before_with_that_date(self):
        # audit 2026-12-11 item 13: funding and OI land after the close, so every hosted row had them null
        idx = _xs_panel(self.panel)
        last, before = idx[-1].strftime("%Y-%m-%d"), idx[-2].strftime("%Y-%m-%d")
        for name in os.listdir(self.panel):
            path = os.path.join(self.panel, name)
            frame = pd.read_csv(path)
            frame.loc[frame["date"] == last, ["funding_rate", "oi_usd"]] = np.nan
            frame.to_csv(path, index=False)
        seen = {}

        def fake_write_result(name, payload, inputs):
            self.results_io.payload_sha256(payload)
            seen["payload"] = payload
            return os.path.join(self.tmp.name, "results", "stamped.json")

        with mock.patch.object(self.results_io, "write_result", side_effect=fake_write_result), \
                redirect_stdout(io.StringIO()):
            self.board.main()
        payload = seen["payload"]
        listed = payload["longs"] + payload["shorts"]
        self.assertTrue(listed)
        self.assertEqual(payload["as_of"], last)
        for r in listed:
            self.assertIsNotNone(r["fund_bps_day"], r)
            self.assertEqual((r["fund_date"], r["oi_chg30"], r["oi_date"]), (before, 0.0, before), r)
        self.assertIn("fund_date and oi_date", payload["dated_readings"])


class LsBoardDatedReadings(unittest.TestCase):
    def test_a_reading_carried_at_most_two_days_names_its_day(self):
        import alt_ls_board as b
        idx = pd.date_range("2026-11-01", periods=40, freq="D")
        closes = pd.DataFrame({"A": np.linspace(1, 2, 40), "B": np.linspace(1, 3, 40), "C": np.linspace(2, 1, 40)},
                              index=idx)
        btc = pd.Series(np.linspace(100, 110, 40), index=idx)
        fund = pd.DataFrame({"A": 0.0001, "B": 0.0002, "C": 0.0003}, index=idx)
        fund.loc[idx[-2:], "A"] = np.nan  # last value two days back: shown, dated
        fund.loc[idx[-3:], "B"] = np.nan  # three days back: not shown
        oi = pd.DataFrame({"A": 1e8, "B": 1e8, "C": np.linspace(1e8, 2e8, 40)}, index=idx)
        oi.loc[idx[-1], "A"] = np.nan
        oi.loc[idx[-3:], "B"] = np.nan
        sig = b.signals_at(closes, fund, oi, btc, idx[-1])
        day = lambda i: idx[i].date().isoformat()  # noqa: E731
        self.assertAlmostEqual(sig.loc["A", "fund_last"], 0.0001)
        self.assertEqual(sig.loc["A", "fund_date"], day(-3))
        self.assertTrue(pd.isna(sig.loc["B", "fund_last"]))
        self.assertTrue(pd.isna(sig.loc["B", "fund_date"]))
        self.assertEqual((sig.loc["C", "fund_last"], sig.loc["C", "fund_date"]), (0.0003, day(-1)))
        self.assertAlmostEqual(sig.loc["A", "oi_chg30"], 0.0)
        self.assertEqual(sig.loc["A", "oi_date"], day(-2))
        self.assertTrue(pd.isna(sig.loc["B", "oi_chg30"]))
        self.assertTrue(pd.isna(sig.loc["B", "oi_date"]))
        c = oi["C"]
        self.assertAlmostEqual(sig.loc["C", "oi_chg30"], c.iloc[-1] / c.iloc[-31] - 1)
        self.assertEqual(sig.loc["C", "oi_date"], day(-1))
        # fund_pct stays the third column; its 3-day age cut (2026-12-17) is tested in tests/test_ls_funding_age.py
        self.assertEqual(list(sig.columns[:3]), ["rs30", "rs7", "fund_pct"])

    def test_a_carried_oi_change_is_still_thirty_days_and_its_base_is_never_carried(self):
        import alt_ls_board as b
        idx = pd.date_range("2026-11-01", periods=40, freq="D")
        closes = pd.DataFrame({"A": np.linspace(1, 2, 40), "B": np.linspace(1, 3, 40)}, index=idx)
        btc = pd.Series(np.linspace(100, 110, 40), index=idx)
        oi = pd.DataFrame({"A": np.arange(40) * 1e6 + 1e8, "B": np.arange(40) * 1e6 + 1e8}, index=idx)
        oi.loc[idx[-2:], "A"] = np.nan  # the newest OI is two days back
        oi.loc[idx[-31], "B"] = np.nan  # the day 30 before the newest one has no OI
        sig = b.signals_at(closes, pd.DataFrame(), oi, btc, idx[-1])
        a = oi["A"]
        self.assertAlmostEqual(sig.loc["A", "oi_chg30"], a.iloc[-3] / a.iloc[-33] - 1)  # 30 days ending on its date
        self.assertEqual(sig.loc["A", "oi_date"], idx[-3].date().isoformat())
        # no base on the day 30 before: no reading, and the reading two days back is not read through a carried base
        bb = oi["B"]
        self.assertAlmostEqual(sig.loc["B", "oi_chg30"], bb.iloc[-2] / bb.iloc[-32] - 1)
        self.assertEqual(sig.loc["B", "oi_date"], idx[-2].date().isoformat())
        oi.loc[idx[-33:-30], "B"] = np.nan  # no base for any of the last three days
        sig = b.signals_at(closes, pd.DataFrame(), oi, btc, idx[-1])
        self.assertTrue(pd.isna(sig.loc["B", "oi_chg30"]))
        self.assertTrue(pd.isna(sig.loc["B", "oi_date"]))


class ResultsIoInputs(unittest.TestCase):
    def setUp(self):
        from regime_tester import results_io
        self.r = results_io
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "panel_xs")
        os.makedirs(self.dir)
        for name in ("a.csv", "b.csv", "b.csv.tmp", ".hidden"):
            Path(self.dir, name).write_text(name * 10)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tmp_and_dot_files_are_skipped(self):
        got = self.r._describe_input(self.tmp.name, "panel_xs")
        self.assertEqual(got["files"], 2)
        self.assertEqual(got["bytes"], len("a.csv" * 10) + len("b.csv" * 10))

    def test_a_file_that_vanishes_is_left_out(self):
        real_hash, real_stat = self.r._sha256_file, os.stat

        def hash_gone(path):
            if path.endswith("a.csv"):
                raise FileNotFoundError(path)  # renamed between the stat and the hash
            return real_hash(path)

        def stat_gone(path, *args, **kwargs):
            if str(path).endswith("b.csv"):
                raise FileNotFoundError(path)  # renamed between the listing and the stat
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(self.r, "_sha256_file", side_effect=hash_gone):
            self.assertEqual(self.r._describe_input(self.tmp.name, "panel_xs")["files"], 1)
        with mock.patch.object(self.r.os, "stat", side_effect=stat_gone):
            self.assertEqual(self.r._describe_input(self.tmp.name, "panel_xs")["files"], 1)
        Path(self.tmp.name, "one.json").write_text("{}")
        with mock.patch.object(self.r, "_sha256_file", side_effect=FileNotFoundError("gone")):
            self.assertEqual(self.r._describe_input(self.tmp.name, "one.json")["kind"], "missing")

    def test_a_result_is_synced_before_it_is_renamed_in(self):
        script = Path(self.tmp.name, "scripts", "writer.py")
        script.parent.mkdir()
        script.write_text("print('hi')\n")
        calls = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            calls.append("fsync")
            real_fsync(fd)

        def replace(src, dst):
            calls.append(("replace", os.path.basename(dst)))
            real_replace(src, dst)

        with mock.patch.object(self.r.os, "fsync", side_effect=fsync), \
                mock.patch.object(self.r.os, "replace", side_effect=replace):
            out = self.r.write_result("thing", {"n": 1}, inputs=["panel_xs"], root=self.tmp.name, argv0=str(script))
        name = os.path.basename(out)
        self.assertEqual(calls, ["fsync", ("replace", name)])
        self.assertEqual(json.loads(Path(out).read_text())["n"], 1)


if __name__ == "__main__":
    unittest.main()

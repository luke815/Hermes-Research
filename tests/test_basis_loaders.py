"""The loaders read only the right quantity, and laevitas_refresh's _v files win (backlog N10).

The basis files hold venue rows (the 90-day annualized basis per exchange) to
2026-11-04 and rows keyed by tenor for 11-05..11-28: the OI-weighted tenor curve,
a different quantity the retired MCP job saved under the same stem. The panel,
the dashboard builder and the derivatives card average venue rows only, and a
day the producer's <stem>_v.json also has comes from that file.
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
import build_data_json as b  # noqa: E402
from regime_tester import derivatives, panel  # noqa: E402


def _ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _write(directory, name, rows):
    (Path(directory) / name).write_text(json.dumps(rows))


def _store(directory):
    """Old venue rows 11-02..11-04, the tenor curve 11-05..11-06, the producer's rows 11-04..11-06."""
    _write(directory, "basis_btc_ai1.json",
           [{"date": _ms("2026-11-02"), "BINANCE": 4.0, "OKX": 6.0},
            {"date": _ms("2026-11-03"), "BINANCE": 5.0, "OKX": 7.0, "HUOBI": None},
            {"date": _ms("2026-11-04"), "BINANCE": 6.0, "OKX": 8.0},
            {"date": _ms("2026-11-05"), "7": 1.0, "30": 2.0, "90": 3.0},
            {"date": _ms("2026-11-06"), "7": 1.0, "30": 2.0, "90": 3.0}])
    # a later-sorting old name still loses to the producer's file
    _write(directory, "basis_btc_z.json", [{"date": _ms("2026-11-04"), "BINANCE": 60.0, "OKX": 80.0}])
    _write(directory, "basis_btc_v.json",
           [{"date": _ms("2026-11-04"), "BINANCE": 6.5, "OKX": 8.5},
            {"date": _ms("2026-11-05"), "BINANCE": 2.0, "OKX": 4.0, "DERIBIT": 3.0},
            {"date": _ms("2026-11-06"), "BINANCE": 1.0, "DERIBIT": 3.0, "HUOBI": None}])
    _write(directory, "oiw_funding_btc_ai1.json",
           [{"date": _ms(d), "funding": 0.01, "funding_c": 0.01, "funding_u": 0.01}
            for d in ("2026-11-04", "2026-11-05")])
    _write(directory, "oiw_funding_btc_v.json",
           [{"date": _ms(d), "funding": 0.02, "funding_c": 0.02, "funding_u": 0.02}
            for d in ("2026-11-05", "2026-11-06")])
    _write(directory, "rv_btc_ai1.json", [{"date": _ms("2026-11-05"), "7": 40.0, "30": 50.0}])
    _write(directory, "rv_btc_v.json", [{"date": _ms(d), "7": 60.0, "30": 70.0} for d in ("2026-11-05", "2026-11-06")])


class VenueMean(unittest.TestCase):
    def test_venue_rows_only(self):
        self.assertEqual(panel.venue_mean({"date": 1, "BINANCE": 4.0, "OKX": 6.0, "HUOBI": None}), 5.0)
        self.assertIsNone(panel.venue_mean({"date": 1, "7": 4.0, "30": 6.0}))
        self.assertIsNone(panel.venue_mean({"date": 1, "BINANCE": 4.0, "30": 6.0}))  # a mix is neither
        self.assertIsNone(panel.venue_mean({"date": 1}))


class PanelBasis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(panel, "RAW", Path(self.tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        _store(self.tmp.name)

    def by_day(self):
        series = panel.load_basis("BTC")
        return {ts.date().isoformat(): value for ts, value in series.items()}

    def test_digit_keyed_rows_are_ignored_and_the_v_file_wins_a_shared_day(self):
        got = self.by_day()
        self.assertEqual(sorted(got), ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"])
        self.assertEqual(got["2026-11-03"], 6.0)  # HUOBI null is left out, not a zero
        self.assertEqual(got["2026-11-04"], 7.5)  # the _v row, not 7.0 (ai1) or 70.0 (z)
        self.assertEqual(got["2026-11-05"], 3.0)  # venue mean, not the tenor mean 2.0
        self.assertEqual(got["2026-11-06"], 2.0)

    def test_without_the_v_file_the_tenor_days_are_absent_not_spliced(self):
        (Path(self.tmp.name) / "basis_btc_v.json").unlink()
        got = self.by_day()
        self.assertEqual(sorted(got), ["2026-11-02", "2026-11-03", "2026-11-04"])
        self.assertEqual(got["2026-11-04"], 70.0)  # the last old file read, as before


class DashboardSeries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.object(b, "RAW", Path(self.tmp.name)), mock.patch.object(b, "ROOT", REPO)):
            patch.start()
            self.addCleanup(patch.stop)
        _store(self.tmp.name)

    def test_build_data_json_reads_the_v_files(self):
        got = b.laevitas_series()
        self.assertEqual(got["basis_btc"], {"2026-11-02": 5.0, "2026-11-03": 6.0, "2026-11-04": 7.5,
                                            "2026-11-05": 3.0, "2026-11-06": 2.0})
        self.assertEqual(got["oiw_funding_btc"], {"2026-11-04": 0.01, "2026-11-05": 0.02, "2026-11-06": 0.02})
        self.assertEqual(got["rv_btc"], {"2026-11-05": 65.0, "2026-11-06": 65.0})
        self.assertEqual(got["basis_eth"], {})

    def test_health_counts_days_once_and_basis_venue_days_only(self):
        rows = {r["series"]: r for r in b.data_health(["2026-11-06"])}
        basis = rows["Basis 90d"]
        self.assertEqual((basis["raw_last"], basis["rows"], basis["status"]), ("2026-11-06", 5, "ok"))
        self.assertEqual(rows["OI-weighted funding"]["rows"], 3)  # 11-05 is in both files, counted once
        self.assertEqual(rows["Realized vol"]["rows"], 2)


class DerivativesCard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(derivatives, "RAW", Path(self.tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        _store(self.tmp.name)

    def test_the_card_reads_the_v_files(self):
        out = derivatives.market_measures()
        basis = {ts.date().isoformat(): v for ts, v in out["basis_venue_btc"].dropna().items()}
        self.assertEqual(basis, {"2026-11-02": 5.0, "2026-11-03": 6.0, "2026-11-04": 7.5,
                                 "2026-11-05": 3.0, "2026-11-06": 2.0})
        funding = {ts.date().isoformat(): v for ts, v in out["funding_oiw_btc"].dropna().items()}
        self.assertEqual(funding, {"2026-11-04": 0.01, "2026-11-05": 0.02, "2026-11-06": 0.02})


class ResearchLoaders(unittest.TestCase):
    """The two research scripts with their own basis loaders take venue rows only, so a rerun does not pool the
    tenor curve with the _v venue rows on 11-05..11-06."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _store(self.tmp.name)

    def test_c2_rerun_pools_venue_rows_only(self):
        import c2_rerun
        with mock.patch.object(c2_rerun, "RAW", Path(self.tmp.name)):
            got = {ts.date().isoformat(): v for ts, v in c2_rerun.load_basis_series("BTC").items()}
        self.assertEqual(got["2026-11-05"], 3.0)  # 2, 4, 3 from _v; the tenors 1, 2, 3 are not pooled in
        self.assertEqual(got["2026-11-06"], 2.0)

    def test_basis_gap_takes_venue_rows_and_the_v_file_last(self):
        import btc_basis_gap_chg7_bottom as gap
        with mock.patch.object(gap, "RAW", Path(self.tmp.name)):
            got = {ts.date().isoformat(): v for ts, v in gap.venue_basis("btc").items()}
        self.assertEqual(got, {"2026-11-02": 5.0, "2026-11-03": 6.0, "2026-11-04": 7.5,
                               "2026-11-05": 3.0, "2026-11-06": 2.0})


if __name__ == "__main__":
    unittest.main()

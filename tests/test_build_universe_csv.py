"""build_universe_csv refuses a Binance span file so old that it would mark every live name delisted (2026-12-17).

data/binance_span.csv ended about 2026-11-02. Binance rows carry no stopped flag, so a name whose last bar is over 14
days old is called delisted: a re-run on the old file would have emptied the live list and stopped the daily append.
"""

import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import build_universe_csv as build  # noqa: E402


class StaleSpan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = os.path.join(tmp.name, "data")
        os.makedirs(self.data)
        self.out = os.path.join(self.data, "universe.csv")
        for name, value in (("ROOT", tmp.name), ("OUT", self.out)):
            p = mock.patch.object(build, name, value)
            p.start()
            self.addCleanup(p.stop)
        for venue in ("bybit", "okx"):  # these two carry the flag and stay as they were pulled
            self.span(venue, "symbol,first,last,days,stopped\nXRP,2021-05-01,2026-11-02,100,0\n")
        with open(self.out, "w") as fh:
            fh.write("as it was\n")

    def span(self, venue, text):
        with open(os.path.join(self.data, f"{venue}_span.csv"), "w") as fh:
            fh.write(text)

    def build(self, newest_age):
        newest = (datetime.now(timezone.utc).date() - timedelta(days=newest_age)).isoformat()
        self.span("binance", f"symbol,first,last,days\nBTCUSDT,2021-01-01,{newest},9\nLUNAUSDT,2021-01-01,2022-05-13,9\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = build.main()
        return code, out.getvalue()

    def test_an_old_binance_span_file_is_refused_and_nothing_is_written(self):
        code, text = self.build(45)
        self.assertEqual(code, 3)
        self.assertTrue(text.startswith("REFUSED build_universe_csv: data/binance_span.csv ends "), text)
        with open(self.out) as fh:
            self.assertEqual(fh.read(), "as it was\n")

    def test_a_current_one_is_built(self):
        code, _text = self.build(1)
        self.assertEqual(code, 0)
        with open(self.out, newline="") as fh:
            got = {row["symbol"]: row["delisted"] for row in csv.DictReader(fh)}
        self.assertEqual(got, {"BTCUSDT": "0", "LUNAUSDT": "1", "XRP": "0", "XRP-USDT-SWAP": "0"})


if __name__ == "__main__":
    unittest.main()

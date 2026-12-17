"""A name listed twice in data/universe.csv is one name, and the health check says the file has a repeat.

The box's universe.csv carried two binance CAKEUSDT rows in 2026-12. Readers
that go row by row counted the name twice (the N11 live count, the refill's
live list) or queued it twice (the listed-history pull, the funding sums).
"""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import append_panel_xs as ap  # noqa: E402
import data_guard  # noqa: E402
import funding_sum_daemon as fsd  # noqa: E402
import n11_internals  # noqa: E402
import pull_listed_history as lp  # noqa: E402
import scheduler  # noqa: E402

UNIVERSE = ("exchange,symbol,delisted\n"
            "binance,AAAUSDT,0\n"
            "binance,CAKEUSDT,0\n"
            "bybit,CAKEUSDT,0\n"
            "binance,CAKEUSDT,0\n"
            "binance,OLDUSDT,1\n"
            "binance,OLDUSDT,1\n")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class Duplicates(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.universe = os.path.join(self.root, "data", "universe.csv")
        write(self.universe, UNIVERSE)
        self.saved = []
        self.addCleanup(self.restore)

    def set(self, module, name, value):
        self.saved.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def restore(self):
        for module, name, value in reversed(self.saved):
            setattr(module, name, value)

    def test_live_names_and_the_n11_count_take_each_name_once(self):
        self.set(ap, "UNIVERSE", self.universe)
        self.assertEqual(ap.live_names(), ["AAAUSDT", "CAKEUSDT"])
        self.assertEqual(n11_internals.live_binance(self.universe), 2)

    def test_the_listed_pull_and_the_funding_sums_queue_each_name_once(self):
        panel = os.path.join(self.root, "data", "panel_xs")
        os.makedirs(panel)
        self.set(lp, "ROOT", self.root)
        self.set(lp, "PANEL", panel)
        self.set(lp, "PROGRESS", os.path.join(self.root, "ops", "listed_pull.json"))
        self.set(data_guard, "record_write", lambda rel, files, reason, root=None, manifests=None: {})
        fetched = []
        self.set(lp, "binance_klines", lambda symbol: fetched.append(symbol) or [])
        self.set(lp, "bybit_klines", lambda symbol: fetched.append(f"bybit {symbol}") or [])
        for name in ("binance_funding", "bybit_funding", "okx_klines"):  # no network in a test
            self.set(lp, name, lambda symbol: {})
        with contextlib.redirect_stdout(io.StringIO()):
            first = lp.cycle(None, today="2026-12-17")  # one venue per cycle: binance, then bybit
            lp.cycle(None, today="2026-12-17")
        self.assertEqual(fetched, ["AAAUSDT", "CAKEUSDT", "bybit CAKEUSDT"])
        self.assertEqual(first["remaining"], 0)

        self.set(fsd, "ROOT", self.root)
        self.set(fsd, "OUT", os.path.join(self.root, "data", "funding_sum"))
        self.assertEqual(fsd.pending(), [("binance", "AAAUSDT"), ("binance", "CAKEUSDT"), ("bybit", "CAKEUSDT")])

    def test_the_health_check_names_the_repeated_pairs(self):
        self.assertEqual(scheduler.universe_problems(self.universe), [
            "data/universe.csv lists 2 (exchange, symbol) pair(s) more than once: binance CAKEUSDT x2, "
            "binance OLDUSDT x2"])
        write(self.universe, "exchange,symbol,delisted\n" + "".join(f"binance,N{i}USDT,0\n" for i in range(7)) * 2)
        line = scheduler.universe_problems(self.universe)[0]
        self.assertTrue(line.endswith("binance N4USDT x2 and 2 more"), line)
        write(self.universe, "exchange,symbol,delisted\nbinance,AAAUSDT,0\nbybit,AAAUSDT,0\n")
        self.assertEqual(scheduler.universe_problems(self.universe), [])
        self.assertEqual(scheduler.universe_problems(os.path.join(self.root, "missing.csv")), [])
        self.set(scheduler, "UNIVERSE", os.path.join(self.root, "data", "universe.csv"))
        write(self.universe, UNIVERSE)
        self.assertIn(scheduler.universe_problems()[0], scheduler.guard_problems())


if __name__ == "__main__":
    unittest.main()

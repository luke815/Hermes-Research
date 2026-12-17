"""The rules of the long store (regime_tester/panel_long.py): lives, redenominations, contract units, renames."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester import panel_long as pl  # noqa: E402


def bars(first, closes):
    """One bar a day from first; a number is a traded close, a tuple (close,) a flat bar, None a day without one."""
    out = []
    for i, close in enumerate(closes):
        if close is None:
            continue
        flat = isinstance(close, tuple)
        value = close[0] if flat else close
        out.append({"date": pl.shift(first, i), "close": value, "high": value * (1 if flat else 1.05),
                    "low": value * (1 if flat else 0.95), "volume_base": 0.0 if flat else 10.0})
    return out


def spans(rows, **kw):
    return [(life["rows"][0]["date"], life["rows"][-1]["date"], life["starts_by"]) for life in pl.lives(rows, **kw)]


class Lives(unittest.TestCase):
    def test_a_contract_that_kept_trading_is_one_life_through_a_crash(self):
        crash = bars("2022-05-09", [60, 30, 17])
        crash += [{"date": "2022-05-12", "close": 0.01, "high": 17.5, "low": 0.005, "volume_base": 10.0}]
        self.assertEqual(spans(crash), [("2022-05-09", "2022-05-12", "listing")])

    def test_a_new_price_unit_starts_a_life(self):
        self.assertEqual(spans(bars("2023-02-20", [150, 151, 1.5, 1.6])),
                         [("2023-02-20", "2023-02-21", "listing"), ("2023-02-22", "2023-02-23", "price 95.9 times away")])

    def test_a_stop_of_a_week_starts_a_life_and_a_shorter_one_does_not(self):
        six = bars("2023-01-01", [10] + [(10,)] * 6 + [10])
        self.assertEqual(len(spans(six)), 1)
        seven = bars("2023-01-01", [10] + [(10,)] * 4 + [None] * 3 + [10])
        self.assertEqual(spans(seven), [("2023-01-01", "2023-01-01", "listing"),
                                        ("2023-01-09", "2023-01-09", "7 days without a trade, 3 of them without a bar")])

    def test_flat_bars_after_the_end_belong_to_no_life_unless_it_trades_now(self):
        rows = bars("2023-01-01", [(10,), 10, 11, (11,), (11,)])
        self.assertEqual(spans(rows), [("2023-01-02", "2023-01-03", "listing")])
        self.assertEqual(spans(rows, alive=True), [("2023-01-02", "2023-01-05", "listing")])
        self.assertEqual(pl.lives(bars("2023-01-01", [(10,), (10,)])), [])


class Contract(unittest.TestCase):
    def test_the_exchanges_row_describes_the_lives_that_reach_past_its_listing_day(self):
        seen = {"onboard_date": "2021-07-30", "contract_type": "PERPETUAL"}
        of = lambda first, last, row=seen: pl.contract_of(row, first, last)  # noqa: E731
        self.assertEqual(of("2021-05-11", "2021-07-08"), {})  # ended before it: another contract
        self.assertEqual(of("2021-05-11", "2021-07-30"), {})  # ended on the day the new one was listed
        self.assertIs(of("2021-07-30", "2022-06-10"), seen)
        self.assertIs(of("2021-07-30", "2021-07-30"), seen)
        self.assertIs(of("2021-07-28", "2026-12-16"), seen)  # bars a little before the stated listing day
        self.assertIs(of("2022-09-27", "2026-12-16"), seen)  # went on after a stop, no new listing
        self.assertEqual(of("2021-05-11", "2021-07-08", {"status": "not_listed"}), {"status": "not_listed"})

    def test_an_earlier_contract_the_census_saw_keeps_its_own_row(self):
        old, older = {"onboard_date": "2023-06-01"}, {"onboard_date": "2021-01-01"}
        seen = {"onboard_date": "2026-10-21", "earlier": [older, old]}
        self.assertIs(pl.contract_of(seen, "2023-06-01", "2026-09-25"), old)
        self.assertIs(pl.contract_of(seen, "2021-01-01", "2022-09-25"), older)
        self.assertEqual(pl.contract_of(seen, "2020-01-01", "2020-09-25"), {})


class Names(unittest.TestCase):
    def test_contract_units(self):
        self.assertEqual([pl.split_symbol(s) for s in ("1000SHIBUSDT", "1MBABYDOGEUSDT", "1000000MOGUSDT", "1INCHUSDT",
                                                       "1000XUSDT", "BTCUSDT", "42USDT", "0GUSDT")],
                         [("SHIB", 1000), ("BABYDOGE", 1_000_000), ("MOG", 1_000_000), ("1INCH", 1), ("X", 1000),
                          ("BTC", 1), ("42", 1), ("0G", 1)])

    def test_ids(self):
        self.assertEqual([pl.file_name(pl.life_id("BNXUSDT", n)) for n in (1, 2)],
                         ["binance_BNXUSDT.csv", "binance_BNXUSDT__life2.csv"])

    def test_a_rename_is_a_link_only_when_the_prices_say_so(self):
        old = [("2024-09-09", 0.37), ("2024-09-10", 0.38)]
        self.assertEqual(pl.link_of(old, [("2024-09-13", 0.39)], 1.0)[0], True)
        self.assertEqual(pl.link_of(old, [("2024-09-13", 39.0)], 1.0)[0], False)
        self.assertEqual(pl.link_of(old, [("2024-12-13", 0.39)], 1.0), (False, None))
        self.assertEqual(pl.link_of([], [], 1.0), (False, None))


class Days(unittest.TestCase):
    def test_missing_runs(self):
        have = ["2024-02-27", "2024-02-28", "2024-03-02"]
        self.assertEqual(pl.missing_runs(have), [("2024-02-29", "2024-03-01")])
        self.assertEqual(pl.missing_runs(have, "2024-02-26", "2024-03-04"),
                         [("2024-02-26", "2024-02-26"), ("2024-02-29", "2024-03-01"), ("2024-03-03", "2024-03-04")])
        self.assertEqual(pl.missing_runs([]), [])
        self.assertEqual(pl.missing_runs([], "2024-01-01", "2024-01-02"), [("2024-01-01", "2024-01-02")])
        self.assertEqual(pl.missing_runs([], "2024-01-03", "2024-01-02"), [])


if __name__ == "__main__":
    unittest.main()

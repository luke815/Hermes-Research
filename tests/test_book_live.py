"""book_live marks only legs the book still holds.

signals/book.csv keeps closed rows, with a close date in the closed column.
Marking those reports a paper return on a position that no longer exists.
Also the live daemon's other outputs: the cycle's rs_stale record, the board's
stamp, and (2026-12-17) data/intraday/marks.json.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import live_daemon  # noqa: E402


class BookLiveTests(unittest.TestCase):
    def test_closed_legs_are_not_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "signals", "book.csv")
            os.makedirs(os.path.dirname(path))
            open(path, "w").write(
                "date,symbol,side,score,price,closed,close_price\n"
                "2026-11-05,PEPE,long,0.7,1.0,2026-11-12,0.9\n"
                "2026-11-05,OPEN,long,0.6,2.0,,\n")
            live_daemon.ROOT = tmp
            live = live_daemon.book_live({"PEPE": 0.5, "OPEN": 3.0})
        self.assertEqual([leg["symbol"] for leg in live["legs"]], ["OPEN"])
        self.assertEqual(live["paper_return"], 50.0)

    def test_no_open_legs_returns_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "signals", "book.csv")
            os.makedirs(os.path.dirname(path))
            open(path, "w").write(
                "date,symbol,side,score,price,closed,close_price\n"
                "2026-11-05,PEPE,long,0.7,1.0,2026-11-12,0.9\n")
            live_daemon.ROOT = tmp
            self.assertEqual(live_daemon.book_live({"PEPE": 0.5}), {})


class RsStaleRecordTests(unittest.TestCase):
    def test_cycle_records_the_reading_it_would_otherwise_lose(self):
        # The payload is force-pushed, so the previous health.rs_stale is gone
        # after the next cycle. A cycle that does not write the log leaves A5
        # with one reading and a span of zero, forever.
        with tempfile.TemporaryDirectory() as tmp:
            saved = {name: getattr(live_daemon, name)
                     for name in ("LOG", "append", "pull_5m", "board", "push",
                                  "hourly_closes", "TOP", "time")}
            live_daemon.LOG = os.path.join(tmp, "rs_stale_log.jsonl")
            recorded = []
            live_daemon.append = lambda path, ts, stale, age: recorded.append(
                (path, ts, stale, age)) or True
            try:
                live_daemon.pull_5m = lambda names, now: (0, now, {})
                live_daemon.board = lambda names: {"as_of": "2026-11-19T14:00:00Z"}
                live_daemon.push = lambda payload: True
                live_daemon.hourly_closes = lambda: {}
                live_daemon.time = type("T", (), {"time": staticmethod(lambda: 1795096800)})()
                live_daemon.TOP = os.path.join(tmp, "top.json")
                open(live_daemon.TOP, "w").write(json.dumps({"rows": []}))
                live_daemon.cycle({})
                self.assertEqual(len(recorded), 1)
                path, ts, stale, age = recorded[0]
                self.assertEqual(path, live_daemon.LOG)
                self.assertFalse(stale)
                self.assertRegex(ts, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            finally:
                for name, value in saved.items():
                    setattr(live_daemon, name, value)


class BoardStampTests(unittest.TestCase):
    def test_board_stamps_the_last_closed_bar(self):
        # The refill already dropped the bar still forming, so the board reads
        # the last stored bar. Dropping it again reports an hour that is closed.
        with tempfile.TemporaryDirectory() as tmp:
            store = os.path.join(tmp, "intraday")
            os.makedirs(store)
            open(os.path.join(store, "BTCUSDT_PERP.A.csv"), "w").write(
                "t,o,h,l,c,v\n1794970800,1,1,1,1,1\n1794974400,1,1,1,2,1\n")
            daily = os.path.join(tmp, "daily.json")
            open(daily, "w").write(json.dumps([]))
            live_daemon.STORE_1H = store
            live_daemon.DAILY = daily
            board = live_daemon.board(["BTCUSDT_PERP.A"])
        self.assertEqual(board["as_of"], "2026-11-18T04:00:00Z")


class LiveMarks(unittest.TestCase):
    """Since 2026-12-17 each pull writes every USDT perpetual's mark to data/intraday/marks.json, for
    scripts/intraday_alerts.py: most of the long/short book is not in the top 100 the store keeps."""

    def test_the_live_pull_writes_every_usdt_mark_once(self):
        rows = [{"symbol": "BTCUSDT", "markPrice": "90000.5"}, {"symbol": "PIEVERSEUSDT", "markPrice": "2.1"},
                {"symbol": "BTCUSDT_261225", "markPrice": "91000"}, {"symbol": "ETHBTC", "markPrice": "0.03"},
                {"symbol": "BADUSDT", "markPrice": ""}, {"symbol": "USDT", "markPrice": "1"}]
        with tempfile.TemporaryDirectory() as tmp:
            saved = {n: getattr(live_daemon, n) for n in ("MARKS", "STORE_5M", "rate_budget")}
            try:
                live_daemon.MARKS = os.path.join(tmp, "intraday", "marks.json")
                live_daemon.STORE_5M = os.path.join(tmp, "intraday", "5m")
                live_daemon.rate_budget = mock.Mock(get=mock.Mock(return_value=json.dumps(rows)))
                with redirect_stdout(io.StringIO()):
                    calls, newest, by_base = live_daemon.pull_5m(["BTCUSDT_PERP.A"], 1797501900)
                blob = json.loads(Path(live_daemon.MARKS).read_text())
            finally:
                for n, v in saved.items():
                    setattr(live_daemon, n, v)
        self.assertEqual(calls, 1)
        self.assertEqual(by_base, {"BTC": 90000.5})  # the store and the board are unchanged: top 100 only
        self.assertEqual(blob, {"fetched_at": 1797501900, "as_of": "2026-12-17T10:05:00Z",
                                "source": "binance fapi/v1/premiumIndex markPrice",
                                "marks": {"BTC": 90000.5, "PIEVERSE": 2.1}})

    def test_a_marks_file_that_cannot_be_written_does_not_stop_the_pull(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, "file")
            Path(blocker).write_text("")
            out = io.StringIO()
            with redirect_stdout(out):
                n = live_daemon.write_marks([{"symbol": "BTCUSDT", "markPrice": "1"}], 0,
                                            os.path.join(blocker, "m.json"))
        self.assertEqual(n, 1)
        self.assertTrue(out.getvalue().startswith("marks.json not written: "))


if __name__ == "__main__":
    unittest.main()

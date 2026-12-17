"""panel_xs_funding extends funding_rate on the live data/panel_xs rows that have none (2026-12-17 audit).

No committed writer had added funding to an existing panel_xs row since the A1 swap of 2026-11-20. The producer asks
Binance for each name's settlements from OVERLAP days before its last funding day through the day after the window,
checks the vendor's daily sums against the saved ones, and writes the sums of whole days only into rows that have the
date and an empty funding_rate: no row added, no filled cell replaced. A page that disagrees with the saved funding
writes nothing and exits 3, and every later run exits 3 while that refusal stands. No network: the getter is a fake
that answers like the vendor, from the query it is sent, and the scheduler's post is a list.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import data_guard  # noqa: E402
import panel_xs_funding as pf  # noqa: E402
import scheduler  # noqa: E402

TODAY = date(2026, 12, 17)
YESTERDAY = "2026-12-16"
HOUR = 3_600_000
# symbol: (settlement interval in hours, rate per settlement) as the fake vendor serves them
VENDOR = {"AAAUSDT": (8, 0.0001), "DDDUSDT": (8, 0.0002), "FFFUSDT": (1, 0.00001), "GGGUSDT": (8, 0.0001)}


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def days(first, last):
    d, out = date.fromisoformat(first), []
    while d <= date.fromisoformat(last):
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def day_sum(hours, rate):
    """The day's sum as the producer computes it: the settlements added in time order."""
    total = 0.0
    for _ in range(24 // hours):
        total += rate
    return total


def panel_file(path, dates, funded_through, hours, rate, vol, skip=(), funding_col=True):
    rows = []
    for d in dates:
        if d in skip:
            continue
        row = {"date": d, "close": 1.5, "high": 2.0, "low": 1.0, "volume_base": 10.0, "volume_usd": vol}
        if funding_col:
            on = funded_through is not None and d <= funded_through
            row.update({"funding_rate": day_sum(hours, rate) if on else None,
                        "funding_count": 24 // hours if on else None, "funding_interval_hours": hours if on else None})
        rows.append(row)
    pd.DataFrame(rows).to_csv(path, index=False)


class FakeGuard:
    def __init__(self):
        self.calls = []

    def __call__(self, rel, files, reason, root=None, manifests=None):
        self.calls.append((rel, list(files), reason))
        return {"declared": len(files)}

    @property
    def files(self):
        return [name for _rel, files, _reason in self.calls for name in files]


class Producer(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.panel = os.path.join(self.root, "panel_xs")
        os.makedirs(self.panel)
        self.guard = FakeGuard()
        self.state = os.path.join(self.root, "ops", "panel_xs_funding_refused.json")
        for p in (mock.patch.object(ap, "PANEL", self.panel),
                  mock.patch.object(ap, "UNIVERSE", os.path.join(self.root, "universe.csv")),
                  mock.patch.object(ap, "STATE", os.path.join(self.root, "panel_append_state.json")),
                  mock.patch.object(pf, "REFUSED_STATE", self.state),
                  mock.patch.object(pf, "FAILING_STATE", os.path.join(self.root, "ops", "failing.json")),
                  mock.patch.object(pf, "FUND_FILLED", os.path.join(self.root, "ops", "filled.json")),
                  mock.patch.object(data_guard, "record_write", self.guard)):
            p.start()
            self.addCleanup(p.stop)
        with open(ap.UNIVERSE, "w") as fh:
            fh.write("exchange,symbol,delisted\n" + "".join(f"binance,{s},0\n" for s in (
                "AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT", "NEWUSDT")) + "binance,OLDUSDT,1\n")
        self.set_append_state(YESTERDAY, True)
        every = days("2026-06-01", YESTERDAY)
        # AAA: funding stops 11-18 (the audit's picture); no row on 12-10; an empty funding cell on 11-10
        panel_file(self.path("AAAUSDT"), every, "2026-11-18", 8, 0.0001, 9e8, skip={"2026-12-10"})
        frame = pd.read_csv(self.path("AAAUSDT"))
        frame.loc[frame["date"] == "2026-11-10", ["funding_rate", "funding_count", "funding_interval_hours"]] = None
        frame.to_csv(self.path("AAAUSDT"), index=False)
        panel_file(self.path("BBBUSDT"), every, YESTERDAY, 8, 0.0001, 5e8)  # current
        # BBB's 12-05 has no funding (a day the contract did not settle, say): a gap before the last funding day is
        # not asked for on its own, or it would be asked for every hour
        frame = pd.read_csv(self.path("BBBUSDT"))
        frame.loc[frame["date"] == "2026-12-05", ["funding_rate", "funding_count", "funding_interval_hours"]] = None
        frame.to_csv(self.path("BBBUSDT"), index=False)
        panel_file(self.path("CCCUSDT"), every[-10:], every[-9], 8, 0.0001, 4e8)  # two saved days: no base
        panel_file(self.path("DDDUSDT"), every, "2026-11-18", 8, 0.0001, 3e8)  # the vendor says 0.0002 now: refused
        panel_file(self.path("EEEUSDT"), every, None, 8, 0.0001, 2e8, funding_col=False)  # no funding column
        with open(ap.path_for("OLDUSDT"), "w") as fh:
            fh.write("date,close\n2026-11-01,1.0\n")
        self.before = {name: self.read_bytes(name) for name in os.listdir(self.panel)}
        self.urls = []
        self.cap = None  # rows the fake vendor answers at most, whatever limit is asked

    def path(self, symbol):
        return ap.path_for(symbol)

    def read_bytes(self, name):
        with open(os.path.join(self.panel, name), "rb") as fh:
            return fh.read()

    def set_append_state(self, day, done):
        with open(ap.STATE, "w") as fh:
            json.dump({"day": day, "done": done, "tries": {}, "gaps": []}, fh)

    def getter(self, url, timeout=30):
        """Binance's fundingRate: settlements from startTime to endTime, oldest first, at most limit."""
        self.urls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        hours, rate = VENDOR.get(q["symbol"], (8, 0.0001))
        lo, hi, limit = int(q["startTime"]), int(q["endTime"]), min(int(q["limit"]), self.cap or 10 ** 6)
        first = ms("2026-01-01")
        stamp = max(first, lo + (-(lo - first)) % (hours * HOUR))
        out = []
        while stamp <= hi and len(out) < limit and stamp < ms("2026-12-18"):
            out.append({"symbol": q["symbol"], "fundingTime": stamp, "fundingRate": f"{rate:.8f}", "markPrice": "1"})
            stamp += hours * HOUR
        return json.dumps(out)

    def run_main(self, *argv, getter=None, writer=None, reader=None):
        printed = io.StringIO()
        recorded = []

        def capture(name, payload, inputs):
            recorded.append((name, payload, inputs))
            return os.path.join(self.root, "results", f"2026-12-17_{name}.json")

        with contextlib.redirect_stdout(printed):
            code = pf.main(list(argv), getter=getter or self.getter, today=TODAY, writer=writer or capture,
                           reader=reader or (lambda day: None))
        return code, printed.getvalue(), recorded

    def test_funding_is_written_into_empty_cells_only_and_no_row_is_added(self):
        code, printed, recorded = self.run_main()
        self.assertEqual(code, 3)  # DDD's page disagrees with its saved funding
        before = pd.read_csv(io.BytesIO(self.before["binance_AAAUSDT.csv"]), **pf.ROUND_TRIP)
        after = pd.read_csv(self.path("AAAUSDT"), **pf.ROUND_TRIP)
        self.assertEqual(list(after["date"]), list(before["date"]))  # no row added, none dropped
        self.assertNotIn("2026-12-10", set(after["date"]))  # a day with no row is not created for its funding
        self.assertEqual(list(after.columns), list(before.columns))
        kept = before["funding_rate"].notna()
        pd.testing.assert_frame_equal(after[kept], before[kept])  # every saved day exactly as it was
        pd.testing.assert_frame_equal(after.drop(columns=list(pf.COLUMNS)), before.drop(columns=list(pf.COLUMNS)))
        new = after[after["date"] > "2026-11-18"]
        self.assertTrue((abs(new["funding_rate"] - 0.0003) < 1e-12).all())
        self.assertEqual(set(new["funding_count"]), {3})
        self.assertEqual(set(new["funding_interval_hours"]), {8})
        self.assertAlmostEqual(float(after.loc[after["date"] == "2026-11-10", "funding_rate"].iloc[0]), 0.0003)
        # the asks: AAA first (most liquid), 14 days before its last funding day through today's last millisecond:
        # today's 00:00 settlement is what shows yesterday came back whole
        first = parse_qs(urlparse(self.urls[0]).query)
        self.assertEqual(first["symbol"], ["AAAUSDT"])
        self.assertEqual((int(first["startTime"][0]), int(first["endTime"][0])),
                         (ms("2026-11-04"), ms("2026-12-18") - 1))
        asked = [parse_qs(urlparse(u).query)["symbol"][0] for u in self.urls]
        self.assertEqual(asked, ["AAAUSDT", "DDDUSDT"])  # BBB is current, CCC and EEE have no base, NEW no file
        # untouched: current, refused, no base, no funding column, delisted
        for name in ("BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT", "OLDUSDT"):
            self.assertEqual(self.read_bytes(f"binance_{name}.csv"), self.before[f"binance_{name}.csv"], name)
        self.assertEqual(self.guard.files, ["binance_AAAUSDT.csv"])
        self.assertIn("panel_xs_funding", self.guard.calls[0][2])
        lines = printed.strip().splitlines()
        self.assertTrue(lines[0].startswith("REFUSED panel_xs_funding DDDUSDT: 0 of 15 overlap days agree"), lines[0])
        self.assertTrue(lines[0].endswith(", nothing written"))
        self.assertEqual(lines[-1], "SUMMARY panel_xs_funding 2026-12-16: 6 live names, 1 written (28 days, newest "
                                    "2026-12-16), 1 current, 1 refused, 0 failed, 0 no settlement, 2 without saved "
                                    "funding, 0 left for the next run")
        name, payload, inputs = recorded[0]
        self.assertEqual((name, inputs), ("xs_funding", ["data/panel_xs", "data/universe.csv"]))
        self.assertEqual(payload["written"]["AAAUSDT"], {"days": 28, "first": "2026-11-10", "last": "2026-12-16",
                                                         "filled_before_last": 1})
        self.assertIn("DDDUSDT", payload["refused"])
        self.assertEqual(sorted(payload["no_base"]), ["CCCUSDT", "EEEUSDT"])
        self.assertEqual(payload["runs"][0]["exit"], 3)

    def test_a_second_run_is_idle_and_writes_no_record(self):
        self.run_main()
        self.urls.clear()
        os.remove(self.path("DDDUSDT"))  # the refused name aside, everything is current now
        code, printed, recorded = self.run_main()
        self.assertEqual((code, self.urls, recorded), (0, [], []))
        self.assertIn(" 0 written (0 days), 2 current", printed.strip().splitlines()[-1])

    def test_hourly_settlements_page_forward(self):
        panel_file(self.path("FFFUSDT"), days("2026-06-01", YESTERDAY), "2026-11-01", 1, 0.00001, 9.5e8)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("binance,FFFUSDT,0\n")
        os.remove(self.path("DDDUSDT"))
        code, printed, _ = self.run_main()
        self.assertEqual(code, 0, printed)
        fff = [parse_qs(urlparse(u).query) for u in self.urls if "FFFUSDT" in u]
        self.assertEqual(len(fff), 2)  # 2026-10-18..12-17 is 1464 hourly settlements, two pages of 1000
        self.assertEqual(int(fff[1]["startTime"][0]), ms("2026-10-18") + 1000 * HOUR - HOUR + 1)
        after = pd.read_csv(self.path("FFFUSDT"))
        new = after[after["date"] > "2026-11-01"]
        self.assertEqual(len(new), len(days("2026-11-02", YESTERDAY)))
        self.assertEqual(set(new["funding_count"]), {24})
        self.assertEqual(set(new["funding_interval_hours"]), {1})
        self.assertTrue((abs(new["funding_rate"] - 0.00024) < 1e-12).all())

    def hourly_name(self):
        """FFF: hourly settlements, funding saved through 2026-11-18 (the audit's picture), the most liquid name."""
        panel_file(self.path("FFFUSDT"), days("2026-06-01", YESTERDAY), "2026-11-18", 1, 0.00001, 9.5e8)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("binance,FFFUSDT,0\n")
        os.remove(self.path("DDDUSDT"))

    def test_a_vendor_that_answers_500_rows_is_paged_and_every_day_is_whole(self):
        # scripts/funding_sum.py: the endpoint answers 500 rows when 1000 are asked. 2026-11-04..12-17 is 1056 hourly
        # settlements: before, the first page of 500 was taken as the last and 2026-11-24 was saved as 20 of 24
        self.hourly_name()
        self.cap = 500
        code, printed, _ = self.run_main()
        self.assertEqual(code, 0, printed)
        self.assertEqual(len([u for u in self.urls if "FFFUSDT" in u]), 3)  # 500, 500, then 56: a short page ends it
        after = pd.read_csv(self.path("FFFUSDT"))
        new = after[after["date"] > "2026-11-18"]
        self.assertEqual(list(new["date"]), days("2026-11-19", YESTERDAY))
        self.assertEqual(set(new["funding_count"]), {24})
        self.assertTrue((abs(new["funding_rate"] - 0.00024) < 1e-12).all())

    def test_a_run_out_of_pages_writes_whole_days_only_and_the_next_run_goes_on(self):
        self.hourly_name()
        self.cap = 500
        with mock.patch.object(pf, "MAX_PAGES", 1):  # one page of 500 ends at 2026-11-24 19:00, partway through a day
            code, printed, recorded = self.run_main()
            self.assertEqual(code, 0, printed)
            got = pd.read_csv(self.path("FFFUSDT")).set_index("date")
            self.assertEqual(list(got.loc["2026-11-19":"2026-11-23", "funding_count"]), [24] * 5)
            self.assertTrue(pd.isna(got.loc["2026-11-24", "funding_rate"]))  # a part day is left empty, not summed
            self.assertEqual(recorded[0][1]["written"]["FFFUSDT"]["last"], "2026-11-23")
            code, printed, _ = self.run_main()  # starts 14 days before 11-23, so 11-24 is asked for whole
            self.assertEqual(code, 0, printed)
        got = pd.read_csv(self.path("FFFUSDT")).set_index("date")
        self.assertEqual(int(got.loc["2026-11-24", "funding_count"]), 24)
        self.assertAlmostEqual(float(got.loc["2026-11-24", "funding_rate"]), 0.00024, places=12)

    def test_yesterday_waits_until_a_settlement_after_it_is_in(self):
        os.remove(self.path("DDDUSDT"))
        real = self.getter

        def before_midnight(url, timeout=30):  # nothing settled on 2026-12-17 yet
            rows = [r for r in json.loads(real(url, timeout)) if r["fundingTime"] < ms("2026-12-17")]
            return json.dumps(rows)

        code, printed, recorded = self.run_main(getter=before_midnight)
        self.assertEqual(code, 0, printed)
        got = pd.read_csv(self.path("AAAUSDT")).set_index("date")
        self.assertAlmostEqual(float(got.loc["2026-12-15", "funding_rate"]), 0.0003, places=12)
        self.assertTrue(pd.isna(got.loc[YESTERDAY, "funding_rate"]))  # its 16:00 print may not be the last one
        self.assertIn("newest 2026-12-15", printed.strip().splitlines()[-1])

    def test_a_saved_value_that_differs_inside_the_allowed_share_is_kept(self):
        frame = pd.read_csv(self.path("AAAUSDT"), **pf.ROUND_TRIP)
        frame.loc[frame["date"] == "2026-11-15", "funding_rate"] = 0.00031
        frame.to_csv(self.path("AAAUSDT"), index=False)
        os.remove(self.path("DDDUSDT"))
        code, printed, recorded = self.run_main()
        self.assertEqual(code, 0, printed)
        after = pd.read_csv(self.path("AAAUSDT"), **pf.ROUND_TRIP)
        self.assertEqual(float(after.loc[after["date"] == "2026-11-15", "funding_rate"].iloc[0]), 0.00031)
        self.assertEqual(recorded[0][1]["runs"][0]["kept"], {"AAAUSDT": ["2026-11-15"]})

    def test_too_few_overlap_days_is_a_refusal(self):
        # the fake vendor serves settlements from 2026-01-01: GGG's saved 2025-12-20..2026-01-03 overlap on 3 days
        panel_file(self.path("GGGUSDT"), days("2025-12-20", YESTERDAY), "2026-01-03", 8, 0.0001, 9.9e8)
        # HHH's saved funding is all in 2025: the vendor has no settlement in its window at all
        panel_file(self.path("HHHUSDT"), days("2025-08-01", YESTERDAY), "2025-08-05", 8, 0.0001, 9.8e8)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("binance,GGGUSDT,0\nbinance,HHHUSDT,0\n")
        before = {n: self.read_bytes(f"binance_{n}.csv") for n in ("GGGUSDT", "HHHUSDT")}
        code, printed, _ = self.run_main()
        self.assertEqual(code, 3)
        self.assertIn("REFUSED panel_xs_funding GGGUSDT: 3 days overlap the saved funding, 5 needed, nothing written",
                      printed)
        self.assertIn("REFUSED panel_xs_funding HHHUSDT: no settlement in 2025-07-22..2025-11-18, nothing written",
                      printed)
        self.assertEqual({n: self.read_bytes(f"binance_{n}.csv") for n in before}, before)

    def test_waits_for_panel_append_and_asks_nothing(self):
        self.set_append_state("2026-12-15", True)
        code, printed, recorded = self.run_main()
        self.assertEqual((code, self.urls, recorded), (75, [], []))
        self.assertTrue(printed.startswith("WAITING panel_xs_funding: panel_append has not finished 2026-12-16"))
        self.assertEqual({n: self.read_bytes(n) for n in os.listdir(self.panel)}, self.before)

    def test_dry_run_reads_and_writes_nothing(self):
        self.set_append_state("2026-12-15", False)  # a dry run does not wait
        code, printed, recorded = self.run_main("--dry-run")
        self.assertEqual((code, self.urls, recorded), (0, [], []))
        self.assertEqual(printed.strip().splitlines()[-1], "SUMMARY panel_xs_funding dry run 2026-12-16: 2 names to "
                                                           "ask, 1 current, 2 without saved funding, 0 unreadable")
        self.assertEqual({n: self.read_bytes(n) for n in os.listdir(self.panel)}, self.before)

    def test_the_time_budget_stops_between_names(self):
        ticks = iter([0, 0, 500, 500])
        with mock.patch.object(pf.time, "monotonic", lambda: next(ticks)):
            code, printed, recorded = self.run_main("--max-seconds", "60")
        self.assertEqual(code, 75)
        self.assertEqual([parse_qs(urlparse(u).query)["symbol"][0] for u in self.urls], ["AAAUSDT"])
        self.assertIn("1 left for the next run; stopped: time budget 60s reached", printed.strip().splitlines()[-1])
        self.assertEqual(recorded[0][1]["runs"][0]["left"], 1)

    def test_errors_in_a_row_stop_the_run_and_write_nothing(self):
        for i in range(3):
            panel_file(self.path(f"X{i}USDT"), days("2026-06-01", YESTERDAY), "2026-11-18", 8, 0.0001, 1e7)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("".join(f"binance,X{i}USDT,0\n" for i in range(3)))

        def down(url, timeout=30):
            self.urls.append(url)
            raise OSError("HTTP 503")

        code, printed, _ = self.run_main(getter=down)
        self.assertEqual(code, 75)
        self.assertEqual(len(self.urls), 3)  # AAA, DDD, X0: then the run stops instead of asking X1 and X2
        self.assertIn("stopped: 3 fetch errors in a row", printed)
        self.assertEqual(self.read_bytes("binance_AAAUSDT.csv"), self.before["binance_AAAUSDT.csv"])
        self.assertEqual(self.guard.calls, [])

    def test_the_days_record_keeps_earlier_runs(self):
        earlier = {"date": "2026-12-17", "written": {"AAAUSDT": {"days": 2, "first": "2026-11-19", "last": "2026-11-20",
                                                                 "filled_before_last": 0}},
                   "runs": [{"at": "00:35:00Z", "exit": 75}]}
        _code, _printed, recorded = self.run_main(reader=lambda day: earlier)
        payload = recorded[0][1]
        self.assertEqual(len(payload["runs"]), 2)
        self.assertEqual(payload["runs"][0], {"at": "00:35:00Z", "exit": 75})
        self.assertEqual(payload["written"]["AAAUSDT"]["days"], 30)
        self.assertEqual(payload["written"]["AAAUSDT"]["first"], "2026-11-10")

    def test_a_refused_declaration_is_exit_1(self):
        os.remove(self.path("DDDUSDT"))

        def refuse(rel, files, reason, root=None, manifests=None):
            raise SystemExit("data/panel_xs: no manifest; run data_guard.py snapshot data/panel_xs first")

        with mock.patch.object(data_guard, "record_write", refuse):
            code, printed, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("DECLARE-REFUSED data_guard refused the declaration", printed)


    def test_a_refusal_stands_while_waiting_and_when_not_reached_until_a_page_passes(self):
        code, printed, _ = self.run_main()
        self.assertEqual(code, 3)
        with open(self.state) as fh:
            self.assertEqual(list(json.load(fh)), ["DDDUSDT"])
        # 00:35 the next day: panel_append's day is not done, nothing is read or asked, and the refusal still stands
        self.set_append_state("2026-12-15", True)
        self.urls.clear()
        code, printed, recorded = self.run_main()
        self.assertEqual((code, self.urls, recorded), (3, [], []))
        self.assertEqual(printed.strip().splitlines()[-1],
                         "REFUSED panel_xs_funding: 1 name(s) still refused since 2026-12-17, not asked while waiting, "
                         "nothing written: DDDUSDT (ops/panel_xs_funding_refused.json)")
        # a run that stops before reaching DDD does not clear it either
        self.set_append_state(YESTERDAY, True)
        ticks = iter([0, 500, 500])
        with mock.patch.object(pf.time, "monotonic", lambda: next(ticks)):
            code, printed, recorded = self.run_main("--max-seconds", "60")
        self.assertEqual((code, self.urls), (3, []))
        lines = printed.strip().splitlines()
        self.assertTrue(lines[-2].startswith("REFUSED panel_xs_funding: 1 name(s) still refused since 2026-12-17, "
                                             "not passed this run"), lines[-2])
        self.assertIn(" 1 refused, ", lines[-1])
        self.assertEqual(recorded[0][1]["standing_refused"]["DDDUSDT"]["since"], "2026-12-17")
        # the vendor's sums match again: DDD is written, and the refusal is over
        with mock.patch.dict(VENDOR, {"DDDUSDT": (8, 0.0001)}):
            code, printed, _ = self.run_main()
        self.assertEqual(code, 0, printed)
        with open(self.state) as fh:
            self.assertEqual(json.load(fh), {})
        self.assertIn(" 0 refused, ", printed.strip().splitlines()[-1])

    def test_the_health_check_posts_a_standing_refusal_once(self):
        """The scheduler's view: health at :05 reads the previous hour's record. With the 00:35 wait exiting 75 it
        posted 'health cleared' at 01:05 and 'health new' again at 02:05, every day the refusal stood."""
        job = next(j for j in scheduler.JOBS if j["name"] == "panel_xs_funding")
        results = os.path.join(self.root, "results")
        os.makedirs(results)
        posts = []
        for p in (mock.patch.object(scheduler, "ROOT", self.root), mock.patch.object(scheduler, "RESULTS", results),
                  mock.patch.object(scheduler, "UNWRITTEN", {}),
                  mock.patch.object(scheduler, "post", lambda text: posts.append(text) or {"posted": True})):
            p.start()
            self.addCleanup(p.stop)

        def slot(hour, minute, day=17):
            return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)

        def ran(now, waiting):
            self.set_append_state("2026-12-15" if waiting else YESTERDAY, True)
            code, printed, _ = self.run_main()
            scheduler.record(job, now, {"exit": code, "ok": code in job["ok_codes"], "tail": printed[-300:]})

        ran(slot(23, 35, day=16), waiting=False)  # DDD refused
        for hour in range(0, 4):  # health at :05 reads the hour before; 00:35 waits for panel_append's day
            now = slot(hour, 5)
            scheduler.post_on_change(scheduler.failed_jobs(now), now)
            ran(slot(hour, 35), waiting=hour == 0)
        self.assertEqual(len(posts), 1, posts)
        self.assertTrue(posts[0].startswith("health new: panel_xs_funding: DDDUSDT refused since 2026-12-17: 0 of 15 "),
                        posts[0])
        # 04:20: the most liquid name is refused as well, while DDD's refusal stands. One health key for the whole job
        # hid it (the 2026-12-17 review): its name is posted as new, DDD stays standing and is not posted as cleared
        frame = pd.read_csv(self.path("BBBUSDT"), **pf.ROUND_TRIP)
        frame.loc[frame["date"] == YESTERDAY, list(pf.COLUMNS)] = None
        frame.to_csv(self.path("BBBUSDT"), index=False)
        with mock.patch.dict(VENDOR, {"BBBUSDT": (8, 0.0009)}):
            ran(slot(4, 35), waiting=False)
        scheduler.post_on_change(scheduler.failed_jobs(slot(5, 5)), slot(5, 5))
        self.assertEqual(len(posts), 2, posts)
        self.assertTrue(posts[1].startswith("health new: panel_xs_funding: BBBUSDT refused since 2026-12-17: "),
                        posts[1])
        self.assertTrue(posts[1].endswith(" (+1 standing)"), posts[1])
        # an exit 1 while both stand is a problem of its own
        scheduler.record(job, slot(5, 35), {"exit": 1, "ok": False, "tail": "SUMMARY ...; DECLARE-REFUSED no manifest"})
        scheduler.post_on_change(scheduler.failed_jobs(slot(6, 5)), slot(6, 5))
        self.assertEqual(posts[2:], ["health new: panel_xs_funding: exit 1, 1 attempt(s): SUMMARY ...; DECLARE-REFUSED "
                                     "no manifest (+2 standing)"])

    def test_many_refusals_are_ten_lines_and_a_count(self):
        # each name has its own line and health key; a vendor that revised everything must not push the other problems
        # out of the post
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        with open(self.state, "w") as fh:
            json.dump({f"N{i:02d}USDT": {"why": "x" * 200, "since": "2026-12-16"} for i in range(13)}, fh)
        job = next(j for j in scheduler.JOBS if j["name"] == "panel_xs_funding")
        with mock.patch.object(scheduler, "ROOT", self.root):
            lines = scheduler.standing_lines(job)
        self.assertEqual(len(lines), 11)
        self.assertEqual(lines[0], "panel_xs_funding: N00USDT refused since 2026-12-16: " + "x" * 120)
        self.assertEqual(lines[-1], "panel_xs_funding: more names refused: 3, see ops/panel_xs_funding_refused.json")
        self.assertEqual([scheduler.problem_key(line) for line in (lines[0], lines[-1])],
                         ["panel_xs_funding: N00USDT refused", "panel_xs_funding: more names refused"])

    def most_liquid(self, *names):
        """Live names with funding through 2026-11-18, more liquid than AAA."""
        for i, name in enumerate(names):
            panel_file(self.path(name), days("2026-06-01", YESTERDAY), "2026-11-18", 8, 0.0001, 9e9 - i)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("".join(f"binance,{name},0\n" for name in names))

    def asked(self):
        out = [parse_qs(urlparse(u).query)["symbol"][0] for u in self.urls]
        self.urls.clear()
        return out

    def test_names_that_always_fail_are_asked_last_and_then_reported(self):
        # the 2026-12-17 review: in volume order alone, three liquid names the vendor answers with an error ended every
        # run before any other name was asked, with exit 75, which the health check does not report
        bad = ["BAD0USDT", "BAD1USDT", "BAD2USDT"]
        self.most_liquid(*bad)
        os.remove(self.path("DDDUSDT"))

        def vendor(url, timeout=30):
            if parse_qs(urlparse(url).query)["symbol"][0] in bad:
                self.urls.append(url)
                raise OSError("HTTP Error 400: Bad Request")
            return self.getter(url, timeout)

        with mock.patch.object(pf, "STUCK_AFTER", 3):
            code, printed, _ = self.run_main(getter=vendor)
            self.assertEqual((code, self.asked()), (75, bad))
            code, printed, recorded = self.run_main(getter=vendor)
            self.assertEqual((code, self.asked()), (75, ["AAAUSDT"] + bad))
            self.assertEqual(list(recorded[0][1]["written"]), ["AAAUSDT"])
            # the third run in a row: each is named, and the exit is one the health check reports
            code, printed, _ = self.run_main(getter=vendor)
            self.assertEqual((code, self.asked()), (3, bad))
            self.assertEqual(printed.splitlines()[0],
                             "REFUSED panel_xs_funding BAD0USDT: the call failed on 3 runs in a row, last OSError: HTTP "
                             "Error 400: Bad Request, nothing written")
            with open(self.state) as fh:
                self.assertEqual(sorted(json.load(fh)), bad)
            code, printed, _ = self.run_main()  # the vendor answers: written, and over
        self.assertEqual(code, 0, printed)
        for path in (self.state, pf.FAILING_STATE):
            with open(path) as fh:
                self.assertEqual(json.load(fh), {})

    def test_rows_added_behind_the_last_funding_day_are_filled(self):
        # refill_panel_xs added 2026-11-29..12-07 after the job had passed the name: the next ask started 14 days
        # before the last funding day, so the rows older than that stayed empty for good
        late = days("2026-11-25", "2026-11-28")
        panel_file(self.path("GGGUSDT"), days("2026-06-01", YESTERDAY), "2026-12-15", 8, 0.0001, 9e9)
        frame = pd.read_csv(self.path("GGGUSDT"), **pf.ROUND_TRIP)
        frame.loc[frame["date"].isin(late + ["2026-10-01"]), list(pf.COLUMNS)] = None
        frame.to_csv(self.path("GGGUSDT"), index=False)
        with open(ap.UNIVERSE, "a") as fh:
            fh.write("binance,GGGUSDT,0\n")
        self.run_main()
        got = pd.read_csv(self.path("GGGUSDT")).set_index("date")["funding_rate"]
        self.assertTrue((abs(got[late + [YESTERDAY]] - 0.0003) < 1e-12).all(), got[late])
        self.assertTrue(pd.isna(got["2026-10-01"]))  # past HOLE_DAYS: a window that far back could run out of pages

    def test_a_day_with_a_blank_rate_is_not_saved_until_it_is_whole(self):
        os.remove(self.path("DDDUSDT"))
        real, blank = self.getter, ms("2026-12-12") + 16 * HOUR

        def one_blank(url, timeout=30):
            return json.dumps([{**r, "fundingRate": ""} if r["fundingTime"] == blank else r
                               for r in json.loads(real(url, timeout))])

        self.run_main(getter=one_blank)
        got = pd.read_csv(self.path("AAAUSDT")).set_index("date")
        self.assertTrue(pd.isna(got.loc["2026-12-12", "funding_rate"]))  # was the sum of 2 of its 3 settlements
        self.assertEqual(list(got.loc[["2026-12-11", "2026-12-13", YESTERDAY], "funding_count"]), [3, 3, 3])
        got.loc[YESTERDAY, list(pf.COLUMNS)] = None  # the next new day's ask
        got.to_csv(self.path("AAAUSDT"))
        self.run_main()
        got = pd.read_csv(self.path("AAAUSDT")).set_index("date")
        self.assertAlmostEqual(float(got.loc["2026-12-12", "funding_rate"]), 0.0003, places=12)

    def test_each_day_keeps_its_own_settlement_interval(self):
        os.remove(self.path("DDDUSDT"))

        def to_four_hours(url, timeout=30):  # every 8 hours, every 4 from 2026-12-10
            q = {k: int(v[0]) for k, v in parse_qs(urlparse(url).query).items() if k != "symbol"}
            stamps = [s for s in range(ms("2026-01-01"), ms("2026-12-17") + 1, 4 * HOUR)
                      if s >= ms("2026-12-10") or s % (8 * HOUR) == 0]
            return json.dumps([{"fundingTime": s, "fundingRate": "0.0001"} for s in stamps
                               if q["startTime"] <= s <= q["endTime"]][:q["limit"]])

        code, printed, _ = self.run_main(getter=to_four_hours)
        self.assertEqual(code, 0, printed)
        got = pd.read_csv(self.path("AAAUSDT")).set_index("date")
        wanted = ["2026-12-08", "2026-12-09", "2026-12-11", "2026-12-12"]  # no row on 12-10
        self.assertEqual(list(got.loc[wanted, "funding_count"]), [3, 3, 6, 6])
        self.assertEqual(list(got.loc[wanted, "funding_interval_hours"]), [8, 8, 4, 4])

    def test_the_cells_filled_up_to_the_cut_date_are_noted_before_they_are_filled(self):
        # the long/short board hides these cells from its past weeks (tests/test_ls_funding_age.py)
        os.remove(self.path("DDDUSDT"))
        with mock.patch.object(pf, "FUND_CUT_DATE", "2026-11-21"):
            with mock.patch.object(pf, "save_state", side_effect=OSError(28, "No space left on device")):
                code, printed, _ = self.run_main()
            self.assertIn("FAILED panel_xs_funding AAAUSDT: not written: OSError: [Errno 28]", printed)
            self.assertEqual(self.read_bytes("binance_AAAUSDT.csv"), self.before["binance_AAAUSDT.csv"])
            code, printed, _ = self.run_main()
        self.assertEqual(code, 0, printed)
        with open(pf.FUND_FILLED) as fh:
            self.assertEqual(json.load(fh), {"binance_AAAUSDT.csv": ["2026-11-10", "2026-11-19", "2026-11-20",
                                                                     "2026-11-21"]})
        with open(pf.FUND_FILLED, "w") as fh:
            fh.write("{not json")
        self.urls.clear()
        with self.assertRaisesRegex(SystemExit, "panel_xs_funding_filled.json unreadable"):
            self.run_main()
        self.assertEqual(self.urls, [])
        # lost after a fill: started again from empty, the next note would hide it from the board
        os.remove(pf.FUND_FILLED)
        os.makedirs(os.path.join(self.root, "results"))
        with open(os.path.join(self.root, "results", "2026-12-17_xs_funding.json"), "w") as fh:
            json.dump({"written": {"AAAUSDT": {"days": 4, "first": "2026-11-10", "last": "2026-12-16"}}}, fh)
        with self.assertRaisesRegex(SystemExit, "panel_xs_funding_filled.json is missing, but results/2026-12-17_xs_fund"):
            self.run_main()
        self.assertEqual((self.urls, os.path.exists(pf.FUND_FILLED)), ([], False))


class Scheduled(unittest.TestCase):
    def test_the_scheduler_runs_it_hourly_with_a_time_budget(self):
        job = next(j for j in scheduler.JOBS if j["name"] == "panel_xs_funding")
        self.assertEqual((job["at"], job["script"], job["args"]), (":35", "scripts/panel_xs_funding.py",
                                                                  ["--max-seconds", "420"]))
        self.assertEqual((job["ok_codes"], job["done_codes"]), ([0, 75], [3]))
        self.assertGreater(job["timeout"], 420)


if __name__ == "__main__":
    unittest.main()

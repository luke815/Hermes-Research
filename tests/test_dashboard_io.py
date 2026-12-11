"""dashboard_io: merge keeps other writers' keys, writes are atomic, NaN becomes null."""

import json
import math
import multiprocessing
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from dashboard_io import update_keys  # noqa: E402


def test_merge_keeps_other_keys(tmp_path):
    path = str(tmp_path / "data.json")
    update_keys(path, {"internals": {"a": 1}})
    update_keys(path, {"cycle": {"b": 2}})
    update_keys(path, {"series": {"date": ["2026-11-16"]}, "regime": {"score": 0.1}})
    data = json.load(open(path))
    assert data["internals"] == {"a": 1}
    assert data["cycle"] == {"b": 2}
    assert data["regime"] == {"score": 0.1}
    assert set(data["meta"]["as_of"]) == {"internals", "cycle", "series", "regime"}


def test_nan_written_as_null(tmp_path):
    path = str(tmp_path / "data.json")
    update_keys(path, {"x": [1.0, math.nan, math.inf], "y": {"z": math.nan}})
    text = open(path).read()
    assert "NaN" not in text and "Infinity" not in text
    data = json.loads(text)
    assert data["x"] == [1.0, None, None] and data["y"]["z"] is None


def test_no_temp_files_left(tmp_path):
    path = str(tmp_path / "data.json")
    update_keys(path, {"a": 1})
    left = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert left == []


def _writer(path, key):
    for i in range(25):
        update_keys(path, {key: i})


def test_concurrent_writers_do_not_lose_keys(tmp_path):
    path = str(tmp_path / "data.json")
    keys = [f"k{i}" for i in range(6)]
    procs = [multiprocessing.Process(target=_writer, args=(path, k)) for k in keys]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    data = json.load(open(path))
    assert all(data[k] == 24 for k in keys)


def test_write_key_creates_folder_and_nulls_nan(tmp_path):
    from dashboard_io import write_key
    path = tmp_path / "keys" / "internals.json"
    write_key(str(path), {"a": math.nan, "b": [1.0]})
    assert json.load(open(path)) == {"a": None, "b": [1.0]}


class KeepSeriesPrefix(unittest.TestCase):
    """Dashboard audit 2026-12-11 item 21: build_data_json replaces series whole, which dropped macro_pull's macro_*.

    The carry happens inside update_keys, under the lock, from the file as it is then; a date the old series did
    not have is null, never a copy of the day before.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "data.json")
        update_keys(self.path, {"series": {"date": ["2026-12-07", "2026-12-08", "2026-12-09"], "btc": [1.0, 2.0, 3.0],
                                           "macro_spx": [10.0, None, 12.0], "macro_vix": [20.0, 21.0, 22.0],
                                           "macro_bad": [1.0], "funding_X": [0.1, 0.2, 0.3]},
                                "macro_units": {"macro_spx": "FRED SP500 close"}})

    def tearDown(self):
        self.tmp.cleanup()

    def rebuild(self, **kw):
        new = {"date": ["2026-12-08", "2026-12-09", "2026-12-10"], "btc": [2.0, 3.0, 4.0], "macro_vix": [None, 30.0, 31.0]}
        update_keys(self.path, {"series": new, "panel_end": "2026-12-10"}, **kw)
        with open(self.path) as fh:
            return json.load(fh)

    def test_macro_series_are_carried_and_realigned_by_date(self):
        data = self.rebuild(keep_series_prefix="macro_")
        series = data["series"]
        self.assertEqual(series["date"], ["2026-12-08", "2026-12-09", "2026-12-10"])
        self.assertEqual(series["macro_spx"], [None, 12.0, None])  # the new day is null until macro_pull writes it
        self.assertEqual(series["macro_vix"], [None, 30.0, 31.0])  # a key the new series has is never overwritten
        self.assertNotIn("macro_bad", series)  # its length does not match its dates: no guessed alignment
        self.assertNotIn("funding_X", series)  # only the prefix is carried
        self.assertEqual(data["macro_units"], {"macro_spx": "FRED SP500 close"})
        self.assertEqual(data["panel_end"], "2026-12-10")

    def test_without_the_argument_series_is_replaced_whole(self):
        series = self.rebuild()["series"]
        self.assertEqual(sorted(series), ["btc", "date", "macro_vix"])

    def test_no_file_or_no_dates_carries_nothing(self):
        os.remove(self.path)
        self.assertEqual(sorted(self.rebuild(keep_series_prefix="macro_")["series"]), ["btc", "date", "macro_vix"])
        update_keys(self.path, {"series": {"macro_spx": [1.0]}})
        self.assertNotIn("macro_spx", self.rebuild(keep_series_prefix="macro_")["series"])

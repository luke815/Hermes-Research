"""append_ledger writes research/ledger.csv through a synced temp file (dashboard audit 2026-12-11, item 18).

The ledger is box-only and gitignored, with no copy on GitHub. It was rewritten with a plain write_text, so a full
disk inside recover (as on 2026-11-29) could truncate the whole record. Importing the script used to read the box
path at once; now it is a function, and recover runs it between the heat step and data_json.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import append_ledger as al  # noqa: E402


def heat(days, predicted=None):
    dates = [f"2026-12-{d:02d}" for d in days]
    return {"dates": dates, "price": [90000.0 + d for d in days], "heat": [0.1 * d for d in days],
            "predicted": predicted or [0.001 * d for d in days]}


class AppendLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.heat = self.root / "reports" / "heat_data.json"
        self.heat.parent.mkdir()
        self.ledger = self.root / "research" / "ledger.csv"

    def tearDown(self):
        self.tmp.cleanup()

    def append(self, payload):
        self.heat.write_text(json.dumps(payload))
        return al.append(self.heat, self.ledger)

    def test_a_new_day_is_appended_and_the_same_day_replaced(self):
        row, rows = self.append(heat(range(1, 12)))
        self.assertEqual(rows, 1)
        self.assertEqual(row, "2026-12-11,1.1000,0.01100,90011.0,2026-12-01,0.00100,,")
        self.assertEqual(self.ledger.read_text().splitlines()[0], al.HEADER)
        self.append(heat(range(1, 13)))
        _, rows = self.append(heat(range(1, 13), predicted=[None] * 12))  # the same day again: replaced, not added
        lines = self.ledger.read_text().splitlines()
        self.assertEqual(rows, 2)
        self.assertEqual([line.split(",")[0] for line in lines[1:]], ["2026-12-11", "2026-12-12"])
        self.assertEqual(lines[-1].split(",")[2], "")  # no forecast: empty, not invented

    def test_a_write_cut_short_leaves_the_old_ledger_whole(self):
        self.append(heat(range(1, 12)))
        before = self.ledger.read_text()
        self.heat.write_text(json.dumps(heat(range(1, 13))))
        with mock.patch.object(al.os, "fsync", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                al.append(self.heat, self.ledger)
        self.assertEqual(self.ledger.read_text(), before)
        self.assertEqual(os.listdir(self.ledger.parent), ["ledger.csv"])  # no temp file left behind

    def test_a_temp_file_a_killed_step_leaves_is_gitignored(self):
        seen = []
        real_replace = os.replace

        def spy(src, dst):
            seen.append(Path(src))
            return real_replace(src, dst)

        with mock.patch.object(al.os, "replace", side_effect=spy):
            self.append(heat(range(1, 12)))
        tmp = seen[0]
        self.assertEqual(tmp.parent, self.ledger.parent)
        self.assertTrue(tmp.name.startswith(".ledger.") and tmp.name.endswith(".csv"), tmp.name)  # *.csv is ignored
        ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text().splitlines()
        self.assertIn("*.csv", ignore)

    def test_an_emptied_ledger_is_refused_not_started_again(self):
        self.ledger.parent.mkdir()
        self.ledger.write_text("")
        with self.assertRaises(SystemExit):
            self.append(heat(range(1, 12)))
        self.assertEqual(self.ledger.read_text(), "")

    def test_importing_reads_nothing(self):
        self.assertTrue(callable(al.main))
        self.assertEqual(al.LEDGER, al.ROOT / "research" / "ledger.csv")


if __name__ == "__main__":
    unittest.main()

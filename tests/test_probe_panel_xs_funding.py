"""probe_panel_xs_funding says how far funding_rate and oi_usd reach per live name, and changes nothing.

It is the read-only check Hermes runs on the box (2026-12-17) to see where panel_xs funding and oi_usd stop: the code
says funding about 2026-11-18 and no daily oi_usd writer for a live name, and the probe says what the files hold. Here
it reads a fake repository folder; every file's bytes are compared before and after.
"""

import contextlib
import hashlib
import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import probe_panel_xs_funding as probe  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def rows(first_day, n, funded=0, oi=0, vol=1e7):
    """n daily rows from 2026-11-01 + first_day; funding on the first `funded`, oi_usd on the first `oi`."""
    out = []
    for i in range(n):
        day = f"2026-11-{first_day + i:02d}" if first_day + i <= 30 else f"2026-12-{first_day + i - 30:02d}"
        out.append(f"{day},1.0,{vol},{'0.0003' if i < funded else ''},{'5e7' if i < oi else ''}\n")
    return "".join(out)


def snapshot(root):
    seen = {}
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(folder, name)
            with open(path, "rb") as fh:
                seen[os.path.relpath(path, root)] = hashlib.sha256(fh.read()).hexdigest()
    return seen


class Probe(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        head = "date,close,volume_usd,funding_rate,oi_usd\n"
        write(os.path.join(self.root, "data", "universe.csv"),
              "exchange,symbol,delisted\nbinance,AAAUSDT,0\nbinance,BBBUSDT,0\nbinance,CCCUSDT,0\n"
              "binance,NEWUSDT,0\nbinance,AAAUSDT,0\nbinance,OLDUSDT,1\nbybit,ZZZUSDT,0\n")
        panel = os.path.join(self.root, "data", "panel_xs")
        # AAA and BBB: closes 11-01..12-16 (46 days), funding on the first 18 (to 11-18), no oi values
        write(os.path.join(panel, "binance_AAAUSDT.csv"), head + rows(1, 46, funded=18, vol=9e8))
        write(os.path.join(panel, "binance_BBBUSDT.csv"), head + rows(1, 46, funded=18, vol=5e8))
        # CCC: no funding_rate or oi_usd column at all
        write(os.path.join(panel, "binance_CCCUSDT.csv"), "date,close,volume_usd\n2026-12-15,1.0,1e7\n")
        write(os.path.join(panel, "binance_OLDUSDT.csv"), head + rows(1, 3, funded=3, oi=3))
        write(os.path.join(self.root, "data", "funding_sum", "binance_AAAUSDT.csv"),
              "date,funding_rate,funding_count,funding_interval_hours\n2026-11-17,0.0003,3,8\n2026-11-18,0.0003,3,8\n")
        self.before = snapshot(self.root)

    def run_probe(self, *argv):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = probe.main(["--root", self.root, *argv])
        return code, printed.getvalue().strip().splitlines()

    def test_the_summary_says_where_funding_and_oi_end_and_nothing_is_written(self):
        code, lines = self.run_probe()
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1], "SUMMARY probe panel_xs funding: 4 live names, 3 files, close to 2026-12-16; "
                                    "funding_rate mostly to 2026-11-18 (2 names), newest 2026-11-18, none on 1; "
                                    "closes after the last funding day median 28; oi_usd column on 2 files, values "
                                    "on 0 names, newest none; funding_sum newest 2026-11-18 (1 names)")
        self.assertEqual(lines[0], "live binance names 4, files 3, funding_rate column on 2, oi_usd column on 2")
        self.assertEqual(lines[2], "newest funding_rate: 2026-11-18 x2, none x1")
        self.assertEqual(lines[3], "newest oi_usd: none x3")
        self.assertEqual(lines[4], "newest data/funding_sum: none x3, 2026-11-18 x1")
        table = lines[5:-1]
        self.assertTrue(table[0].startswith("name"))
        self.assertTrue(table[1].startswith("AAAUSDT         2026-12-16  2026-11-18       18    28  -"), table[1])
        self.assertEqual(snapshot(self.root), self.before)

    def test_names_are_added_to_the_table_and_a_missing_file_is_named(self):
        code, lines = self.run_probe("--top", "0", "--names", "new,CCC")
        self.assertEqual(code, 0)
        table = lines[5:-1]
        self.assertEqual([t.split()[0] for t in table[1:]], ["CCCUSDT", "NEWUSDT"])
        self.assertEqual(table[2], "NEWUSDT         no file")

    def test_a_root_without_the_panel_is_refused(self):
        shutil.rmtree(os.path.join(self.root, "data", "panel_xs"))
        code, lines = self.run_probe()
        self.assertEqual(code, 2)
        self.assertTrue(lines[-1].startswith("PROBE-REFUSED panel_xs funding: no data/panel_xs under"))


if __name__ == "__main__":
    unittest.main()

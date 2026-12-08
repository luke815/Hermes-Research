"""The 2026-12-08 recovery fixes.

1. procmgr: a failed registry write leaves the old file; an empty or unreadable registry falls back to the default
   copy (on 2026-11-29 a full disk left ops/daemons.json at zero bytes and the supervisor restarted nothing).
2. recover.py: keys are reported as present / empty / missing, never by value, and output tails are redacted; a
   step is retried while its output says the vendor stopped it.
3. hourly_health: a stall is posted at the sixth run and then once a day, not every hour; the hourly job posts only
   when the status or panel end changed.
4. alt_ls_board: the universe is liquid at each date (no survivorship in the history) and funding is one unit; an
   outage day is not scored as a week; carry counts the settlements inside the hold.
5. A second background recover is not started while one runs; the GitHub token never appears in a git command line.
"""

import importlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))


class RegistrySurvivesAFailedWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        import procmgr
        self.pm = procmgr
        ops = self.tmp.name
        self.patches = [mock.patch.object(procmgr, "OPS", ops),
                        mock.patch.object(procmgr, "REG", os.path.join(ops, "daemons.json")),
                        mock.patch.object(procmgr, "DEFAULT_REG", os.path.join(ops, "daemons.default.json")),
                        mock.patch.object(procmgr, "DLOG", os.path.join(ops, "daemons.log"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_save_writes_registry_and_default(self):
        self.pm._save_reg({"live": {"cmd": ["python", "live.py"]}})
        self.assertEqual(self.pm._read_reg(self.pm.REG), {"live": {"cmd": ["python", "live.py"]}})
        self.assertEqual(self.pm._read_reg(self.pm.DEFAULT_REG), {"live": {"cmd": ["python", "live.py"]}})

    def test_empty_registry_is_restored_from_default(self):
        self.pm._save_reg({"live": {"cmd": ["x"]}, "scheduler": {"cmd": ["y"]}})
        open(self.pm.REG, "w").close()  # what the full disk did
        self.assertEqual(set(self.pm._reg()), {"live", "scheduler"})
        self.assertEqual(set(self.pm._read_reg(self.pm.REG)), {"live", "scheduler"})

    def test_garbage_registry_is_restored_from_default(self):
        self.pm._save_reg({"live": {"cmd": ["x"]}})
        with open(self.pm.REG, "w") as f:
            f.write('{"live": {"cmd": [')
        self.assertEqual(set(self.pm._reg()), {"live"})

    def test_no_registry_and_no_default_is_empty(self):
        self.assertEqual(self.pm._reg(), {})

    def test_a_failed_write_keeps_the_old_registry(self):
        self.pm._save_reg({"live": {"cmd": ["x"]}})
        with mock.patch.object(self.pm.json, "dump", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.pm._save_reg({"live": {"cmd": ["x"]}, "new": {"cmd": ["y"]}})
        self.assertEqual(self.pm._read_reg(self.pm.REG), {"live": {"cmd": ["x"]}})


class RecoverNeverPrintsAKey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = os.path.join(self.tmp.name, ".env")
        with open(self.env, "w") as f:
            f.write("GITHUB_TOKEN=ghp_secretvalue123\nLAEVITAS_API_KEY=\n")
        import recover
        self.r = recover
        self.p = [mock.patch.object(recover, "ENV", __import__("pathlib").Path(self.env)),
                  mock.patch.dict(os.environ, {}, clear=False)]
        for p in self.p:
            p.start()
        for k in ("GITHUB_TOKEN", "COINALYZE_API_KEY", "LAEVITAS_API_KEY"):
            os.environ.pop(k, None)

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def test_presence_not_values(self):
        pres = self.r.env_presence()
        self.assertEqual(pres, {"GITHUB_TOKEN": "present", "COINALYZE_API_KEY": "missing", "LAEVITAS_API_KEY": "empty"})
        self.assertNotIn("ghp_secretvalue123", json.dumps(pres))

    def test_output_tails_are_redacted(self):
        self.assertNotIn("ghp_secretvalue123", self.r.redact("fatal: https://x-access-token:ghp_secretvalue123@github.com"))

    def test_a_step_is_retried_while_the_vendor_stops_it(self):
        self.r.STEPS.clear()
        with mock.patch.object(self.r, "ROOT", __import__("pathlib").Path(self.tmp.name)):
            row = self.r.run("probe", [sys.executable, "-c", "print('stopped: 429')"], retries=2, wait=0,
                             retry_if=lambda out, code: "stopped" in out)
        self.assertEqual(row["attempts"], 3)
        self.assertTrue(row["ok"])


class StallPostedDailyNotHourly(unittest.TestCase):
    def test_cadence(self):
        try:
            hh = importlib.import_module("hourly_health")
        except Exception as exc:  # noqa: BLE001 - needs pandas and regime_tester; run on the box
            self.skipTest(f"hourly_health not importable here: {exc}")
        due = [n for n in range(1, 80) if hh.stall_due(n)]
        self.assertEqual(due, [6, 30, 54, 78])


class HourlyPostsOnlyOnChange(unittest.TestCase):
    def test_post_then_quiet_then_post(self):
        try:
            hh = importlib.import_module("hourly_health")
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"hourly_health not importable here: {exc}")
        import contextlib
        import io
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "ops"))
            def line(check, sup="started []", caught=None):
                out = io.StringIO()
                with mock.patch.object(hh, "ROOT", pathlib.Path(tmp)), contextlib.redirect_stdout(out):
                    hh.post_line(check, sup, caught)
                return out.getvalue().strip()
            ok = {"status": "PASS", "panel_end": "2026-12-07", "age": 1}
            self.assertTrue(line(ok).startswith("POST STATUS OK panel_end=2026-12-07"))
            self.assertTrue(line(ok).startswith("QUIET "))
            self.assertTrue(line(ok, sup="started ['live']").startswith("POST "))  # a daemon was restarted
            self.assertTrue(line(dict(ok, panel_end="2026-12-08")).startswith("POST "))
            stale = {"status": "FAIL", "panel_end": "2026-12-08", "age": 3}
            self.assertTrue(line(stale, caught="started recover --refresh in the background").startswith("POST STATUS FAIL"))


class OneBackgroundRecoverAtATime(unittest.TestCase):
    def test_not_started_while_the_lock_is_held(self):
        import pathlib
        import recover
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            with mock.patch.object(recover, "ROOT", root), \
                    mock.patch.object(recover, "LOG", root / "ops" / "logs" / "recover.log"), \
                    mock.patch.object(recover.subprocess, "Popen") as popen:
                held = recover.take_lock()
                self.assertIsNotNone(held)
                self.assertTrue(recover.spawn_background("test").startswith("not started"))
                popen.assert_not_called()
                held.close()
                self.assertTrue(recover.spawn_background("test").startswith("started"))
                popen.assert_called_once()


class TokenNeverOnTheCommandLine(unittest.TestCase):
    def test_push_passes_the_token_in_the_environment(self):
        import push
        calls = []
        def fake_run(cmd, **kw):
            calls.append((cmd, kw.get("env") or {}))
            return mock.Mock(returncode=0, stderr="", stdout="")
        with mock.patch.object(push, "token", return_value="ghp_secretvalue123"), \
                mock.patch.object(push.subprocess, "run", side_effect=fake_run):
            push.push("research")
        for cmd, _ in calls:
            self.assertNotIn("ghp_secretvalue123", " ".join(cmd))
        env = calls[0][1]
        self.assertEqual(env.get("GIT_CONFIG_KEY_0"), "http.https://github.com/.extraheader")
        import base64
        self.assertIn(base64.b64encode(b"x-access-token:ghp_secretvalue123").decode(), env.get("GIT_CONFIG_VALUE_0", ""))


class BoardUniverseIsPointInTime(unittest.TestCase):
    def test_a_name_illiquid_early_is_excluded_early_and_included_later(self):
        try:
            import numpy as np
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        import alt_ls_board as b
        with tempfile.TemporaryDirectory() as tmp:
            idx = pd.date_range("2024-01-01", periods=420, freq="D")
            def write(sym, vol):
                pd.DataFrame({"date": idx.strftime("%Y-%m-%d"), "close": np.linspace(1, 2, len(idx)),
                              "volume_usd": vol, "funding_rate": 0.0003, "oi_usd": 5e7}).to_csv(
                    os.path.join(tmp, f"binance_{sym}USDT.csv"), index=False)
            write("BTC", 1e9)
            write("AAA", 3e7)
            write("BBB", np.where(np.arange(len(idx)) < 200, 1e6, 3e7))  # illiquid for 200 days, then liquid
            with mock.patch.object(b, "PANEL", tmp):
                btc, closes, fund, oi, liquid, files = b.load_xs()
            self.assertFalse(bool(liquid.loc[idx[100], "BBB"]))
            self.assertTrue(bool(liquid.loc[idx[300], "BBB"]))
            self.assertTrue(bool(liquid.loc[idx[100], "AAA"]))
            per_day, units = b.funding_per_day(fund, "xs")
            self.assertAlmostEqual(float(per_day["AAA"].iloc[-1]), 0.0003)
            self.assertIn("fraction", units)
            dash, _ = b.funding_per_day(pd.DataFrame({"X": [0.01]}), "dashboard")
            self.assertAlmostEqual(float(dash["X"].iloc[0]), 0.0003)

    def test_outage_and_carry_window(self):
        try:
            import numpy as np
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        import alt_ls_board as b
        idx = pd.date_range("2025-01-01", periods=20, freq="D")
        closes = pd.DataFrame({"A": np.arange(1.0, 21.0), "B": np.arange(2.0, 22.0)}, index=idx)
        btc = pd.Series(100.0, index=idx)
        self.assertIsNotNone(b.forward_rel(closes, btc, idx[0], h=7))
        gap = closes.copy()
        gap.iloc[8] = np.nan  # the exit day of a week entered on idx[0] (entry idx[1], exit idx[8])
        self.assertIsNone(b.forward_rel(gap, btc, idx[0], h=7))
        fund = pd.DataFrame({"A": np.where(np.arange(20) >= 2, 0.001, 0.5)}, index=idx)
        self.assertAlmostEqual(float(b.carry(fund, idx[0], ["A"], h=7)["A"]), 0.007)  # idx[2]..idx[8], not idx[1]


if __name__ == "__main__":
    unittest.main()

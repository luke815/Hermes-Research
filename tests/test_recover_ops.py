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

The 2026-12-10 fixes:
6. recover.py: a step still stopped after its last attempt is a FAIL, and a script's SUMMARY leads its detail; the
   interpreter saved to ops/python_path is one a fresh process verified, a fresh-shell (tier 1) pass before a
   scripts/py (tier 2) pass, also when the search itself runs under scripts/py or a tier-2 re-launch; --find-python
   writes it; ops/python_path is untracked without sweeping anything else into the commit; refresh() runs contract
   C8 and does not retry a Laevitas shape-guard exit 3.
7. hourly_health: imports without pandas, and without pandas rewrites ops/python_path; only REQUIRED columns can be
   trailing blanks, others are a source lag (WARN, not FAIL); a Coinalyze 'behind' status starts a catch-up; the
   throttle marker needs a 'started' line.
8. scripts/py finds a working interpreter when ops/python_path names one without pandas, and runs the job in tier 2
   from the repo root, naming the PYTHONUSERBASE it added.
"""

import importlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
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

    def test_a_step_still_stopped_after_its_last_retry_is_a_fail(self):
        # 2026-12-09/10: five attempts all ended 'stopped: 429' and the step said OK, hiding four stale columns
        self.r.STEPS.clear()
        with mock.patch.object(self.r, "ROOT", __import__("pathlib").Path(self.tmp.name)):
            row = self.r.run("probe", [sys.executable, "-c", "print('stopped: 429')"], retries=2, wait=0,
                             retry_if=lambda out, code: "stopped" in out)
        self.assertEqual(row["attempts"], 3)
        self.assertEqual(row["exit"], 0)
        self.assertFalse(row["ok"])
        self.assertTrue(row["gave_up"])
        self.assertIn("still stopped after the last attempt", row["detail"])

    def test_a_step_that_succeeds_on_its_last_attempt_is_ok(self):
        self.r.STEPS.clear()
        count = os.path.join(self.tmp.name, "count")
        code = ("import os, sys; p = sys.argv[1]; n = int(open(p).read()) + 1 if os.path.exists(p) else 1; "
                "open(p, 'w').write(str(n)); print('saved' if n == 3 else 'stopped: 429')")
        with mock.patch.object(self.r, "ROOT", __import__("pathlib").Path(self.tmp.name)):
            row = self.r.run("probe", [sys.executable, "-c", code, count], retries=2, wait=0,
                             retry_if=lambda out, code: "stopped" in out)
        self.assertEqual(row["attempts"], 3)
        self.assertTrue(row["ok"])
        self.assertFalse(row["gave_up"])

    def test_the_summary_line_survives_a_noisy_stderr(self):
        self.r.STEPS.clear()
        code = ("import sys; print('SUMMARY coinalyze status=behind behind={} requests=1 symbol_calls=1'); "
                "sys.stderr.write('w1\\nw2\\nw3\\n'); sys.exit(75)")
        with mock.patch.object(self.r, "ROOT", __import__("pathlib").Path(self.tmp.name)):
            row = self.r.run("coinalyze", [sys.executable, "-c", code])
        self.assertFalse(row["ok"])
        self.assertIn("SUMMARY coinalyze status=behind", row["detail"])

    def test_the_summary_survives_the_400_character_cut(self):
        # refresh_coinalyze prints a request line per 10 symbols and then 'stopped: ...' before its SUMMARY; two such
        # lines filled the 400-character detail and cut the SUMMARY to 'SUMMARY coinaly'
        self.r.STEPS.clear()
        syms = ",".join(f"SYM{i}USDT_PERP.A" for i in range(10))
        summary = ('SUMMARY coinalyze status=behind behind={"funding-rate-history":"2026-12-07",'
                   '"open-interest-history":"2026-12-07"} requests=3 symbol_calls=30')
        code = (f"print('funding-rate-history: 1765065600 -> 1765238400 (10 symbols) 2026-12-07..2026-12-09, "
                f"3 days, not saved, 429 past the deadline: {syms}'); "
                "print('stopped: 429 past the deadline; 14 of 16 requests left for the next run'); "
                f"print({summary!r}); import sys; sys.exit(75)")
        with mock.patch.object(self.r, "ROOT", __import__("pathlib").Path(self.tmp.name)):
            row = self.r.run("coinalyze", [sys.executable, "-c", code])
        self.assertFalse(row["ok"])
        self.assertTrue(row["detail"].startswith(f"exit 75, 1 attempt(s): {summary} | funding-rate-history: "),
                        row["detail"])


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

    def test_the_dead_list_and_a_box_restart_are_posted(self):
        """Since 2026-12-17 procmgr's line names the dead before what this pass started: at 2026-12-16 19:40 all 13
        were dead and 'started' named 7, the supervisor daemon having started the rest at the same time."""
        try:
            hh = importlib.import_module("hourly_health")
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"hourly_health not importable here: {exc}")
        import contextlib
        import io
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "ops"))
            ok = {"status": "PASS", "panel_end": "2026-12-07", "age": 1}

            def line(sup):
                out = io.StringIO()
                with mock.patch.object(hh, "ROOT", pathlib.Path(tmp)), contextlib.redirect_stdout(out):
                    hh.post_line(ok, sup, None)
                return out.getvalue().strip()
            routine = "supervise: checked 14, dead [], started [], skipped disabled ['sweep_xs']"
            line(routine)
            self.assertTrue(line(routine).startswith("QUIET "))
            dead = ("supervise: checked 14, dead ['live', 'scheduler'], started ['live'], skipped disabled "
                    "['sweep_xs'], started by another process ['scheduler']")
            posted = line(dead)
            self.assertTrue(posted.startswith("POST "), posted)
            self.assertIn("dead ['live', 'scheduler']", posted)
            self.assertTrue(line(dead.replace("started ['live']", "started []")).startswith("POST "))
            boot = routine + ("; box restarted at 2026-12-17T07:52:10Z (previous boot last seen 2026-12-17T07:45:01Z; "
                              "image 1.0.5 -> 1.0.6)")
            posted = line(boot)
            self.assertTrue(posted.startswith("POST "), posted)
            self.assertIn("box restarted at 2026-12-17T07:52:10Z (previous boot last seen 2026-12-17T07:45:01Z; "
                          "image 1.0.5 -> 1.0.6)", posted)
            self.assertNotIn("blocked=", posted)
            self.assertTrue(line(routine).startswith("QUIET "))

    def test_ensure_supervisor_names_itself_to_procmgr(self):
        try:
            hh = importlib.import_module("hourly_health")
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"hourly_health not importable here: {exc}")
        import contextlib
        import io
        import pathlib
        done = mock.Mock(stdout="supervise: checked 1, dead [], started [], skipped disabled []\n", stderr="",
                         returncode=0)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hh, "ROOT", pathlib.Path(tmp)), \
                mock.patch.object(hh.subprocess, "run", return_value=done) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hh.ensure_supervisor(), "supervise: checked 1, dead [], started [], skipped disabled []")
        self.assertEqual(run.call_args.kwargs["env"]["PROCMGR_BY"], "hourly")  # its starts are logged by=hourly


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
                args = popen.call_args[0][0]
                self.assertEqual(args[args.index("--lock-wait") + 1], "30")  # the child retries the lock it was handed

    def test_the_child_waits_for_a_lock_released_shortly_after(self):
        import pathlib
        import recover
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recover, "ROOT", pathlib.Path(tmp)):
            held = recover.take_lock()
            self.assertIsNone(recover.take_lock())  # no wait: refused at once
            timer = threading.Timer(1.0, held.close)
            timer.start()
            got = recover.take_lock(wait=10)
            timer.join()
            self.assertIsNotNone(got)
            got.close()

    def test_background_prints_exactly_one_line(self):
        import contextlib
        import io
        import recover
        out = io.StringIO()
        with mock.patch.object(recover, "ensure_interpreter", return_value=("/x/python3", 1)), \
                mock.patch.object(recover, "save_python_path"), \
                mock.patch.object(recover, "spawn_background", return_value="started recover --refresh ..."), \
                contextlib.redirect_stdout(out):
            self.assertEqual(recover.main(["--background", "--by", "test"]), 0)
        self.assertEqual(out.getvalue().splitlines(), ["started recover --refresh ..."])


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


def fake_python(folder, name, body):
    """A stand-in interpreter: a sh script whose exit code depends only on its environment."""
    path = os.path.join(folder, name)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


class InterpreterIsVerifiedInAFreshProcess(unittest.TestCase):
    """ops/python_path named /opt/hermes/.venv/bin/python3, which imports pandas only with PYTHONPATH set."""

    def setUp(self):
        import recover
        self.r = recover
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        (root / ".local").mkdir()
        (root / "ops").mkdir()
        bins = str(root)
        # what the caller has: the venv's PYTHONPATH and VIRTUAL_ENV, no PYTHONUSERBASE
        self.env = mock.patch.dict(os.environ, {"PYTHONPATH": "/opt/data/.local/lib/python3.14/site-packages",
                                                "VIRTUAL_ENV": "/opt/hermes/.venv"})
        self.env.start()
        for k in ("PYTHONUSERBASE", "HERMES_PY", "HERMES_REEXEC"):
            os.environ.pop(k, None)
        self.patches = [mock.patch.object(recover, "DATA_ROOT", root),
                        mock.patch.object(recover, "PY_FILE", root / "ops" / "python_path")]
        for p in self.patches:
            p.start()
        self.venv = fake_python(bins, "venv_python3", '[ -n "$PYTHONPATH" ] && exit 0; exit 1')
        self.tier2 = fake_python(bins, "userbase_python3", '[ -n "$PYTHONUSERBASE" ] && exit 0; exit 1')
        self.tier1 = fake_python(bins, "fresh_python3", '[ -z "$PYTHONPATH$VIRTUAL_ENV" ] && exit 0; exit 1')
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_a_fresh_shell_pass_beats_an_earlier_scripts_py_pass(self):
        with mock.patch.object(self.r, "python_candidates", return_value=[self.venv, self.tier2, self.tier1]):
            self.assertEqual(self.r.find_python(), (self.tier1, 1))
        with mock.patch.object(self.r, "python_candidates", return_value=[self.venv, self.tier2]):
            self.assertEqual(self.r.find_python(), (self.tier2, 2))
        with mock.patch.object(self.r, "python_candidates", return_value=[self.venv]):
            self.assertEqual(self.r.find_python(), ("", 0))  # the venv never passes once PYTHONPATH is stripped

    def test_a_userbase_added_by_scripts_py_or_a_relaunch_is_not_a_fresh_shell(self):
        # scripts/py exports PYTHONUSERBASE and names it in HERMES_USERBASE_ADDED; a search started under it (or after
        # a tier-2 re-launch, whose environment is tier_env(2)) used to pass the tier-2-only python as tier 1
        local = str(self.root / ".local")
        with mock.patch.dict(os.environ, {"PYTHONUSERBASE": local, "HERMES_USERBASE_ADDED": local}):
            with mock.patch.object(self.r, "python_candidates", return_value=[self.tier2, self.tier1]):
                self.assertEqual(self.r.find_python(), (self.tier1, 1))
            with mock.patch.object(self.r, "python_candidates", return_value=[self.tier2]):
                self.assertEqual(self.r.find_python(), (self.tier2, 2))
            self.assertNotIn("PYTHONUSERBASE", self.r.tier_env(1))
            self.assertEqual(self.r.tier_env(2)["PYTHONUSERBASE"], local)
        with mock.patch.dict(os.environ, self.r.tier_env(2), clear=True), \
                mock.patch.object(self.r, "python_candidates", return_value=[self.tier2]):
            self.assertEqual(self.r.find_python(), (self.tier2, 2))  # the re-launched run says the same
        # a PYTHONUSERBASE the shell itself exports is what a fresh shell has: tier 1
        with mock.patch.dict(os.environ, {"PYTHONUSERBASE": local}), \
                mock.patch.object(self.r, "python_candidates", return_value=[self.tier2]):
            self.assertEqual(self.r.find_python(), (self.tier2, 1))

    def test_hermes_py_comes_first_then_the_saved_choice(self):
        (self.root / "ops" / "python_path").write_text(self.tier2 + "\n")
        with mock.patch.dict(os.environ, {"HERMES_PY": self.tier1}):
            self.assertEqual(self.r.python_candidates()[:3], [self.tier1, self.tier2, sys.executable])

    def test_find_python_writes_ops_python_path(self):
        import contextlib
        import io
        (self.root / "ops" / "python_path").write_text(self.venv + "\n")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HERMES_PY": self.tier1}), contextlib.redirect_stdout(out):
            self.assertEqual(self.r.main(["--find-python"]), 0)
        self.assertEqual(out.getvalue().splitlines()[-1], self.tier1)
        self.assertEqual((self.root / "ops" / "python_path").read_text(), self.tier1 + "\n")

    def test_find_python_fails_with_the_list_it_tried(self):
        import contextlib
        import io
        (self.root / "ops" / "python_path").write_text(self.venv + "\n")
        out = io.StringIO()
        with mock.patch.object(self.r, "python_candidates", return_value=[self.venv]), contextlib.redirect_stdout(out):
            self.assertEqual(self.r.main(["--find-python"]), 2)
        self.assertTrue(out.getvalue().startswith("FAIL interpreter"))
        self.assertIn(self.venv, out.getvalue())
        self.assertEqual((self.root / "ops" / "python_path").read_text(), self.venv + "\n")  # left as it was


class BoxLocalFilesAreUntrackedAlone(unittest.TestCase):
    def git(self, repo, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                              capture_output=True, text=True, check=True).stdout

    def test_untrack_keeps_the_file_and_commits_nothing_else(self):
        import recover
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            self.git(repo, "init", "-q")
            (repo / "ops").mkdir()
            (repo / "ops" / "python_path").write_text("/usr/local/bin/python3\n")
            (repo / "a.txt").write_text("a\n")
            (repo / "b.txt").write_text("b\n")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-q", "-m", "start")
            before = self.git(repo, "rev-parse", "HEAD").strip()
            (repo / "b.txt").write_text("b staged by someone else\n")
            self.git(repo, "add", "b.txt")
            recover.STEPS.clear()
            recover.untrack_box_local(repo)
            self.assertTrue(recover.STEPS[-1]["ok"], recover.STEPS[-1])
            self.assertEqual((repo / "ops" / "python_path").read_text(), "/usr/local/bin/python3\n")  # kept on disk
            self.assertEqual(self.git(repo, "ls-files", "ops/python_path"), "")  # not in the index
            self.assertEqual(self.git(repo, "rev-parse", "HEAD~1").strip(), before)
            self.assertEqual(self.git(repo, "show", "--name-status", "--format=", "HEAD").split(),
                             ["D", "ops/python_path"])  # the commit holds the removal and nothing else
            self.assertEqual(self.git(repo, "diff", "--cached", "--name-only").split(), ["b.txt"])  # still staged
            recover.STEPS.clear()
            recover.untrack_box_local(repo)  # second run: nothing tracked, nothing done
            self.assertEqual(recover.STEPS, [])
            self.assertEqual(self.git(repo, "rev-parse", "HEAD~1").strip(), before)

    def start(self, repo):
        self.git(repo, "init", "-q")
        (repo / "ops").mkdir()
        (repo / "ops" / "python_path").write_text("/usr/local/bin/python3\n")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-q", "-m", "start")

    def test_a_lock_left_by_a_killed_run_does_not_block_it(self):
        import recover
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            self.start(repo)
            (repo / ".git" / "recover-untrack.index.lock").write_text("")
            recover.STEPS.clear()
            recover.untrack_box_local(repo)
            self.assertTrue(recover.STEPS[-1]["ok"], recover.STEPS[-1])
            self.assertEqual(self.git(repo, "ls-files", "ops/python_path"), "")

    def test_a_commit_that_landed_is_not_reported_as_still_tracked(self):
        import recover
        real = recover.git
        def flaky(repo, *args, **kw):  # the real index is locked by another git process at the last step
            if args[:3] == ("rm", "-q", "--cached") and not kw.get("extra_env"):
                return subprocess.CompletedProcess(args, 128, "", "fatal: Unable to create index.lock: File exists")
            return real(repo, *args, **kw)
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            self.start(repo)
            recover.STEPS.clear()
            with mock.patch.object(recover, "git", side_effect=flaky):
                recover.untrack_box_local(repo)
            self.assertFalse(recover.STEPS[-1]["ok"])
            self.assertIn("but the index still lists", recover.STEPS[-1]["detail"])
            self.assertEqual(self.git(repo, "show", "--name-status", "--format=", "HEAD").split(),
                             ["D", "ops/python_path"])
            recover.STEPS.clear()
            recover.untrack_box_local(repo)  # the next run unstages it without another commit
            self.assertTrue(recover.STEPS[-1]["ok"], recover.STEPS[-1])
            self.assertIn("unstaged", recover.STEPS[-1]["detail"])
            self.assertEqual(self.git(repo, "ls-files", "ops/python_path"), "")
            self.assertEqual(self.git(repo, "rev-list", "--count", "HEAD").strip(), "2")

    def test_python_path_is_ignored_and_not_in_the_commit_list(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".gitignore")) as fh:
            self.assertIn("ops/python_path", fh.read().splitlines())
        with open(os.path.join(root, "scripts", "recover.py")) as fh:
            src = fh.read()
        block = src.split("mine = [", 1)[1].split("]", 1)[0]
        self.assertNotIn("python_path", block)


class RefreshRunsContractC8(unittest.TestCase):
    def test_steps_in_order(self):
        import recover
        calls = []
        def fake_run(name, cmd, **kw):
            calls.append((name, cmd, kw))
            return {"step": name, "ok": True}
        with mock.patch.object(recover, "run", side_effect=fake_run), \
                mock.patch.object(recover, "record_panel_end"), \
                mock.patch.object(recover, "panel_end", return_value="2026-12-09"):
            recover.refresh()
        self.assertEqual([c[0] for c in calls if c[0] != "ls_live"], ["coinalyze", "laevitas", "panel", "heat", "ledger", "data_json",
                                                 "derivatives_key", "heat_stats", "macro", "ls_board", "internals",
                                                 "risk", "desk", "assemble"])
        by = {c[0]: c for c in calls}
        self.assertTrue(by["ledger"][1][-1].endswith("append_ledger.py"))
        self.assertLessEqual(by["ledger"][2]["timeout"], 300)  # a small step: a long one holds recover.lock
        self.assertEqual(tuple(by["ledger"][2].get("ok_codes", (0,))), (0,))
        self.assertEqual(by["coinalyze"][1][-4:], ["--deadline", "1080", "--wait-lock", "900"])
        self.assertEqual(by["coinalyze"][2].get("retries", 0), 0)
        self.assertGreater(by["coinalyze"][2]["timeout"], 1080)  # the deadline counts from start, lock wait included
        self.assertEqual(by["panel"][1][1:], ["-m", "regime_tester.panel"])
        self.assertTrue(by["heat"][1][-1].endswith("rebuild_dashboard.py"))
        self.assertEqual(tuple(by["heat_stats"][2]["ok_codes"]), (0, 3))
        self.assertEqual(tuple(by["macro"][2]["ok_codes"]), (0, 2))  # 3, a stale series, is a FAIL
        self.assertEqual(tuple(by["ls_board"][2].get("ok_codes", (0,))), (0,))
        self.assertEqual(by["ls_board"][1][-2:], ["--mode", "xs"])
        # breadth and the risk card are rebuilt every morning; a refusal (exit 3) is a FAIL, never an OK
        self.assertTrue(by["internals"][1][-1].endswith("internals.py"))
        self.assertEqual((by["internals"][2]["timeout"], tuple(by["internals"][2].get("ok_codes", (0,)))), (300, (0,)))
        self.assertTrue(by["risk"][1][-1].endswith("build_risk.py"))
        self.assertEqual((by["risk"][2]["timeout"], tuple(by["risk"][2].get("ok_codes", (0,)))), (600, (0,)))
        # the desk after the board it reads and before its key goes on the page; waiting is no failure
        self.assertTrue(by["desk"][1][-1].endswith("desk_run.py"))
        self.assertEqual((by["desk"][2]["timeout"], tuple(by["desk"][2]["ok_codes"])), (900, (0, 75)))
        self.assertEqual(by["assemble"][1][-1], "--no-push")
        for name, cmd, _ in calls:
            self.assertEqual(cmd[0], sys.executable, name)
        laevitas_retry = by["laevitas"][2]["retry_if"]
        self.assertTrue(laevitas_retry("HTTP 502", 1))
        self.assertFalse(laevitas_retry("", 0))
        self.assertFalse(laevitas_retry("basis: shape mismatch, nothing written", 3))  # backlog N10: never retried
        self.assertFalse(laevitas_retry("LAEVITAS_API_KEY missing", 1))

    def test_a_refused_breadth_or_risk_card_is_a_fail_and_assemble_still_runs(self):
        import recover
        ran = []

        def fake_run(cmd, **kw):
            name = os.path.basename(str(cmd[-1]))
            ran.append(name)
            refusals = {"internals.py": "THIN-BREADTH as_of 2026-12-16: above_50d has 12 names of 873",
                        "build_risk.py": "RISK-CARD-REFUSED as_of 2026-12-16: series is for 2026-12-15"}
            if name in refusals:
                return subprocess.CompletedProcess(cmd, 3, refusals[name] + "\n", "")
            return subprocess.CompletedProcess(cmd, 0, "done\n", "")
        recover.STEPS.clear()
        with mock.patch.object(recover.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(recover, "record_panel_end"), \
                mock.patch.object(recover, "panel_end", return_value="2026-12-16"):
            recover.refresh()
        by = {row["step"]: row for row in recover.STEPS}
        self.assertFalse(by["internals"]["ok"])
        self.assertIn("exit 3", by["internals"]["detail"])
        self.assertIn("THIN-BREADTH", by["internals"]["detail"])
        self.assertFalse(by["risk"]["ok"])
        self.assertIn("RISK-CARD-REFUSED", by["risk"]["detail"])
        self.assertTrue(by["assemble"]["ok"])
        # the live baskets after the desk (a list it froze in this refresh is said to be frozen), then the assembler
        self.assertEqual(ran[-5:], ["internals.py", "build_risk.py", "desk_run.py", "ls_live.py", "--no-push"])

    def test_every_daemon_on_changed_code_is_restarted(self):
        # stale_code is procmgr's and means the code changed (tests/test_code_since.py): the supervisor and the
        # scheduler are no exception since 2026-12-17, so panel_append's row (only results changed) and theirs on
        # such a day restart nothing
        import recover
        rows = [{"name": "supervisor", "alive": True, "stale_code": True, "version": "a1"},
                {"name": "scheduler", "alive": True, "stale_code": True, "version": "a1"},
                {"name": "live", "alive": True, "stale_code": True, "version": "a1"},
                {"name": "panel_append", "alive": True, "stale_code": False, "version": "b2"},
                {"name": "sweep_xs", "alive": False, "stale_code": True, "version": "a1", "disabled": True},
                {"name": "high_low", "alive": True, "stale_code": False, "version": "c3"}]
        status = mock.Mock(stdout="\n".join(json.dumps(r) for r in rows), returncode=0)
        names = []
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: names.append(name)), \
                mock.patch.object(recover.subprocess, "run", return_value=status), \
                mock.patch.object(recover, "record"):
            recover.supervise()
        self.assertEqual(names, ["supervise", "restart:supervisor", "restart:scheduler", "restart:live"])
        names.clear()
        status.stdout = "\n".join(json.dumps({**r, "stale_code": False}) for r in rows)
        with mock.patch.object(recover, "run", side_effect=lambda name, cmd, **kw: names.append(name)), \
                mock.patch.object(recover.subprocess, "run", return_value=status), \
                mock.patch.object(recover, "record"):
            recover.supervise()
        self.assertEqual(names, ["supervise"])

    def test_panel_end_more_than_two_days_old_is_a_fail(self):
        import recover
        from datetime import datetime, timedelta, timezone
        today = datetime.now(timezone.utc).date()
        recover.STEPS.clear()
        old = (today - timedelta(days=3)).isoformat()
        with mock.patch.object(recover, "panel_end", return_value=old):
            recover.record_panel_end()
        self.assertFalse(recover.STEPS[-1]["ok"])
        fresh = (today - timedelta(days=1)).isoformat()
        with mock.patch.object(recover, "panel_end", return_value=fresh):
            recover.record_panel_end()
        self.assertTrue(recover.STEPS[-1]["ok"])


class RecordSaysWhichInterpreter(unittest.TestCase):
    def test_record_fields_and_no_key(self):
        import recover
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(recover, "ROOT", pathlib.Path(tmp)), \
                mock.patch.object(recover, "ENV", pathlib.Path(tmp) / ".env"), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_secretvalue123", "PYTHONUSERBASE": "/opt/data/.local"}), \
                mock.patch("regime_tester.results_io.write_result", side_effect=RuntimeError("not stamped in tests")):
            recover.STEPS.clear()
            path = recover.write_record("refresh", "/usr/local/bin/python3", 2)
            text = pathlib.Path(path).read_text()
        rec = json.loads(text)
        self.assertEqual(rec["interpreter"], sys.executable)
        self.assertEqual(rec["jobs_python"], "/usr/local/bin/python3")
        self.assertEqual(rec["jobs_python_tier"], 2)
        self.assertEqual(rec["launch_env"]["pythonuserbase"], "/opt/data/.local")
        self.assertFalse(rec["launch_env"]["pythonuserbase_added"])  # the shell's own
        self.assertIn("enable_user_site", rec["launch_env"])
        self.assertIn("pythonpath_set", rec["launch_env"])
        self.assertNotIn("ghp_secretvalue123", text)
        with mock.patch.dict(os.environ, {"PYTHONUSERBASE": "/opt/data/.local",
                                          "HERMES_USERBASE_ADDED": "/opt/data/.local"}):
            self.assertTrue(recover.launch_env()["pythonuserbase_added"])  # scripts/py's


def load_hourly_health():
    import hourly_health
    return hourly_health


class HourlyHealthNeedsNoPandasToStart(unittest.TestCase):
    """The scheduler imports this module in-process, and a wrong interpreter must still reach ensure_supervisor."""

    def test_no_top_level_import_pulls_pandas(self):
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "scripts", "hourly_health.py")) as fh:
            tree = ast.parse(fh.read())
        top = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                top.add(node.module.split(".")[0])
        self.assertFalse(top & {"pandas", "numpy", "regime_tester"}, top)

    def test_imports_and_decides_with_pandas_blocked(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import sys, json, tempfile, pathlib\n"
            "sys.modules['pandas'] = None; sys.modules['numpy'] = None\n"  # any import of them raises ImportError
            f"sys.path.insert(0, {os.path.join(root, 'scripts')!r})\n"
            "import hourly_health as hh\n"
            "from datetime import datetime, timezone\n"
            "tmp = pathlib.Path(tempfile.mkdtemp()); (tmp / 'ops').mkdir(); hh.ROOT = tmp\n"
            "now = datetime.now(timezone.utc)\n"
            "try:\n"
            "    hh.verify_panel(tmp / 'panel.csv', now); print('read')\n"
            "except ImportError:\n"
            "    print('no pandas')\n"
            "print(hh.catch_up_reason({'status': 'FAIL', 'age': None, 'no_pandas': True}, now))\n"
            "hh.post_line({'status': 'FAIL', 'panel_end': None, 'age': None}, 'started []', None)\n"
            "print('pandas' in sys.modules and sys.modules['pandas'] is not None)\n"
        )
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        self.assertEqual(lines[0], "no pandas")
        self.assertEqual(lines[1], "None")  # no pandas is not a stale panel: no catch-up
        self.assertTrue(lines[2].startswith("POST STATUS FAIL"))
        self.assertEqual(lines[-1], "False")

    def test_a_run_without_pandas_repairs_ops_python_path_and_says_so(self):
        # an old prompt ran $(cat ops/python_path) naming the venv: the job used to end there until a daily run
        # rewrote the file; now it rewrites it at once through recover.py --find-python
        import contextlib
        import io
        hh = load_hourly_health()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "ops").mkdir()
            out = io.StringIO()
            with mock.patch.object(hh, "ROOT", root), \
                    mock.patch.object(hh, "ensure_supervisor", return_value="started []"), \
                    mock.patch.object(hh, "stall_check", return_value=""), \
                    mock.patch.object(hh, "verify_panel", side_effect=ModuleNotFoundError("No module named 'pandas'")), \
                    mock.patch.object(hh, "repair_interpreter", return_value="/usr/local/bin/python3") as repair, \
                    mock.patch.object(hh, "catch_up") as catch_up, \
                    contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                hh.main()
            repair.assert_called_once()
            catch_up.assert_not_called()  # an interpreter without pandas is not a stale panel
            payload = json.loads(next((root / "results").glob("*_hourly.json")).read_text())
            self.assertEqual(payload["interpreter_repair"], "/usr/local/bin/python3")
            last = out.getvalue().strip().splitlines()[-1]
            self.assertTrue(last.startswith("POST STATUS FAIL"), last)
            self.assertIn("ops/python_path=/usr/local/bin/python3", last)

    def test_repair_runs_find_python_and_returns_the_saved_interpreter(self):
        import recover
        if not recover.has_pandas(sys.executable, 1):
            self.skipTest("this interpreter imports pandas only through its inherited environment")
        hh = load_hourly_health()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            os.makedirs(os.path.join(tmp, "ops"))
            for name in ("recover.py", "code_since.py"):  # recover.py imports the second from beside itself
                with open(os.path.join(root, "scripts", name)) as src, \
                        open(os.path.join(tmp, "scripts", name), "w") as dst:
                    dst.write(src.read())
            with mock.patch.object(hh, "ROOT", pathlib.Path(tmp)), \
                    mock.patch.dict(os.environ, {"HERMES_ROOT": tmp, "HERMES_PY": sys.executable,
                                                 "HERMES_DATA_ROOT": tmp}):
                self.assertEqual(hh.repair_interpreter(), sys.executable)
            with open(os.path.join(tmp, "ops", "python_path")) as fh:
                self.assertEqual(fh.read(), sys.executable + "\n")
            with open(os.path.join(tmp, "ops", "health.log")) as fh:
                self.assertIn(f"find_python {sys.executable}", fh.read())


class PanelCheckSplitsRequiredFromSourceLag(unittest.TestCase):
    def setUp(self):
        try:
            import numpy as np
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        self.np, self.pd = np, pd
        self.hh = load_hourly_health()
        self.tmp = tempfile.TemporaryDirectory()
        n = 60
        self.idx = pd.date_range("2026-10-10", periods=n, freq="D")
        cols = list(self.hh.REQUIRED) + ["basis_btc", "basis_eth", "dispersion_14"]
        self.frame = pd.DataFrame({c: np.linspace(100 + i, 140 + 2 * i, n) for i, c in enumerate(cols)},
                                  index=self.idx)
        self.path = pathlib.Path(self.tmp.name) / "panel.csv"
        from datetime import timedelta
        self.today = (self.idx[-1] + timedelta(days=1)).to_pydatetime()

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, frame):
        frame.to_csv(self.path)
        return self.hh.verify_panel(self.path, self.today)

    def test_a_dead_source_is_a_warn_not_a_fail(self):
        f = self.frame.copy()
        f.loc[f.index[-9]:, ["basis_btc", "basis_eth"]] = self.np.nan
        c = self.check(f)
        self.assertEqual(c["status"], "PASS", c["summary"])
        self.assertEqual(c["trailing_blank_cols"], [])
        last = self.idx[-10].date().isoformat()
        self.assertEqual(c["source_lag"], {"basis_btc": last, "basis_eth": last})
        self.assertIn(f" WARN source_lag=basis_btc:{last},basis_eth:{last}", c["summary"])
        self.assertTrue(self.pd.isna(c["panel"]["basis_btc"].iloc[-1]))  # never filled

    def test_a_required_blank_is_a_fail(self):
        f = self.frame.copy()
        f.loc[f.index[-1], "eth_funding"] = self.np.nan
        c = self.check(f)
        self.assertEqual(c["status"], "FAIL")
        self.assertEqual(c["trailing_blank_cols"], ["eth_funding"])
        self.assertEqual(c["source_lag"], {})

    def test_post_line_posts_a_new_source_lag_once(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "ops"))
            def line(check):
                out = io.StringIO()
                with mock.patch.object(self.hh, "ROOT", pathlib.Path(tmp)), contextlib.redirect_stdout(out):
                    self.hh.post_line(check, "started []", None)
                return out.getvalue().strip()
            ok = {"status": "PASS", "panel_end": "2026-12-09", "age": 1}
            self.assertTrue(line(ok).startswith("POST "))
            self.assertTrue(line(ok).startswith("QUIET "))
            lagged = dict(ok, source_lag={"basis_btc": "2026-11-28"})
            first = line(lagged)
            self.assertTrue(first.startswith("POST "))
            self.assertIn("WARN source_lag=basis_btc:2026-11-28", first)
            self.assertTrue(line(lagged).startswith("QUIET "))


class CatchUpTriggers(unittest.TestCase):
    def setUp(self):
        self.hh = load_hourly_health()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "ops").mkdir()
        self.patch = mock.patch.object(self.hh, "ROOT", self.root)
        self.patch.start()
        from datetime import datetime, timezone
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def status(self, status, minutes_ago):
        ts = int(self.now.timestamp()) - minutes_ago * 60
        (self.root / "ops" / "coinalyze_status.json").write_text(json.dumps(
            {"ts": "2026-12-10T11:00:00Z", "ts_epoch": ts, "status": status,
             "behind": {"funding-rate-history": "2026-12-07"} if status == "behind" else {},
             "endpoints": {}, "retry_after_epoch": None}))

    def test_reasons(self):
        fresh = {"status": "PASS", "age": 1, "trailing_blank_cols": []}
        self.assertIsNone(self.hh.catch_up_reason(fresh, self.now))  # no status file
        self.status("behind", 45)
        self.assertIn("coinalyze behind", self.hh.catch_up_reason(fresh, self.now))
        self.assertIn("funding-rate-history", self.hh.catch_up_reason(fresh, self.now))
        self.status("behind", 10)  # a refresh may still be at work
        self.assertIsNone(self.hh.catch_up_reason(fresh, self.now))
        self.status("current", 45)
        self.assertIsNone(self.hh.catch_up_reason(fresh, self.now))
        self.status("busy", 45)
        self.assertIsNone(self.hh.catch_up_reason(fresh, self.now))
        self.assertIn("age 3d", self.hh.catch_up_reason({"status": "FAIL", "age": 3}, self.now))
        self.assertIn("required blanks", self.hh.catch_up_reason(
            {"status": "FAIL", "age": 1, "trailing_blank_cols": ["alt_funding"]}, self.now))
        self.assertIsNone(self.hh.catch_up_reason({"status": "PASS", "age": 1, "source_lag": {"basis_btc": "x"}},
                                                  self.now))
        self.assertEqual(self.hh.catch_up_reason({"status": "FAIL", "age": None}, self.now), "panel unreadable")

    def test_the_marker_is_written_only_after_a_start(self):
        def fake_run(cmd, **kw):
            line = "started recover --refresh in the background, pid 1" if self.started else \
                "not started: a recover is already running (ops/locks/recover.lock); its log so far: x"
            return mock.Mock(returncode=0, stdout=line + "\n" if "--background" in cmd else "SUMMARY x\n", stderr="")
        marker = self.root / "ops" / "catchup_last"
        with mock.patch.object(self.hh.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(self.hh, "health_log"), mock.patch("builtins.print"):
            self.started = False
            self.assertTrue(self.hh.catch_up(self.now, "age 3d").startswith("not started"))
            self.assertFalse(marker.exists())
            self.started = True
            self.assertTrue(self.hh.catch_up(self.now, "age 3d").startswith("started"))
            self.assertTrue(marker.exists())


class LauncherFindsAWorkingPython(unittest.TestCase):
    def test_a_wrong_python_path_is_replaced(self):
        import recover
        if not recover.has_pandas(sys.executable, 2):
            self.skipTest("this interpreter imports pandas only through its inherited environment")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            os.makedirs(os.path.join(tmp, "ops"))
            for name in ("py", "recover.py", "code_since.py"):
                with open(os.path.join(root, "scripts", name)) as src, \
                        open(os.path.join(tmp, "scripts", name), "w") as dst:
                    dst.write(src.read())
            with open(os.path.join(tmp, "scripts", "x.py"), "w") as fh:
                fh.write("import sys, pandas\nprint('ran', sys.executable, sys.argv[1:])\n")
            broken = fake_python(tmp, "nopandas", "exit 1")
            with open(os.path.join(tmp, "ops", "python_path"), "w") as fh:
                fh.write(broken + "\n")
            env = {k: v for k, v in os.environ.items() if k not in ("HERMES_ROOT", "PYTHONUSERBASE")}
            env.update(HERMES_PY=sys.executable, HERMES_DATA_ROOT=tmp, PYTHONPATH="/nonexistent")
            p = subprocess.run(["sh", os.path.join(tmp, "scripts", "py"), "scripts/x.py", "a b"], cwd="/",
                               env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.strip(), f"ran {sys.executable} ['a b']")
            with open(os.path.join(tmp, "ops", "python_path")) as fh:
                self.assertEqual(fh.read(), sys.executable + "\n")

    def test_the_job_runs_in_tier_2_from_the_repo_root_with_the_added_userbase_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            os.makedirs(os.path.join(tmp, "ops"))
            os.makedirs(os.path.join(tmp, ".local"))
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(root, "scripts", "py")) as src, open(os.path.join(tmp, "scripts", "py"), "w") as dst:
                dst.write(src.read())
            # passes scripts/py's check (any -c exits 0), then reports the environment it was run in
            fake = fake_python(tmp, "envpython", '[ "$1" = "-c" ] && exit 0\n'
                               'echo "ub=${PYTHONUSERBASE:-} mark=${HERMES_USERBASE_ADDED:-} '
                               'pp=${PYTHONPATH:-} ve=${VIRTUAL_ENV:-} pwd=$(pwd -P) args=$*"')
            with open(os.path.join(tmp, "ops", "python_path"), "w") as fh:
                fh.write(fake + "\n")
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUSERBASE", "HERMES_USERBASE_ADDED")}
            env.update(HERMES_DATA_ROOT=tmp, PYTHONPATH="/opt/data/.local/lib/python3.14/site-packages",
                       VIRTUAL_ENV="/opt/hermes/.venv")
            p = subprocess.run(["sh", os.path.join(tmp, "scripts", "py"), "scripts/x.py", "--flag"], cwd="/",
                               env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            local = os.path.join(tmp, ".local")
            self.assertEqual(p.stdout.strip(), f"ub={local} mark={local} pp= ve= pwd={os.path.realpath(tmp)} "
                                               f"args=scripts/x.py --flag")
            env["PYTHONUSERBASE"] = "/home/agent/.local"  # the shell's own is kept and not marked as added
            p = subprocess.run(["sh", os.path.join(tmp, "scripts", "py"), "scripts/x.py"], cwd="/",
                               env=env, capture_output=True, text=True, timeout=60)
            self.assertTrue(p.stdout.startswith("ub=/home/agent/.local mark= pp= "), p.stdout)


def sh(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(cwd),
                          capture_output=True, text=True, check=True).stdout.strip()


def empty_the_blob(repo, rev_path):
    """Empty the loose object file of a blob, as the cut-short write on the box did (2026-12-13)."""
    sha = sh(repo, "rev-parse", rev_path)
    obj = pathlib.Path(sh(repo, "rev-parse", "--absolute-git-dir")) / "objects" / sha[:2] / sha[2:]
    os.chmod(obj, 0o644)
    obj.write_bytes(b"")
    return obj


class AStepThatTimesOutSaysWhereItHung(unittest.TestCase):
    def test_partial_output_of_both_streams(self):
        # macro sat at 900 s for three days with 'timed out after 900s' and nothing else; the exception carries bytes
        # even under text=True, and a puller's progress may be on stderr
        import recover
        recover.STEPS.clear()
        code = ("import sys, time; print('macro_pull: DGS10.csv 4100 bytes', flush=True); "
                "sys.stderr.write('stuck on VIXCLS\\n'); sys.stderr.flush(); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recover, "ROOT", pathlib.Path(tmp)):
            row = recover.run("macro", [sys.executable, "-c", code], timeout=3)
        self.assertFalse(row["ok"])
        self.assertIn("timed out after 3s; last output: macro_pull: DGS10.csv 4100 bytes | stuck on VIXCLS",
                      row["detail"])


class GitDamageIsRepairedOnceAndNothingElseIsCommitted(unittest.TestCase):
    """2026-12-13: an empty loose object in the dashboard checkout failed every push. git names the damage first and
    ends with 'remote rejected (unpacker error)' and 'failed to push some refs', so the three-line tail the push detail
    keeps never matched GIT_DAMAGE and the repair never ran."""

    def setUp(self):
        import push
        import recover
        self.r = recover
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name)
        self.remote = base / "remote.git"
        sh(base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = base / "seed"
        sh(base, "clone", "-q", str(self.remote), str(seed))
        (seed / "data.json").write_text('{"panel_end": "2026-12-09"}\n')
        (seed / "index.html").write_text("<html></html>\n")
        sh(seed, "add", ".")
        sh(seed, "commit", "-q", "-m", "seed")
        sh(seed, "push", "-q", "origin", "HEAD:main")
        self.dash = base / "dashboard"
        sh(base, "clone", "-q", "--no-local", "-b", "main", str(self.remote), str(self.dash))  # objects not shared
        self.research = base / "research"  # not a checkout here: only the dashboard is pushed

        def real_push(name):  # scripts/push.py's push(), against the local remote
            p = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=str(self.dash), capture_output=True,
                               text=True)
            if p.returncode != 0:
                sys.stderr.write(p.stderr)
                raise SystemExit(f"{name} push failed")
            return p.stderr.strip().splitlines()[-1]
        self.patches = [mock.patch.object(recover, "ROOT", self.research), mock.patch.object(recover, "DASH", self.dash),
                        mock.patch.object(recover, "ENV", base / "no.env"),
                        mock.patch.object(recover, "panel_end", return_value="2026-12-14"),
                        mock.patch.object(push, "push", side_effect=real_push)]
        for p in self.patches:
            p.start()
        recover.STEPS.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def step(self, name):
        return next(s for s in self.r.STEPS if s["step"] == name)

    def test_a_push_failed_by_an_empty_object_is_repaired_and_data_json_alone_committed_again(self):
        # yesterday's data commit never reached GitHub and its blob is now an empty file
        (self.dash / "data.json").write_text('{"panel_end": "2026-12-13"}\n')
        sh(self.dash, "commit", "-q", "-am", "recover: data panel_end 2026-12-13")
        empty_the_blob(self.dash, "HEAD:data.json")
        (self.dash / "data.json").write_text('{"panel_end": "2026-12-14"}\n')  # today's build
        (self.dash / "notes.txt").write_text("not the box's to commit\n")  # untracked: must stay so
        self.r.commit_and_push("recover refresh")
        self.assertTrue(self.step("repair:dashboard")["ok"], self.r.STEPS)
        push = self.step("push:dashboard")
        self.assertTrue(push["ok"], self.r.STEPS)
        self.assertIn("after the repair", push["detail"])
        self.assertEqual(sh(self.remote, "show", "main:data.json"), '{"panel_end": "2026-12-14"}')
        self.assertEqual(sh(self.dash, "show", "--name-only", "--format=", "HEAD"), "data.json")
        self.assertIn("after a git repair", sh(self.dash, "log", "-1", "--format=%s"))
        self.assertEqual(sh(self.dash, "status", "--porcelain"), "?? notes.txt")
        self.assertEqual(sum(s["step"].startswith("repair:") for s in self.r.STEPS), 1)  # once, no loop

    def test_a_rejected_push_is_not_taken_for_damage(self):
        # GitHub ahead (a merged pull request) is the merge-and-retry path, not an fsck
        clean = self.r.git_damaged(self.dash, " ! [rejected]        HEAD -> main (fetch first)\n"
                                   "error: failed to push some refs to 'https://github.com/luke815/Hermes-Dashboard-1.git'\n"
                                   "hint: Updates were rejected because the remote contains work that you do not\n")
        self.assertFalse(clean)

    def test_a_repair_that_raises_is_a_fail_and_the_run_goes_on(self):
        import repair_git
        (self.dash / "data.json").write_text('{"panel_end": "2026-12-13"}\n')
        sh(self.dash, "commit", "-q", "-am", "recover: data panel_end 2026-12-13")
        empty_the_blob(self.dash, "HEAD:data.json")  # unpushed, so the push needs it
        timeout = subprocess.TimeoutExpired(["git", "fetch", "--refetch", "origin", "main"], 1800)
        with mock.patch.object(repair_git, "repair", side_effect=timeout):
            self.r.check_git(repair=True)  # does not raise
            self.r.commit_and_push("recover refresh")  # nor here: the merge-and-retry path still runs
        self.assertFalse(self.step("git:dashboard")["ok"])
        self.assertIn("TimeoutExpired", self.step("git:dashboard")["detail"])
        self.assertFalse(self.step("repair:dashboard")["ok"])
        self.assertIn("push:dashboard", [s["step"] for s in self.r.STEPS])

    def test_check_finds_an_empty_object_and_writes_nothing(self):
        import repair_git
        (self.dash / "data.json").write_text('{"panel_end": "2026-12-13"}\n')
        sh(self.dash, "commit", "-q", "-am", "recover: data panel_end 2026-12-13")  # a loose blob, as on the box
        obj = empty_the_blob(self.dash, "HEAD:data.json")
        git_dir = self.dash / ".git"

        def snapshot():
            return sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in git_dir.rglob("*") if p.is_file())
        before = snapshot()
        with mock.patch.object(repair_git, "repair", side_effect=AssertionError("check must not repair")):
            self.r.check_git(repair=False)
        self.assertEqual(snapshot(), before)
        self.assertTrue(obj.exists())
        row = self.step("git:dashboard")
        self.assertFalse(row["ok"])
        self.assertIn("1 empty loose object", row["detail"])


class AResearchRepairCommitsTheRunsFilesAgain(unittest.TestCase):
    def test_files_dropped_by_the_reset_are_committed_again(self):
        # a repair that pointed research at origin/main dropped today's recovery commit and kept the files on disk;
        # the push after it went out without them, and the ledger and board sat uncommitted until the next run
        import recover
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            sh(root, "init", "-q", "-b", "main")
            (root / "README").write_text("r\n")
            sh(root, "add", ".")
            sh(root, "commit", "-q", "-m", "start")
            (root / "results").mkdir()
            (root / "results" / f"{today}_ls_board.json").write_text("{}\n")
            (root / "results" / "ls_ledger.csv").write_text("date,x\n")
            (root / "other.txt").write_text("someone's edit\n")
            sh(root, "add", "other.txt")  # staged by someone else: never part of the box's commit

            def repair(name, repo):
                sh(repo, "reset", "-q", "--soft", "HEAD~1")  # the box's own commit dropped, the files kept
                sh(repo, "reset", "-q", "--", f"results/{today}_ls_board.json", "results/ls_ledger.csv")
                return True, "OK   repair:research fsck clean"
            pushes = [(False, "research push failed", "error: object file .git/objects/ab/cdef is empty\n"),
                      (True, "abc..def  HEAD -> main", "")]
            recover.STEPS.clear()
            with mock.patch.object(recover, "ROOT", root), mock.patch.object(recover, "DASH", root / "nodash"), \
                    mock.patch.object(recover, "ENV", root / "no.env"), \
                    mock.patch.object(recover, "panel_end", return_value="2026-12-14"), \
                    mock.patch.object(recover, "push_attempt", side_effect=pushes), \
                    mock.patch.object(recover, "run_repair", side_effect=repair):
                recover.commit_and_push("recover refresh")
            self.assertTrue(next(s for s in recover.STEPS if s["step"] == "push:research")["ok"], recover.STEPS)
            self.assertEqual(sorted(sh(root, "show", "--name-only", "--format=", "HEAD").split()),
                             sorted([f"results/{today}_ls_board.json", "results/ls_ledger.csv"]))
            self.assertIn("after a git repair", sh(root, "log", "-1", "--format=%s"))
            self.assertEqual(sh(root, "diff", "--cached", "--name-only"), "other.txt")  # still staged, not committed


if __name__ == "__main__":
    unittest.main()

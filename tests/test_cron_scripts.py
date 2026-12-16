"""The no-agent cron job scripts (2026-12-16): Hermes posts their stdout as it is and posts nothing for an empty one.

From 2026-12-15 15:05 to 12-16 14:03 UTC the model's weekly limit stopped every LLM cron job, and with it the hourly
supervisor step: a day of scheduled jobs was missed. These scripts run without the model. regime_hourly.sh prints
hourly_health.py's POST line without the word POST, nothing on QUIET, and a crash line otherwise;
regime_daily_refresh.sh prints recover.py --background's one line. install_cron_scripts.sh writes stubs that run them.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOURLY = ROOT / "ops" / "cron" / "scripts" / "regime_hourly.sh"
DAILY = ROOT / "ops" / "cron" / "scripts" / "regime_daily_refresh.sh"
INSTALL = ROOT / "scripts" / "install_cron_scripts.sh"


class Wrappers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "scripts").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def fake_py(self, output, code=0):
        """scripts/py stand-in: prints the given output whatever script it is asked to run."""
        (self.repo / "scripts" / "out.txt").write_text(output)
        (self.repo / "scripts" / "py").write_text(f'#!/bin/sh\ncat "$(dirname "$0")/out.txt"\nexit {code}\n')

    def run_script(self, script):
        env = dict(os.environ, HERMES_REPO=str(self.repo))
        p = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env, timeout=30)
        return p.returncode, p.stdout

    def test_post_is_posted_without_the_word(self):
        self.fake_py("FAIL panel_end=2026-12-14\nresults/x.json\nPOST STATUS FAIL panel_end=2026-12-14 age=2d\n", code=1)
        self.assertEqual(self.run_script(HOURLY), (0, "STATUS FAIL panel_end=2026-12-14 age=2d\n"))

    def test_a_traceback_after_quiet_is_a_crash(self):
        self.fake_py("QUIET STATUS OK panel_end=2026-12-15 age=1d\nTraceback (most recent call last):\n  File x\n"
                     "OSError: [Errno 28] No space left on device\n", 1)
        self.assertEqual(self.run_script(HOURLY),
                         (0, "hourly_health crashed: OSError: [Errno 28] No space left on device\n"))

    def test_quiet_posts_nothing(self):
        self.fake_py("PASS panel_end=2026-12-15\n{\"heat\": -0.1}\nQUIET STATUS OK panel_end=2026-12-15 age=1d\n")
        self.assertEqual(self.run_script(HOURLY), (0, ""))

    def test_a_crash_posts_its_last_line(self):
        self.fake_py("Traceback (most recent call last):\n  File x\nModuleNotFoundError: No module named 'pandas'\n\n", 1)
        self.assertEqual(self.run_script(HOURLY),
                         (0, "hourly_health crashed: ModuleNotFoundError: No module named 'pandas'\n"))

    def test_no_interpreter_is_posted(self):
        self.fake_py("scripts/py: no python imports pandas (ops/python_path: ); set HERMES_PY\n", 127)
        code, out = self.run_script(HOURLY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("hourly_health crashed: scripts/py: no python imports pandas"))

    def test_daily_refresh_posts_the_one_line(self):
        self.fake_py("started recover --refresh in the background, pid 955, log ops/logs/recover.log; previous run: "
                     "SUMMARY recover refresh: panel_end=2026-12-14 fresh=True pushed=True failed=none\n")
        code, out = self.run_script(DAILY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("started recover --refresh in the background, pid 955"))
        self.assertEqual(out.count("\n"), 1)

    def test_no_output_at_all_says_the_exit_code(self):
        # a python killed before it flushed prints nothing: the hourly post says so, and the daily one is not a bare
        # newline, which Hermes would post as nothing while the exit 0 sends no alert either
        self.fake_py("", 137)
        self.assertEqual(self.run_script(HOURLY), (0, "hourly_health crashed: no output, exit 137\n"))
        self.assertEqual(self.run_script(DAILY), (0, "regime-daily-refresh: recover.py printed nothing, exit 137\n"))

    def test_a_missing_repo_is_said(self):
        env = dict(os.environ, HERMES_REPO=str(Path(self.tmp.name) / "nope"))
        p = subprocess.run(["sh", str(HOURLY)], capture_output=True, text=True, env=env, timeout=30)
        self.assertIn("is missing", p.stdout)


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, home):
        env = dict(os.environ, HERMES_HOME=str(home), HERMES_DATA_ROOT=str(self.data.resolve()))
        return subprocess.run(["sh", str(INSTALL)], capture_output=True, text=True, env=env, timeout=30)

    def test_stubs_run_the_committed_scripts(self):
        home = self.data / ".hermes"
        p = self.run_install(home)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for name in ("regime_hourly.sh", "regime_daily_refresh.sh"):
            stub = home / "scripts" / name
            self.assertTrue(os.access(stub, os.X_OK))
            self.assertIn(f"exec sh '{ROOT}/ops/cron/scripts/{name}' \"$@\"", stub.read_text())
        self.assertEqual(p.stdout.count("OK   install_cron_scripts"), 2)
        self.assertEqual([f.name for f in (home / "scripts").iterdir() if f.name.startswith(".")], [])
        self.assertEqual(self.run_install(home).returncode, 0)  # idempotent

    def test_a_stub_runs_a_checkout_whose_path_has_a_space_and_a_quote(self):
        # 2026-12-16: the stub named the path unquoted, so 'Application Support' (this checkout) ran
        # 'sh /Users/.../Application' and failed with 127; and it ran against /opt/data/... whatever checkout wrote it
        repo = Path(self.tmp.name) / "re po's"
        for rel in ("scripts/install_cron_scripts.sh", "ops/cron/scripts/regime_hourly.sh",
                    "ops/cron/scripts/regime_daily_refresh.sh"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, repo / rel)
        (repo / "scripts" / "py").write_text('#!/bin/sh\necho "POST STATUS OK from $(pwd -P)"\n')
        home = self.data / ".hermes"
        env = dict(os.environ, HERMES_HOME=str(home), HERMES_DATA_ROOT=str(self.data.resolve()))
        p = subprocess.run(["sh", str(repo / "scripts" / "install_cron_scripts.sh")], capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        env.pop("HERMES_REPO", None)
        run = subprocess.run(["sh", str(home / "scripts" / "regime_hourly.sh")], capture_output=True, text=True,
                             env=env, timeout=30, cwd="/")
        self.assertEqual((run.returncode, run.stdout), (0, f"STATUS OK from {repo.resolve()}\n"), run.stderr)

    def test_a_dot_dot_out_of_the_write_root_is_refused(self):
        # canon resolves only the part that exists; mkdir -p would then follow a .. after a folder it creates
        home = self.data / "new" / ".." / ".." / "elsewhere" / ".hermes"
        p = self.run_install(home)
        self.assertEqual(p.returncode, 1)
        self.assertIn("has a .. in it", p.stdout)
        self.assertFalse((Path(self.tmp.name) / "elsewhere").exists())
        self.assertFalse((self.data / "new").exists())

    def test_a_scripts_folder_symlinked_out_of_the_write_root_is_refused(self):
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        home = self.data / ".hermes"
        home.mkdir()
        (home / "scripts").symlink_to(outside)
        p = self.run_install(home)
        self.assertEqual(p.returncode, 1)
        self.assertIn("outside", p.stdout)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_home_symlinked_into_the_write_root_is_accepted(self):
        (self.data / ".hermes").mkdir()
        link = Path(self.tmp.name) / "home-link"
        link.symlink_to(self.data / ".hermes")
        p = self.run_install(link)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue((self.data / ".hermes" / "scripts" / "regime_hourly.sh").exists())

    def test_a_home_outside_the_write_root_is_refused(self):
        outside = Path(self.tmp.name) / "elsewhere" / ".hermes"
        p = self.run_install(outside)
        self.assertEqual(p.returncode, 1)
        self.assertIn("outside", p.stdout)
        self.assertFalse((outside / "scripts").exists())


if __name__ == "__main__":
    unittest.main()

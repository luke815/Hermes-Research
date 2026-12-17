"""The sync step keeps the whole list of uncommitted edits on the box (2026-12-17).

The 2026-12-17 record cut its sync detail at 400 characters, in the middle of the list, so nobody could tell from
GitHub whether code besides regime_tester/factors.py had been edited on the box. Code edits now come first in the
detail, and the full list and the code-only list are fields of their own, which are never cut.

Git runs only in temporary repositories (a bare origin and a clone); nothing reaches the network.
"""

import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import recover  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo),
                          capture_output=True, text=True, check=True).stdout.strip()


class SyncKeepsTheWholeDirtyList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name)
        self.origin, self.box = base / "origin.git", base / "box"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "clone", "-q", str(self.origin), str(self.box))
        git(self.box, "checkout", "-q", "-b", "main")
        self.files = [f"results/2026-11-{d:02d}_a_long_result_name_for_padding.json" for d in range(1, 21)]
        for p in self.files + ["regime_tester/factors.py", "scripts/zz_late_in_the_alphabet.py"]:
            f = self.box / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("0\n")
        git(self.box, "add", "-A")
        git(self.box, "commit", "-q", "-m", "start")
        git(self.box, "push", "-q", "origin", "main")
        for p in self.files + ["regime_tester/factors.py", "scripts/zz_late_in_the_alphabet.py"]:
            (self.box / p).write_text("edited on the box\n")
        self.patches = [mock.patch.object(recover, "ROOT", self.box), contextlib.redirect_stdout(io.StringIO())]
        for p in self.patches:
            p.__enter__()
        recover.STEPS.clear()

    def tearDown(self):
        for p in reversed(self.patches):
            p.__exit__(None, None, None)
        recover.STEPS.clear()
        self.tmp.cleanup()

    def test_code_edits_come_first_and_the_full_list_is_its_own_field(self):
        with mock.patch.object(recover, "untrack_box_local", lambda repo: None):
            recover.sync("research", self.box)
        row = recover.STEPS[-1]
        self.assertTrue(row["ok"], row)
        self.assertEqual(row["uncommitted_code"], ["regime_tester/factors.py", "scripts/zz_late_in_the_alphabet.py"])
        self.assertEqual(sorted(row["uncommitted"]), sorted(self.files + row["uncommitted_code"]))
        self.assertLessEqual(len(row["detail"]), 400)  # the detail is still cut ...
        self.assertIn("22 uncommitted edits left as they were, code first: ['regime_tester/factors.py', "
                      "'scripts/zz_late_in_the_alphabet.py'", row["detail"])  # ... but never before the code

    def test_a_clean_checkout_says_none(self):
        git(self.box, "checkout", "-q", "--", ".")
        with mock.patch.object(recover, "untrack_box_local", lambda repo: None):
            recover.sync("research", self.box)
        row = recover.STEPS[-1]
        self.assertTrue(row["ok"], row)
        self.assertIn("uncommitted edits left as they were: none", row["detail"])
        self.assertEqual((row["uncommitted"], row["uncommitted_code"]), ([], []))


if __name__ == "__main__":
    unittest.main()

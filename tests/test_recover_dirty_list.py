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


class AnEditThatGitHubHasToo(unittest.TestCase):
    """Git refuses a merge over an edited file even when the merge would write the same bytes. The box holds three such
    files since 2026-12-17, and the pull request that brings them would have been the last one to reach it."""

    OLD, NEW = "one\ntwo\nthree\n", "one\nTWO\nthree\n"
    FILES = ("regime_tester/factors.py", "tests/test_a.py", "tests/test_b.py", "scripts/mine.py", "scripts/new_on_main.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.origin, self.box, self.dev = base / "origin.git", base / "box", base / "dev"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "clone", "-q", str(self.origin), str(self.dev))
        git(self.dev, "checkout", "-q", "-b", "main")
        for p in self.FILES[:4]:
            self.put(self.dev, p, self.OLD)
        self.push("start")
        git(base, "clone", "-q", str(self.origin), str(self.box))
        for p in (mock.patch.object(recover, "ROOT", self.box), contextlib.redirect_stdout(io.StringIO())):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        recover.STEPS.clear()
        self.addCleanup(recover.STEPS.clear)

    def put(self, repo, path, text, mode=0o644):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
        (repo / path).chmod(mode)

    def push(self, message):
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-q", "-m", message)
        git(self.dev, "push", "-q", "origin", "main")

    def sync(self):
        recover.STEPS.clear()
        recover.sync("research", self.box)
        return recover.STEPS[-1]

    def merged(self):
        return subprocess.run(["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"], cwd=self.box).returncode == 0

    def status(self):
        return subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=self.box, capture_output=True,
                              text=True, check=True).stdout.splitlines()

    def test_git_itself_refuses(self):
        self.put(self.box, self.FILES[0], self.NEW)
        self.put(self.dev, self.FILES[0], self.NEW)
        self.push("the same edit")
        git(self.box, "fetch", "-q", "origin")
        got = subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=self.box, capture_output=True, text=True)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("would be overwritten by merge", got.stderr)

    def test_the_three_files_make_way_and_another_edit_stays(self):
        for p in self.FILES[:3]:
            self.put(self.box, p, self.NEW)
            self.put(self.dev, p, self.NEW)
        git(self.box, "add", self.FILES[1])  # one of them staged
        self.put(self.box, "scripts/mine.py", "only here\n")
        self.push("the box's edits, by pull request")
        row = self.sync()
        self.assertTrue(row["ok"], row)
        self.assertTrue(self.merged())
        self.assertEqual(self.status(), [" M scripts/mine.py"])
        self.assertEqual((self.box / "scripts/mine.py").read_text(), "only here\n")
        for p in self.FILES[:3]:
            self.assertEqual((self.box / p).read_text(), self.NEW)
        self.assertEqual((row["same_as_github"], row["uncommitted"]), (list(self.FILES[:3]), ["scripts/mine.py"]))
        self.assertIn("3 file(s) edited here into what origin/main has, put back to HEAD for the merge: "
                      "['regime_tester/factors.py', 'tests/test_a.py', 'tests/test_b.py']; 1 uncommitted edits left as they "
                      "were, code first: ['scripts/mine.py']", row["detail"])
        self.assertEqual(self.sync()["same_as_github"], [])

    def test_before_github_has_the_edit_nothing_is_touched(self):
        self.put(self.box, self.FILES[0], self.NEW)
        self.put(self.dev, "README.md", "more\n")
        self.push("something else")
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"], row["uncommitted"]), (True, [], [self.FILES[0]]))
        self.assertEqual((self.box / self.FILES[0]).read_text(), self.NEW)

    def test_what_would_be_lost_is_left_alone(self):
        """Each of these stops the merge as it did before, and not a byte of it changes."""
        def one_word_more():
            self.put(self.box, self.FILES[0], self.NEW + "and more\n")

        def another_version_staged():
            self.put(self.box, self.FILES[0], "a third version\n")
            git(self.box, "add", self.FILES[0])
            self.put(self.box, self.FILES[0], self.NEW)

        def a_mode_neither_has():
            self.put(self.box, self.FILES[0], self.NEW, 0o755)

        def a_commit_here_too():
            self.put(self.box, self.FILES[0], self.OLD + "four\n")
            git(self.box, "commit", "-q", "-am", "on the box")
            self.put(self.box, self.FILES[0], self.NEW)

        def deleted_here():
            (self.box / self.FILES[0]).unlink()
        self.put(self.dev, self.FILES[0], self.NEW)
        self.push("the edit")
        start = git(self.box, "rev-parse", "HEAD")
        for case in (one_word_more, another_version_staged, a_mode_neither_has, a_commit_here_too, deleted_here):
            git(self.box, "reset", "-q", "--hard", start)
            case()
            path = self.box / self.FILES[0]
            before = (self.status(), path.exists() and (path.read_text(), path.stat().st_mode),
                      git(self.box, "ls-files", "-s"), git(self.box, "rev-parse", "HEAD"))
            row = self.sync()
            self.assertEqual((row["same_as_github"], self.FILES[0] in row["uncommitted"]), ([], True), case.__name__)
            if case is not deleted_here:  # over a file that is gone git merges, and brings it back
                self.assertFalse(row["ok"], case.__name__)
                self.assertEqual((self.status(), path.exists() and (path.read_text(), path.stat().st_mode),
                                  git(self.box, "ls-files", "-s"), git(self.box, "rev-parse", "HEAD")), before, case.__name__)

    def test_a_mode_that_only_github_changed(self):
        self.put(self.box, self.FILES[0], self.NEW)
        self.put(self.dev, self.FILES[0], self.NEW, 0o755)
        self.push("the edit, and runnable")
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"], self.status()), (True, [self.FILES[0]], []))
        self.assertTrue((self.box / self.FILES[0]).stat().st_mode & 0o100)

    def test_a_checkout_that_looks_at_no_modes(self):
        git(self.box, "config", "core.fileMode", "false")
        self.put(self.box, self.FILES[0], self.NEW, 0o755)
        self.put(self.dev, self.FILES[0], self.NEW)
        self.push("the edit")
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"], self.status()), (True, [self.FILES[0]], []))

    def test_files_that_main_deletes(self):
        for p in self.FILES[:3]:
            (self.dev / p).unlink()
        self.push("three files go")
        (self.box / self.FILES[0]).unlink()  # gone here too
        git(self.box, "rm", "-q", self.FILES[1])  # and staged
        self.put(self.box, self.FILES[2], "an edit of the box\n")
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"]), (False, list(self.FILES[:2])))
        self.assertEqual((self.box / self.FILES[2]).read_text(), "an edit of the box\n")
        self.assertEqual(sorted(self.status()), [" D regime_tester/factors.py", " M tests/test_b.py", "D  tests/test_a.py"])
        git(self.box, "checkout", "-q", "HEAD", "--", self.FILES[2])
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"], self.status()), (True, list(self.FILES[:2]), []))
        self.assertFalse(any((self.box / p).exists() for p in self.FILES[:3]))

    def test_a_new_file_staged_here_and_merged_there(self):
        self.put(self.box, self.FILES[4], self.NEW)
        git(self.box, "add", self.FILES[4])
        self.put(self.dev, self.FILES[4], self.NEW)
        self.push("a new script")
        row = self.sync()
        self.assertEqual((row["ok"], row["same_as_github"], self.status()), (True, [self.FILES[4]], []))
        self.assertEqual((self.box / self.FILES[4]).read_text(), self.NEW)

    def test_a_merge_that_then_fails_leaves_the_box_as_it_was(self):
        for p in self.FILES[:2]:
            self.put(self.box, p, self.NEW, 0o640)
            self.put(self.dev, p, self.NEW)
        self.put(self.box, self.FILES[4], self.NEW)
        git(self.box, "add", self.FILES[1], self.FILES[4])
        self.put(self.dev, self.FILES[4], self.NEW)
        blockers = {"scripts/mine.py": "main's\n"}  # an edit in the way, then a commit that conflicts
        for p, text in blockers.items():
            self.put(self.dev, p, text)
        self.push("the edits, and one the box has otherwise")
        self.put(self.box, "scripts/mine.py", "the box's\n")

        def state():
            names = self.FILES
            return (self.status(), git(self.box, "ls-files", "-s"), [(self.box / p).read_text() for p in names],
                    [(self.box / p).stat().st_mode for p in names])
        for committed in (False, True):
            if committed:
                git(self.box, "commit", "-q", "-m", "mine", "--", "scripts/mine.py")
            before = state()
            row = self.sync()
            self.assertEqual((row["ok"], row["same_as_github"]), (False, [self.FILES[0], self.FILES[4], self.FILES[1]]))
            self.assertEqual(state(), before)
            self.assertIn("put back for the merge and, as it failed, edited again: ['regime_tester/factors.py'", row["detail"])
            self.assertEqual(set(row["uncommitted"]), {*self.FILES[:2], self.FILES[4], *(() if committed else ("scripts/mine.py",))})
            self.assertFalse(self.merged())

    def test_the_files_this_script_owns_are_not_its_business(self):
        """data.json of the dashboard checkout is committed first and keeps the local side; ops/python_path is the box's own."""
        self.put(self.dev, "data.json", "{}\n")
        self.push("data")
        git(self.box, "pull", "-q", "origin", "main")
        self.put(self.box, "data.json", self.NEW)
        self.put(self.dev, "data.json", self.NEW)
        self.push("the same data")
        git(self.box, "fetch", "-q", "origin")
        self.assertEqual(recover.put_back_same(self.box, ("data.json",)), [])
        recover.sync("dashboard", self.box, keep_local=("data.json",))
        self.assertTrue(recover.STEPS[-1]["ok"], recover.STEPS[-1])
        self.assertTrue(self.merged())


if __name__ == "__main__":
    unittest.main()

"""repair_git: an empty loose object in a checkout (dashboard, 2026-12-13) stopped every push until repaired.

A pushed object comes back from GitHub through a full refetch (on a git without --refetch too); a local-only one is
dropped by pointing the branch at origin/main when the only differences are files the box writes itself, which are
committed again at once; a difference in any other file, a fetch that failed, an fsck that did not finish or damage
outside the branch's own commits is left alone. The stash, git's temporary files and a running recover are never
touched, and a failing git step is a FAIL line, not an exception.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import recover  # noqa: E402
import repair_git  # noqa: E402


def sh(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(cwd),
                          capture_output=True, text=True, check=True).stdout.strip()


def blob_path(repo, path_in_tree, rev="HEAD"):
    sha = sh(repo, "rev-parse", f"{rev}:{path_in_tree}")
    return Path(sh(repo, "rev-parse", "--absolute-git-dir")) / "objects" / sha[:2] / sha[2:]


def empty(obj: Path):
    os.chmod(obj, 0o644)
    obj.write_bytes(b"")


class RepairGit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        self.remote = base / "remote.git"
        sh(base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = base / "seed"
        sh(base, "clone", "-q", str(self.remote), str(seed))
        (seed / "data.json").write_text('{"panel_end": "2026-12-09"}\n')
        (seed / "index.html").write_text("<html></html>\n")
        sh(seed, "add", ".")
        sh(seed, "commit", "-q", "-m", "seed")
        sh(seed, "push", "-q", "origin", "HEAD:main")
        self.box = base / "box"
        # --no-local: a local clone hard-links the object files, and emptying one would empty GitHub's copy too
        sh(base, "clone", "-q", "--no-local", "-b", "main", str(self.remote), str(self.box))
        self.patches = [mock.patch.object(recover, "ROOT", base / "research"),
                        mock.patch.object(recover, "ENV", base / "no.env")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_repair(self, name="dashboard"):
        out = StringIO()
        with redirect_stdout(out):
            ok = repair_git.repair(name, self.box, stamp="T")
        return ok, out.getvalue()

    def push(self):
        return subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=str(self.box), capture_output=True,
                              text=True)

    def explode_pack(self):
        """Every object of the clone as a loose file, as on the box (a clone over the wire packs everything)."""
        pack_dir = Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / "pack"
        for pk in list(pack_dir.glob("*.pack")):
            data = pk.read_bytes()
            for f in pack_dir.glob(pk.stem + ".*"):
                f.unlink()
            subprocess.run(["git", "unpack-objects", "-q"], cwd=str(self.box), input=data, check=True)

    def local_data_commit(self, text='{"panel_end": "2026-12-13"}\n'):
        (self.box / "data.json").write_text(text)
        sh(self.box, "commit", "-q", "-am", "recover: data panel_end 2026-12-13")
        return blob_path(self.box, "data.json")

    def test_a_pushed_object_emptied_on_the_box_comes_back(self):
        obj = blob_path(self.box, "data.json")
        if not obj.exists():  # a clone over the wire packs everything: make this blob a loose file, as on the box
            data = subprocess.run(["git", "cat-file", "blob", "HEAD:data.json"], cwd=str(self.box),
                                  capture_output=True, check=True).stdout
            pack = list((Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / "pack").glob("*"))
            for f in pack:
                f.unlink()
            sh(self.box, "fetch", "-q", "origin")  # nothing comes: the refs say we have it
            subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(self.box), input=data, check=True,
                           capture_output=True)
        empty(obj)
        self.assertFalse(repair_git.fsck(self.box)[0])
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertTrue(repair_git.fsck(self.box)[0])
        self.assertTrue((recover.ROOT / "ops" / "git_quarantine" / "dashboard" / "T").exists())
        (self.box / "data.json").write_text('{"panel_end": "2026-12-13"}\n')
        sh(self.box, "commit", "-q", "-am", "new day")
        self.assertEqual(self.push().returncode, 0)

    def test_on_a_git_without_refetch_a_pushed_object_still_comes_back(self):
        # fetch.negotiationAlgorithm=noop fetched nothing (the wanted tip is already local), reported "fetched in
        # full", and the repair went on to a reset that could not help
        self.explode_pack()
        head = sh(self.box, "rev-parse", "HEAD")
        empty(blob_path(self.box, "data.json"))
        git_dir = Path(sh(self.box, "rev-parse", "--absolute-git-dir"))
        (git_dir / "repair-refetch-killed" / "objects").mkdir(parents=True)  # left by a repair killed mid-fetch
        with mock.patch.object(repair_git, "git_version", return_value=(2, 35)):
            ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertTrue(repair_git.fsck(self.box)[0])
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertNotIn("reset:dashboard", out)
        self.assertEqual(list(git_dir.glob("repair-refetch-*")), [])
        self.assertEqual(sh(self.box, "config", "core.fsyncObjectFiles"), "true")

    def test_a_local_only_data_commit_is_dropped_and_the_file_committed_again(self):
        obj = self.local_data_commit()
        old = sh(self.box, "rev-parse", "HEAD")
        empty(obj)  # the new blob was never pushed: GitHub cannot give it back
        self.assertNotEqual(self.push().returncode, 0)
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("reset:dashboard", out)
        self.assertIn(old[:12], out)  # the dropped tip is named, for the two weeks git keeps it
        self.assertEqual((self.box / "data.json").read_text(), '{"panel_end": "2026-12-13"}\n')  # working tree kept
        self.assertEqual(sh(self.box, "rev-parse", "HEAD^"), sh(self.box, "rev-parse", "origin/main"))
        self.assertEqual(sh(self.box, "show", "HEAD:data.json"), '{"panel_end": "2026-12-13"}')
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")
        self.assertEqual(self.push().returncode, 0)

    def test_a_box_file_written_again_since_its_damaged_commit_is_reset_over_too(self):
        # the 2026-12-18 review: the desk rewrites its files each night after they were committed, and git reset --mixed
        # died on the index's copy, the damaged blob ("unable to read"): FAIL, and the pushes went on failing
        obj = self.local_data_commit()
        (self.box / "data.json").write_text('{"panel_end": "2026-12-14"}\n')  # the next run's, not committed yet
        empty(obj)
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertEqual((self.box / "data.json").read_text(), '{"panel_end": "2026-12-14"}\n')  # working tree kept
        self.assertEqual(sh(self.box, "rev-parse", "HEAD^"), sh(self.box, "rev-parse", "origin/main"))
        self.assertEqual(sh(self.box, "show", "HEAD:data.json"), '{"panel_end": "2026-12-14"}')
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")
        self.assertTrue(repair_git.fsck(self.box)[0])
        self.assertEqual(self.push().returncode, 0)

    def stamped_score(self, on_github):
        """An unpushed record commit, then the LS2 score record stamped at HEAD or at origin/main, committed too."""
        (self.box / "results").mkdir()
        (self.box / "results" / "2026-12-17_recover.json").write_text('{"day": "2026-12-17"}\n')
        sh(self.box, "add", "results")
        sh(self.box, "commit", "-q", "-m", "recover: record 2026-12-17")
        stamped = sh(self.box, "rev-parse", "origin/main" if on_github else "HEAD")
        (self.box / "results" / "2026-12-18_ls2_score.json").write_text(json.dumps({"provenance": {"commit": stamped}}))
        sh(self.box, "add", "results")
        sh(self.box, "commit", "-q", "-m", "recover: score")
        empty(blob_path(self.box, "results/2026-12-17_recover.json"))
        return sh(self.box, "rev-parse", "HEAD")

    def test_a_study_record_stamped_on_a_commit_github_lacks_is_not_reset_over(self):
        # the 2026-12-18 review: write_result stamps HEAD, a commit GitHub lacks while pushes fail; the reset dropped
        # it, and the LS2 record, written once, never verified again
        tip = self.stamped_score(on_github=False)
        ok, out = self.run_repair("research")
        self.assertFalse(ok, out)
        self.assertIn("results/2026-12-18_ls2_score.json is stamped with a commit GitHub lacks, which the reset would "
                      "drop: not reset, the owner decides", out)
        self.assertNotIn("reset:research", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), tip)  # nothing dropped

    def test_a_study_record_stamped_on_a_commit_github_has_is_reset_over(self):
        self.stamped_score(on_github=True)
        ok, out = self.run_repair("research")
        self.assertTrue(ok, out)
        self.assertIn("reset:research", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD^"), sh(self.box, "rev-parse", "origin/main"))
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")

    def test_earlier_box_files_of_the_research_checkout_are_committed_again(self):
        # recover commits only today's dated records, so yesterday's, dropped by the reset, would never reach GitHub
        (self.box / "results").mkdir()
        for day in ("2026-12-12", "2026-12-13"):
            (self.box / "results" / f"{day}_recover.json").write_text(f'{{"day": "{day}"}}\n')
            sh(self.box, "add", "results")
            sh(self.box, "commit", "-q", "-m", f"recover: record {day}")
        empty(blob_path(self.box, "results/2026-12-13_recover.json"))
        ok, out = self.run_repair("research")
        self.assertTrue(ok, out)
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")
        self.assertEqual(sorted(sh(self.box, "ls-files", "results").split()),
                         ["results/2026-12-12_recover.json", "results/2026-12-13_recover.json"])
        self.assertEqual(self.push().returncode, 0)

    def test_the_risk_card_record_recover_commits_is_reset_over_too(self):
        # 2026-12-17: recover commits results/<day>_risk_daily.json with its record; box_owned did not list it, so a
        # damaged recovery commit GitHub lacked was left for the owner ("files it does not own") instead of reset
        (self.box / "results").mkdir()
        day = "2026-12-18"
        for name in ("recover", "risk_daily"):
            (self.box / "results" / f"{day}_{name}.json").write_text(f'{{"{name}": "{day}"}}\n')
        sh(self.box, "add", "results")
        sh(self.box, "commit", "-q", "-m", f"recover refresh: recovery record, panel_end {day}")
        empty(blob_path(self.box, f"results/{day}_risk_daily.json"))
        ok, out = self.run_repair("research")
        self.assertTrue(ok, out)
        self.assertIn("reset:research", out)
        self.assertNotIn("does not own", out)
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")
        self.assertEqual(sorted(sh(self.box, "ls-files", "results").split()),
                         [f"results/{day}_recover.json", f"results/{day}_risk_daily.json"])
        self.assertEqual(self.push().returncode, 0)

    def test_an_older_inbox_answer_is_not_committed_over_githubs(self):
        # with the head commit unreadable there is no merge base, so the box's older copy of outbox/<id>.md counts as a
        # change of its own; committed again it would put 'running' back over the answer on GitHub
        answer, seed = "outbox/2026-12-17-01-x.md", self.base / "seed"
        for status in ("running", "done"):
            (seed / "outbox").mkdir(exist_ok=True)
            (seed / answer).write_text(f"status: {status}\n")
            sh(seed, "add", "outbox")
            sh(seed, "commit", "-q", "-m", f"inbox: {status}")
            sh(seed, "push", "-q", "origin", "HEAD:main")
            if status == "running":
                sh(self.box, "pull", "-q", "origin", "main")
        (self.box / "results").mkdir()
        (self.box / "results" / "2026-12-17_recover.json").write_text("{}\n")
        sh(self.box, "add", "results")
        sh(self.box, "commit", "-q", "-m", "recover: record")
        head = sh(self.box, "rev-parse", "HEAD")
        empty(Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / head[:2] / head[2:])
        with mock.patch.object(recover, "ROOT", self.box):
            ok, out = self.run_repair("research")
        self.assertTrue(ok, out)
        self.assertIn("reset:research", out)
        self.assertEqual(sh(self.box, "diff", "--name-only", "origin/main", "HEAD"), "results/2026-12-17_recover.json")
        self.assertEqual((self.box / answer).read_text(), "status: done\n")

    def test_unpushed_work_in_another_file_is_not_reset(self):
        (self.box / "index.html").write_text("<html>work</html>\n")
        (self.box / "data.json").write_text('{"panel_end": "2026-12-13"}\n')
        sh(self.box, "commit", "-q", "-am", "work and data")
        empty(blob_path(self.box, "index.html"))
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("index.html", out)
        self.assertIn("owner decides", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)

    def test_a_new_file_in_an_unpushed_commit_is_work_too(self):
        # origin/main's tree does not list a file only a local commit added, so it was not seen as a difference
        (self.box / "notes.md").write_text("an analysis nobody pushed\n")
        sh(self.box, "add", "notes.md")
        obj = self.local_data_commit()
        empty(obj)
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("notes.md", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertEqual(sh(self.box, "ls-files", "notes.md"), "notes.md")

    def test_an_empty_commit_object_of_an_unpushed_commit(self):
        # main then points at a missing commit: every fetch in the checkout fails ("bad object refs/heads/main"), and
        # reflog expire keeps an entry naming a missing commit unless told --stale-fix
        self.local_data_commit()
        head = sh(self.box, "rev-parse", "HEAD")
        empty(Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / head[:2] / head[2:])
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("OK   fetch:dashboard", out)
        self.assertTrue(repair_git.fsck(self.box)[0])
        self.assertEqual(sh(self.box, "show", "HEAD:data.json"), '{"panel_end": "2026-12-13"}')
        self.assertEqual(self.push().returncode, 0)

    def test_an_empty_commit_object_github_has_comes_back(self):
        self.local_data_commit()
        head = sh(self.box, "rev-parse", "HEAD")
        # pushed to the URL, as push.py does: origin/main does not move until a fetch
        subprocess.run(["git", "push", "-q", str(self.remote), "HEAD:main"], cwd=str(self.box), check=True)
        self.assertNotEqual(sh(self.box, "rev-parse", "origin/main"), head)
        empty(Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / head[:2] / head[2:])
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertNotIn("reset:dashboard", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertEqual(sh(self.box, "rev-parse", "origin/main"), head)

    def github_moves_on(self, text="<html>v2 from a merged pull request</html>\n"):
        seed = self.base / "seed"
        (seed / "index.html").write_text(text)
        sh(seed, "commit", "-q", "-am", "ui")
        sh(seed, "push", "-q", "origin", "HEAD:main")

    def test_a_file_only_github_changed_does_not_block_the_reset(self):
        # a merged pull request the box had not merged read as box work in index.html: the repair refused for good
        self.github_moves_on()
        obj = self.local_data_commit()
        empty(obj)
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD^"), sh(self.box, "rev-parse", "origin/main"))
        self.assertEqual((self.box / "index.html").read_text(), "<html>v2 from a merged pull request</html>\n")
        self.assertEqual((self.box / "data.json").read_text(), '{"panel_end": "2026-12-13"}\n')
        self.assertEqual(sh(self.box, "status", "--porcelain"), "")
        self.assertEqual(self.push().returncode, 0)

    def test_a_box_edit_to_a_file_github_also_changed_is_left_alone(self):
        self.github_moves_on()
        obj = self.local_data_commit()
        (self.box / "index.html").write_text("<html>edited on the box</html>\n")  # uncommitted work
        empty(obj)
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("index.html", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertEqual((self.box / "index.html").read_text(), "<html>edited on the box</html>\n")

    def test_a_detached_head_is_not_touched(self):
        obj = self.local_data_commit()
        sh(self.box, "checkout", "-q", "--detach")
        empty(obj)
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("not touched", out)
        self.assertTrue(obj.exists())

    def test_the_stash_survives_a_reset(self):
        # reflog expire --all emptied refs/stash's reflog, which is the stash list
        for text in ("<html>one</html>\n", "<html>two</html>\n"):
            (self.box / "index.html").write_text(text)
            sh(self.box, "stash", "-q")
        obj = self.local_data_commit()
        empty(obj)
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("reset:dashboard", out)
        self.assertEqual(len(sh(self.box, "stash", "list").splitlines()), 2)

    def test_damage_outside_the_branch_does_not_reset_it(self):
        # a stash whose blob is empty: the branch's own unpushed commit is whole, and a reset would only drop it
        (self.box / "index.html").write_text("<html>stashed</html>\n")
        sh(self.box, "stash", "-q")
        stashed = blob_path(self.box, "index.html", rev="stash@{0}")
        self.local_data_commit()
        empty(stashed)
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertNotIn("reset:dashboard", out)

    def obj(self, sha):
        return Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects" / sha[:2] / sha[2:]

    def live_snapshot(self, text, repo=None):
        """What the live daemon does every 5 minutes: a blob, a one-file tree and an orphan commit no ref names.
        (commit, tree, blob) ids."""
        repo = repo or self.box
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(repo), input=text,
                              capture_output=True, text=True, check=True).stdout.strip()
        tree = subprocess.run(["git", "mktree"], cwd=str(repo), input=f"100644 blob {blob}\tlive.json\n",
                              capture_output=True, text=True, check=True).stdout.strip()
        return sh(repo, "commit-tree", tree, "-m", "live"), tree, blob

    def github_live_moves_on(self):
        other = self.base / "other"
        sh(self.base, "clone", "-q", "--no-local", str(self.remote), str(other))
        newer = self.live_snapshot('{"as_of": "new"}\n', other)[0]
        sh(other, "push", "-q", "--force", "origin", f"{newer}:refs/heads/live")
        return newer

    def assert_left_alone(self, ok, out, *shas):
        self.assertFalse(ok)
        self.assertIn("owner decides", out)
        self.assertNotIn("remotes:dashboard", out)
        for sha in shas:
            self.assertTrue(self.obj(sha).exists(), f"{sha} was moved")

    def test_an_unreachable_live_snapshot_needs_only_the_quarantine(self):
        # fsck ignores a missing object nothing reaches: with the empty blob moved aside it is clean, and the tree and
        # the commit that name the blob stay where they are
        self.explode_pack()
        commit, tree, blob = self.live_snapshot('{"as_of": "2026-12-13T07:55:00Z"}\n')
        empty(self.obj(blob))
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertNotIn("reset:dashboard", out)
        self.assertNotIn("remotes:dashboard", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertTrue(self.obj(tree).exists() and self.obj(commit).exists())
        self.assertEqual(self.push().returncode, 0)

    def test_a_cached_remote_ref_to_a_damaged_snapshot_is_fetched_again(self):
        # the live branch on GitHub moved on; the box's refs/remotes/origin/live still names the damaged snapshot
        commit, tree, blob = self.live_snapshot('{"as_of": "old"}\n')
        sh(self.box, "push", "-q", "--force", "origin", f"{commit}:refs/heads/live")  # records origin/live
        newer = self.github_live_moves_on()
        self.explode_pack()
        empty(self.obj(blob))
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("remotes:dashboard", out)
        self.assertEqual(sh(self.box, "rev-parse", "refs/remotes/origin/live"), newer)
        self.assertTrue(repair_git.fsck(self.box)[0])

    def test_a_cached_remote_ref_whose_own_tip_commit_is_emptied_is_fetched_again(self):
        # --ignore-missing skipped the missing tip: the ref read as whole and fsck went on failing on "invalid sha1
        # pointer". Whether GitHub moved on or still has that snapshot, the ref comes back whole
        for moved_on in (True, False):
            with self.subTest(moved_on=moved_on):
                self.tearDown()
                self.setUp()
                commit = self.live_snapshot('{"as_of": "old"}\n')[0]
                sh(self.box, "push", "-q", "--force", "origin", f"{commit}:refs/heads/live")
                want = self.github_live_moves_on() if moved_on else commit
                self.explode_pack()
                empty(self.obj(commit))
                ok, out = self.run_repair()
                self.assertTrue(ok, out)
                self.assertIn("dropped the cached refs/remotes/origin/live", out)
                self.assertEqual(sh(self.box, "rev-parse", "refs/remotes/origin/live"), want)
                self.assertTrue(repair_git.fsck(self.box)[0])

    def test_a_cached_reflog_naming_a_damaged_snapshot_is_expired_and_the_ref_kept(self):
        old = self.live_snapshot('{"as_of": "1"}\n')
        sh(self.box, "push", "-q", "--force", "origin", f"{old[0]}:refs/heads/live")
        new = self.live_snapshot('{"as_of": "2"}\n')[0]
        sh(self.box, "push", "-q", "--force", "origin", f"{new}:refs/heads/live")
        self.explode_pack()
        empty(self.obj(old[2]))
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("expired the reflog of refs/remotes/origin/live", out)
        self.assertEqual(sh(self.box, "rev-parse", "refs/remotes/origin/live"), new)

    def test_a_sha256_checkout_is_repaired_too(self):
        # the refetch's scratch repository was always sha1: "mismatched algorithms", and no sha256 checkout got past
        # step 2. Its ids are 64 characters, in the reflog files and in rev-list's "?" lines alike
        remote, seed, box = (self.base / n for n in ("remote256.git", "seed256", "box256"))
        try:
            sh(self.base, "init", "-q", "--bare", "-b", "main", "--object-format=sha256", str(remote))
            sh(self.base, "clone", "-q", str(remote), str(seed))
            (seed / "data.json").write_text("{}\n")
            sh(seed, "add", ".")
            sh(seed, "commit", "-q", "-m", "seed")
            sh(seed, "push", "-q", "origin", "HEAD:main")
            sh(self.base, "clone", "-q", "--no-local", "-b", "main", str(remote), str(box))
        except subprocess.CalledProcessError:
            self.skipTest("this git cannot host a sha256 repository")
        self.box = box
        commit, tree, blob = self.live_snapshot('{"as_of": "old"}\n')
        sh(box, "push", "-q", "--force", "origin", f"{commit}:refs/heads/live")
        self.explode_pack()
        empty(self.obj(commit))
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertEqual(len(commit), 64)
        self.assertEqual(sh(box, "rev-parse", "refs/remotes/origin/live"), commit)

    def test_a_local_live_branch_is_named_and_left_alone(self):
        # the snapshots held by a local branch are work: nothing deleted or moved, whichever object was emptied
        for part in ("blob", "commit"):
            with self.subTest(emptied=part):
                self.tearDown()
                self.setUp()
                commit, tree, blob = self.live_snapshot('{"as_of": "old"}\n')
                sh(self.box, "update-ref", "refs/heads/live", commit)
                self.explode_pack()
                empty(self.obj(blob if part == "blob" else commit))
                ok, out = self.run_repair()
                self.assert_left_alone(ok, out, tree, *([commit] if part == "blob" else [blob]))
                self.assertIn("refs/heads/live", out.splitlines()[-1].split(". fsck:")[0])
                self.assertEqual(sh(self.box, "rev-parse", "refs/heads/live"), commit)

    def test_recovers_record_keeps_the_holder(self):
        # the box had three empty snapshot objects: the quarantine line ate recover's 400 characters before the name
        commit = None
        blobs = []
        for i in range(3):
            commit, tree, blob = self.live_snapshot(f'{{"as_of": "{i}"}}\n')
            blobs.append(blob)
        sh(self.box, "update-ref", "refs/heads/live", commit)
        self.explode_pack()
        for blob in blobs:
            empty(self.obj(blob))
        recover.STEPS.clear()
        try:
            with mock.patch.object(recover, "DASH", self.box), redirect_stdout(StringIO()):
                recover.check_git(repair=True)
            row = next(r for r in recover.STEPS if r["step"] == "git:dashboard")
        finally:
            recover.STEPS.clear()
        self.assertFalse(row["ok"])
        self.assertIn("refs/heads/live", row["detail"])

    def test_a_missing_commit_in_heads_reflog_is_named(self):
        # git log -g skips a reflog entry whose commit is missing: the damage read as none
        self.local_data_commit()
        amended = sh(self.box, "rev-parse", "HEAD")
        sh(self.box, "commit", "-q", "--amend", "-m", "amended")
        self.explode_pack()
        empty(self.obj(amended))
        logs = self.box / ".git" / "logs"
        entries = [(logs / f).read_text() for f in ("HEAD", "refs/heads/main")]  # git 2.39 cannot show them now
        ok, out = self.run_repair()
        self.assert_left_alone(ok, out)
        self.assertIn("HEAD", out.splitlines()[-1].split(". fsck:")[0])
        self.assertEqual([(logs / f).read_text() for f in ("HEAD", "refs/heads/main")], entries)

    def test_refs_outside_githubs_cache_are_named_not_deleted(self):
        # a filter-branch backup, another remote's ref, a worktree's detached HEAD: none is origin's cache
        commit, tree, blob = self.live_snapshot('{"as_of": "kept"}\n')
        sh(self.box, "update-ref", "refs/original/refs/heads/main", commit)
        sh(self.box, "update-ref", "refs/remotes/backup/live", commit)
        sh(self.box, "worktree", "add", "-q", "--detach", str(self.base / "wt"), commit)
        self.explode_pack()
        empty(self.obj(blob))
        ok, out = self.run_repair()
        self.assert_left_alone(ok, out, tree, commit)
        for holder in ("refs/original/refs/heads/main", "refs/remotes/backup/live", "worktrees/wt/HEAD"):
            self.assertIn(holder, out)
        self.assertEqual(sh(self.box, "rev-parse", "refs/remotes/backup/live"), commit)

    def test_a_replaced_commits_own_tree_is_never_moved(self):
        # rev-list follows a replace ref, fsck does not: the replaced commit's tree read as unreachable and was moved
        (self.box / "index.html").write_text("<html>c1</html>\n")
        sh(self.box, "commit", "-q", "-am", "c1")
        c1, c1_tree, c1_blob = (sh(self.box, "rev-parse", r) for r in ("HEAD", "HEAD^{tree}", "HEAD:index.html"))
        (self.box / "index.html").write_text("<html>c2</html>\n")
        sh(self.box, "commit", "-q", "-am", "c2")
        sh(self.box, "replace", c1, sh(self.box, "commit-tree", "HEAD~2^{tree}", "-p", "HEAD~2", "-m", "graft"))
        self.explode_pack()
        empty(self.obj(c1_blob))
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertTrue(self.obj(c1_tree).exists() and self.obj(c1).exists())
        self.assertIn("refs/heads/main", out)

    def test_damage_in_the_stash_is_named_and_left_alone(self):
        (self.box / "index.html").write_text("<html>stashed</html>\n")
        sh(self.box, "stash", "-q")
        stashed = blob_path(self.box, "index.html", rev="stash@{0}")
        empty(stashed)
        ok, out = self.run_repair()
        self.assert_left_alone(ok, out)
        self.assertIn("refs/stash", out)
        self.assertEqual(len(sh(self.box, "stash", "list").splitlines()), 1)

    def test_a_failed_fetch_resets_nothing(self):
        obj = self.local_data_commit()
        empty(obj)
        head = sh(self.box, "rev-parse", "HEAD")
        self.remote.rename(self.base / "remote.gone")  # GitHub out of reach: origin/main is whatever was fetched last
        ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("FAIL fetch:dashboard", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertNotIn("reset:dashboard", out)

    def test_an_fsck_that_does_not_finish_is_not_damage(self):
        self.local_data_commit()  # unpushed and whole
        head = sh(self.box, "rev-parse", "HEAD")
        real = subprocess.run

        def slow_fsck(cmd, *a, **kw):
            if "fsck" in cmd:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 900)
            return real(cmd, *a, **kw)

        with mock.patch.object(repair_git.subprocess, "run", side_effect=slow_fsck):
            ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("timed out", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertNotIn("reset:dashboard", out)

    def test_a_failing_git_step_is_a_fail_line_not_an_exception(self):
        obj = self.local_data_commit()
        empty(obj)
        real = recover.git

        def stuck_fetch(repo, *args, **kw):
            if "fetch" in args:
                raise subprocess.TimeoutExpired(["git", "fetch"], kw.get("timeout", 300))
            return real(repo, *args, **kw)

        with mock.patch.object(recover, "git", side_effect=stuck_fetch):
            ok, out = self.run_repair()
        self.assertFalse(ok)
        self.assertIn("FAIL", out)
        self.assertIn("TimeoutExpired", out)

    def test_a_truncated_loose_object_is_found_by_fsck_and_comes_back(self):
        self.explode_pack()
        obj = blob_path(self.box, "index.html")
        data = obj.read_bytes()
        os.chmod(obj, 0o644)
        obj.write_bytes(data[: len(data) // 2])  # not empty: only fsck's output names it
        self.assertEqual(repair_git.empty_objects(self.box), [])
        self.assertEqual([p.name for p in repair_git.fsck(self.box)[1]], [obj.name])
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertEqual(sh(self.box, "cat-file", "-p", "HEAD:index.html"), "<html></html>")

    def test_a_good_object_named_in_a_corrupt_line_is_not_moved(self):
        self.explode_pack()
        obj = blob_path(self.box, "data.json")
        sha = obj.parent.name + obj.name
        real = subprocess.run

        def fsck_naming_it(cmd, *a, **kw):
            if "fsck" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", f"error: {sha}: object corrupt or missing: "
                                                   f".git/objects/{sha[:2]}/{sha[2:]}\n")
            return real(cmd, *a, **kw)

        with mock.patch.object(repair_git.subprocess, "run", side_effect=fsck_naming_it):
            self.assertEqual(repair_git.fsck(self.box)[1], [])
        self.assertTrue(repair_git.loose_ok(obj))

    def test_a_git_temp_file_is_not_an_empty_object(self):
        # git writes an object to objects/xx/tmp_obj_* and renames it: the live daemon does so every 5 minutes, and
        # a killed git leaves one behind. Neither is a damaged object, and moving one away breaks the running write.
        objects = Path(sh(self.box, "rev-parse", "--absolute-git-dir")) / "objects"
        tmp = objects / "ab" / "tmp_obj_Xq81zP"
        tmp.parent.mkdir(exist_ok=True)
        tmp.write_bytes(b"")
        self.assertEqual(repair_git.empty_objects(self.box), [])
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("nothing to repair", out)
        self.assertTrue(tmp.exists())

    def test_a_linked_worktree_finds_the_shared_object_store(self):
        wt = self.base / "wt"
        sh(self.box, "worktree", "add", "-q", "-b", "side", str(wt))
        (wt / "side.txt").write_text("side\n")
        sh(wt, "add", "side.txt")
        sh(wt, "commit", "-q", "-m", "side")
        sha = sh(wt, "rev-parse", "HEAD:side.txt")
        obj = self.box / ".git" / "objects" / sha[:2] / sha[2:]
        empty(obj)
        self.assertEqual([p.resolve() for p in repair_git.empty_objects(wt)], [obj.resolve()])

    def test_a_hand_repair_waits_for_a_running_recover(self):
        obj = self.local_data_commit()
        empty(obj)
        held = recover.take_lock()
        self.assertIsNotNone(held)
        try:
            out = StringIO()
            with mock.patch.object(repair_git, "checkouts", return_value=[("dashboard", self.box)]), \
                    redirect_stdout(out):
                code = repair_git.main(["--repair"])
        finally:
            held.close()
        self.assertNotEqual(code, 0)
        self.assertIn("recover.lock", out.getvalue())
        self.assertTrue(obj.exists())  # untouched

    def test_a_clean_checkout_is_left_as_it_is(self):
        head = sh(self.box, "rev-parse", "HEAD")
        ok, out = self.run_repair()
        self.assertTrue(ok, out)
        self.assertIn("nothing to repair", out)
        self.assertEqual(sh(self.box, "rev-parse", "HEAD"), head)
        self.assertEqual(sh(self.box, "config", "core.fsync"), "committed")

    def test_check_reports_an_empty_object_without_changing_anything(self):
        (self.box / "data.json").write_text('{"x": 1}\n')
        sh(self.box, "commit", "-q", "-am", "x")
        obj = blob_path(self.box, "data.json")
        empty(obj)
        out = StringIO()
        with redirect_stdout(out):
            ok = repair_git.check("dashboard", self.box)
        self.assertFalse(ok)
        self.assertIn("1 empty loose object", out.getvalue())
        self.assertTrue(obj.exists())


class BoxOwnedCoversWhatRecoverCommits(unittest.TestCase):
    def test_every_research_file_recover_commits_is_box_owned(self):
        # the two lists drifted once (results/*_risk_daily.json, 2026-12-17): a file recover commits that box_owned
        # does not list turns a repairable damaged recovery commit into "the owner decides"
        for path in recover.research_files("2026-12-18"):
            self.assertTrue(repair_git.owned(path, repair_git.box_owned("research")), path)


if __name__ == "__main__":
    unittest.main()

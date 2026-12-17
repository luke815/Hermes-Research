"""The GitHub inbox (2026-12-17): the owner's merge of a pull request that adds inbox/<id>.md is the instruction; the
box runs it and puts outbox/<id>.md on main. scripts/inbox_run.py, inbox_gate.py, outbox_write.py, inbox_lib.py,
inbox_commands.py and github_signature.py.

Every repository here is temporary: a bare origin, a checkout that stands for the box and one that stands for GitHub.
GitHub's merges are signed with a throwaway RSA key made for the test run, put in place of GitHub's. Nothing leaves
this machine: no network, no Telegram, no vendor. The worker of a run is a real second process, as on the box.
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import box_report  # noqa: E402
import github_signature  # noqa: E402
import inbox_commands  # noqa: E402
import inbox_gate  # noqa: E402
import inbox_lib as lib  # noqa: E402
import inbox_run  # noqa: E402
import outbox_write  # noqa: E402
import recover  # noqa: E402
import repair_git  # noqa: E402

SHELLS = ["sh"] + [s for s in ("dash", "bash") if shutil.which(s)]
FAKE_KEY = "kq7Zr2LmX9vTgB4wYc8sNd1HfJ6pQe3U"  # stands for a vendor key in the test's .env


# ---------------------------------------------------------------- a throwaway signing key
def prime(bits, rnd):
    while True:
        n = rnd.getrandbits(bits) | (3 << (bits - 2)) | 1
        if any(n % p == 0 for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) or n % 65537 == 1:
            continue
        d, s = n - 1, 0
        while d % 2 == 0:
            d, s = d // 2, s + 1
        for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29):
            x = pow(a, d, n)
            if x in (1, n - 1):
                continue
            for _ in range(s - 1):
                x = x * x % n
                if x == n - 1:
                    break
            else:
                break
        else:
            return n


_rnd = random.Random(20261217)
_p, _q = prime(512, _rnd), prime(512, _rnd)
N, D = _p * _q, pow(65537, -1, (_p - 1) * (_q - 1))
KEY_ID = "00112233445566AA"
TEST_KEYS = {KEY_ID: (N, 65537)}


def sign(payload: bytes, key_id=KEY_ID) -> bytes:
    """An armored OpenPGP v4 RSA/SHA-256 signature, the shape GitHub's have."""
    hashed = bytes([4, 0, 1, 8]) + (6).to_bytes(2, "big") + bytes([5, 2]) + int(1797521864).to_bytes(4, "big")
    digest = hashlib.sha256(payload + hashed + b"\x04\xff" + len(hashed).to_bytes(4, "big")).digest()
    size = (N.bit_length() + 7) // 8
    info = github_signature.SHA256_PREFIX + digest
    value = pow(int.from_bytes(b"\x00\x01" + b"\xff" * (size - 3 - len(info)) + b"\x00" + info, "big"), D, N)
    loose = bytes([9, 16]) + bytes.fromhex(key_id)
    number = value.to_bytes((value.bit_length() + 7) // 8, "big")
    body = hashed + len(loose).to_bytes(2, "big") + loose + digest[:2] + value.bit_length().to_bytes(2, "big") + number
    length = bytes([len(body)]) if len(body) < 192 else bytes([((len(body) - 192) >> 8) + 192, (len(body) - 192) & 255])
    text = base64.b64encode(bytes([0xC2]) + length + body).decode()
    return ("-----BEGIN PGP SIGNATURE-----\n\n" + "\n".join(text[i:i + 64] for i in range(0, len(text), 64))
            + "\n=abcd\n-----END PGP SIGNATURE-----\n").encode()


def git(repo, *args, data=None, check=True):
    p = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo), input=data,
                       capture_output=True, check=check)
    return p.stdout.decode(errors="replace").strip()


def item_text(item_id, mode="run", body="```run\ngit status --short\n```", created=None, expires=None, title="A test",
              **over):
    t = datetime.now(timezone.utc)
    head = {"id": item_id, "mode": mode, "created": created or (t - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%MZ"),
            "expires": expires or (t + timedelta(days=2)).strftime("%Y-%m-%dT%H:%MZ"), "title": title, **over}
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in head.items() if v is not None) + "---\n" + body + "\n"


def run_item(item_id, *commands, **kw):
    return item_text(item_id, body="```run\n" + "\n".join(commands) + "\n```", **kw)


class Box(unittest.TestCase):
    """origin.git (GitHub's repository), hub (where GitHub's merges and the Mac's pushes are made) and box (the
    checkout recover.ROOT points at)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.origin, self.hub, self.box = base / "origin.git", base / "hub", base / "box"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "init", "-q", "-b", "main", str(self.hub))
        git(self.hub, "remote", "add", "origin", str(self.origin))
        files = {"scripts/py": f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n",
                 "scripts/hello.py": "import sys\nprint('hello', *sys.argv[1:])\n",
                 "scripts/fails.py": "import sys\nprint('about to fail')\nsys.exit(3)\n",
                 "regime_tester/factors.py": "A = 1\nB = 2\n",
                 ".gitignore": "ops/inbox_state/\nops/locks/\nops/logs/\n",
                 "inbox/README.md": "how it works\n", "inbox/examples/2026-12-17-99-example.md": "not an item\n",
                 "ops/note.txt": "one\ntwo\nthree\n"}
        self.commit(self.hub, files, "start")
        git(self.hub, "push", "-q", "origin", "main")
        git(base, "clone", "-q", str(self.origin), str(self.box))
        (base / ".env").write_text(f"LAEVITAS_API_KEY={FAKE_KEY}\nGITHUB_TOKEN=\n")
        (base / "home").mkdir()
        self.patches = [mock.patch.object(recover, "ROOT", self.box), mock.patch.object(recover, "ENV", base / ".env"),
                        mock.patch.object(recover, "DATA_ROOT", base),
                        mock.patch.object(box_report, "DATA_ROOT", base),
                        mock.patch.object(github_signature, "KEYS", TEST_KEYS),
                        mock.patch.object(inbox_run, "WAIT", 25),
                        mock.patch.dict(os.environ, {"HERMES_ROOT": str(self.box), "HERMES_ENV": str(base / ".env"),
                                                     "HERMES_DATA_ROOT": str(base), "HOME": str(base / "home"),
                                                     "GIT_CONFIG_NOSYSTEM": "1"})]
        for p in self.patches:
            p.start()
        self.prs = 20

    def tearDown(self):
        for d in lib.claims(open_only=False):  # a worker still at work would write into a folder that is going away
            until = time.monotonic() + 20
            while inbox_run.worker_alive(d) and time.monotonic() < until:
                time.sleep(0.1)
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    # ---- making history
    def commit(self, repo, files, message, *args):
        for path, text in files.items():
            full = repo / path
            if text is None:
                git(repo, "rm", "-q", "--", path)
                continue
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(text)
            git(repo, "add", "-f", "--", path)
        git(repo, "commit", "-q", "--allow-empty", "-m", message, *args)
        return git(repo, "rev-parse", "HEAD")

    def hub_to_main(self):
        git(self.hub, "fetch", "-q", "origin", "main")
        git(self.hub, "checkout", "-q", "-B", "main", "origin/main")

    def signed(self, tree, parents, message, mail="noreply@github.com", key=KEY_ID, signature=True):
        payload = (f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
                   + f"author Owner <owner@example.invalid> 1797521864 +0000\ncommitter GitHub <{mail}> 1797521864 +0000\n"
                   + f"\n{message}").encode()
        raw = payload
        if signature:
            head, _, rest = payload.partition(b"\n\n")
            armor = sign(payload, key).rstrip(b"\n").replace(b"\n", b"\n ")
            raw = head + b"\ngpgsig " + armor + b"\n\n" + rest
        return git(self.hub, "hash-object", "-t", "commit", "-w", "--stdin", data=raw)

    def merge_pr(self, files, message=None, squash=False, opened=True, **kw):
        """What GitHub's merge button does to origin/main: the files come on a branch, the merge is GitHub's, and
        refs/pull/<n>/head names the branch's last commit (opened=False: there never was a pull request)."""
        self.prs += 1
        self.hub_to_main()
        base = git(self.hub, "rev-parse", "HEAD")
        git(self.hub, "checkout", "-q", "-b", f"pr{self.prs}")
        head = self.commit(self.hub, files, "the change")
        tree = git(self.hub, "rev-parse", f"{head}^{{tree}}")
        message = message or f"Merge pull request #{self.prs} from owner/pr{self.prs}\n\nthe change"
        merge = self.signed(tree, [base] if squash else [base, head], message, **kw)
        git(self.hub, "push", "-q", "origin", f"{merge}:refs/heads/main")
        if opened:
            git(self.hub, "push", "-q", "origin", f"{head}:refs/pull/{self.prs}/head")
        return merge

    def push_direct(self, repo, files, message="a direct push", *args):
        if repo == self.hub:
            self.hub_to_main()
        c = self.commit(repo, files, message, *args)
        git(repo, "push", "-q", "origin", "HEAD:main")
        return c

    # ---- looking
    def one_pass(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = inbox_run.main([])
        self.assertEqual(code, 0, out.getvalue())
        lines = out.getvalue().splitlines()
        self.assertTrue(all(ln.startswith("POST ") for ln in lines), lines)
        return [ln[5:] for ln in lines]

    def on_main(self, path):
        p = subprocess.run(["git", "show", f"main:{path}"], cwd=str(self.origin), capture_output=True, text=True)
        return p.stdout if p.returncode == 0 else None

    def tip(self):
        return git(self.origin, "rev-parse", "main")


class Signatures(unittest.TestCase):
    def test_this_repositorys_pull_request_merges_carry_githubs_signature(self):
        # the key on file against real merges, so a wrong digit in it fails here and not on the box
        p = subprocess.run(["git", "log", "-3", "--merges", "--committer=noreply@github.com", "--format=%H"], cwd=ROOT,
                           capture_output=True, text=True)
        found = p.stdout.split()
        if p.returncode or not found:
            self.skipTest("no GitHub merge in this checkout's history")
        for c in found:
            raw = subprocess.run(["git", "cat-file", "commit", c], cwd=ROOT, capture_output=True, check=True).stdout
            self.assertEqual(github_signature.verify(raw), (True, "signed by GitHub, key B5690EEEBB952194"))
            self.assertFalse(github_signature.verify(raw.replace(b"\n\n", b"\n\nx", 1) if b"\n\n" in raw else raw + b"x")[0])
            self.assertFalse(github_signature.verify(raw + b"x")[0])

    def test_what_is_refused(self):
        payload = b"tree 0\nauthor a <a@a> 1 +0000\ncommitter GitHub <noreply@github.com> 1 +0000\n\nhello\n"

        def with_sig(sig):
            return payload.replace(b"\n\n", b"\ngpgsig " + sig.rstrip(b"\n").replace(b"\n", b"\n ") + b"\n\n", 1)
        good = with_sig(sign(payload))
        self.assertTrue(github_signature.verify(good, TEST_KEYS)[0])
        self.assertIn("not GitHub's key on file", github_signature.verify(good)[1])
        self.assertIn("not signed", github_signature.verify(payload, TEST_KEYS)[1])
        self.assertIn("does not match", github_signature.verify(good.replace(b"hello", b"hellO"), TEST_KEYS)[1])
        self.assertIn("FFFFFFFFFFFFFFFF", github_signature.verify(with_sig(sign(payload, "F" * 16)), TEST_KEYS)[1])
        for junk in (b"-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----", b"-----BEGIN PGP SIGNATURE-----",
                     b"-----BEGIN PGP SIGNATURE-----\n\n!!!!\n-----END PGP SIGNATURE-----",
                     b"-----BEGIN PGP SIGNATURE-----\n\nwsFc\n-----END PGP SIGNATURE-----"):
            self.assertFalse(github_signature.verify(with_sig(junk), TEST_KEYS)[0], junk)


class Trust(Box):
    ID = "2026-12-17-05-trust"

    def judged(self, files=None):
        tip = self.tip()
        git(self.box, "fetch", "-q", "origin", "main")
        items, _, _ = lib.scan(tip)
        return lib.judge(tip, self.ID, items.get(self.ID), lib.main_line(tip))

    def test_a_pull_request_merged_on_github_is_ready(self):
        merge = self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)})
        what, why, item = self.judged()
        self.assertEqual((what, why, item["merge"], item["pr"]), ("ready", "", merge, self.prs))

    def test_a_direct_push_by_the_box_is_refused_whatever_name_it_carries(self):
        self.push_direct(self.box, {f"inbox/{self.ID}.md": item_text(self.ID)})
        what, why, item = self.judged()
        self.assertEqual((what, item), ("refused", {}))
        self.assertIn("a direct push (not signed, so GitHub did not make it)", why)

    def test_githubs_name_without_its_signature_is_refused(self):
        # the committer line is text: any git writes it
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, signature=False)
        self.assertIn("it carries GitHub's name, but not signed", self.judged()[1])

    def test_another_key_is_refused(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, key="F" * 16)
        self.assertIn("which is not GitHub's key on file", self.judged()[1])

    def test_a_squash_merge_is_refused_and_says_what_to_do(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, squash=True)
        self.assertIn("Merge with 'Create a merge commit'", self.judged()[1])

    def test_a_merge_that_names_no_pull_request_is_refused(self):
        # GitHub's merge API signs such a merge for anyone with write access
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, message="Merge branch 'x' into main")
        self.assertIn("names no pull request", self.judged()[1])

    def test_a_message_that_only_claims_a_pull_request_is_refused(self):
        # a branch merged through GitHub's merge API with the caller's own message: signed by GitHub, approved by nobody
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, opened=False)
        self.assertIn(f"says it is pull request {self.prs}, but that is not what it brought", self.judged()[1])
        git(self.origin, "update-ref", f"refs/pull/{self.prs}/head", "main~1")  # it exists, with another content
        self.assertEqual(self.judged()[0], "refused")

    def test_a_branch_named_like_the_pull_requests_ref_does_not_stand_in_for_it(self):
        # git ls-remote lists every ref that ENDS in the name asked for; a branch x/refs/pull/<n>/head can be pushed by
        # anyone who may write, and is listed before the real one
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)}, opened=False)
        self.assertEqual(self.judged()[0], "refused")
        head = git(self.origin, "rev-parse", "main^2")
        git(self.box, "push", "-q", "origin", f"{head}:refs/heads/x/refs/pull/{self.prs}/head")
        self.assertIn(f"refs/heads/x/refs/pull/{self.prs}/head",
                      git(self.box, "ls-remote", "origin", f"refs/pull/{self.prs}/head"))  # the trap is there
        what, why, _ = self.judged()
        self.assertEqual(what, "refused")
        self.assertIn("that is not what it brought", why)
        self.assertIn("refused", self.one_pass()[0])

    def test_a_branch_that_sorts_before_the_real_ref_does_not_hide_it(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)})
        git(self.box, "push", "-q", "origin", f"HEAD:refs/heads/a/refs/pull/{self.prs}/head")
        git(self.box, "push", "-q", "origin", "HEAD:refs/heads/a/refs/heads/main")
        self.assertEqual(self.judged()[0], "ready")
        tip = self.tip()
        self.assertEqual(lib.github_tip(), (tip, ""))
        git(self.box, "push", "-q", "origin", "HEAD:refs/tags/main")  # plain 'main' is this tag now, not the branch
        git(self.box, "update-ref", lib.TRACKING, "HEAD")
        with lib.git_lock(1):
            self.assertEqual(lib.fetch(), "")
        self.assertEqual(lib.known_tip(), tip)

    def test_when_github_cannot_be_asked_the_item_waits(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)})
        with mock.patch.object(lib, "pull_request_head", return_value=("", "timed out")):
            self.assertEqual(self.judged()[0], "wait")
            self.assertEqual(self.one_pass(), [])
        self.assertIn("done", self.one_pass()[0])

    def test_an_edited_item_is_refused(self):
        path = f"inbox/{self.ID}.md"
        self.merge_pr({path: item_text(self.ID)})
        for change in ("by the box", "by a second pull request"):
            with self.subTest(change):
                text = item_text(self.ID, title=change)
                if change == "by the box":
                    git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
                    self.push_direct(self.box, {path: text})
                else:
                    self.merge_pr({path: text})
                self.assertIn("changed after it first came to main", self.judged()[1])

    def test_an_item_taken_away_and_put_back_is_refused(self):
        path, text = f"inbox/{self.ID}.md", item_text(self.ID)
        self.merge_pr({path: text})
        self.merge_pr({path: None})
        self.merge_pr({path: text})
        self.assertIn("changed after it first came to main", self.judged()[1])

    def test_the_boxs_own_merge_of_main_does_not_hide_the_pull_request(self):
        # the box was behind: it merges origin/main into its commit and pushes, and the pull request's merge is then
        # on the second parent (ec05497 did this on 2026-12-17)
        self.commit(self.box, {"results/x.json": "{}\n"}, "the box's record")
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)})
        git(self.box, "fetch", "-q", "origin", "main")
        git(self.box, "merge", "-q", "--no-edit", "origin/main")
        git(self.box, "push", "-q", "origin", "HEAD:main")
        first_parents = git(self.box, "log", "--first-parent", "--format=%s", "HEAD")
        self.assertNotIn("Merge pull request", first_parents)
        self.assertEqual(self.judged()[0], "ready")

    def test_a_branch_the_box_merged_itself_is_refused(self):
        self.hub_to_main()
        git(self.hub, "checkout", "-q", "-b", "claude/x")
        self.commit(self.hub, {f"inbox/{self.ID}.md": item_text(self.ID)}, "an item nobody approved")
        git(self.hub, "push", "-q", "origin", "claude/x")
        git(self.box, "fetch", "-q", "origin")
        git(self.box, "merge", "-q", "--no-ff", "-m", "Merge pull request #99 from owner/claude/x", "origin/claude/x")
        git(self.box, "push", "-q", "origin", "HEAD:main")
        self.assertIn("a direct push", self.judged()[1])

    def test_history_inside_a_pull_request_does_not_count(self):
        # the item was rewritten twice on its branch before the merge: main only ever saw one version
        self.hub_to_main()
        base = git(self.hub, "rev-parse", "HEAD")
        git(self.hub, "checkout", "-q", "-b", "many")
        for title in ("draft", "second draft", "final"):
            head = self.commit(self.hub, {f"inbox/{self.ID}.md": item_text(self.ID, title=title)}, title)
        merge = self.signed(git(self.hub, "rev-parse", f"{head}^{{tree}}"), [base, head],
                            "Merge pull request #40 from owner/many")
        git(self.hub, "push", "-q", "origin", f"{merge}:refs/heads/main")
        git(self.origin, "update-ref", "refs/pull/40/head", head)
        what, _, item = self.judged()
        self.assertEqual((what, item["pr"], item["title"]), ("ready", 40, "final"))

    def test_a_replace_ref_cannot_show_another_history(self):
        fake = self.push_direct(self.box, {f"inbox/{self.ID}.md": item_text(self.ID)})
        self.hub_to_main()
        parent = git(self.hub, "rev-parse", f"{fake}^")
        good = self.signed(git(self.hub, "rev-parse", f"{fake}^{{tree}}"), [parent, fake], "Merge pull request #7 from o/x")
        git(self.hub, "push", "-q", "origin", f"{good}:refs/heads/other")
        git(self.box, "fetch", "-q", "origin")
        git(self.box, "replace", fake, good)
        self.assertEqual(self.judged()[0], "refused")


class Format(unittest.TestCase):
    ID = "2026-12-17-01-x"

    def bad(self, text, words):
        with self.assertRaises(lib.BadItem) as caught:
            lib.parse(self.ID, text.encode() if isinstance(text, str) else text)
        self.assertIn(words, str(caught.exception))

    def test_a_good_item(self):
        got = lib.parse(self.ID, run_item(self.ID, "# a comment", "", "git status --short", "tail -5 ops/x.log").encode())
        self.assertEqual(got["commands"], ["git status --short", "tail -5 ops/x.log"])
        ask = lib.parse(self.ID, item_text(self.ID, mode="ask", body="Why?\n\n```run\nnot commands here\n```").encode())
        self.assertEqual((ask["commands"], ask["body"][:4]), ([], "Why?"))

    def test_bad_items_say_where(self):
        self.bad("no header\n", "must start with a header")
        self.bad("---\nid: x\n", "must start with a header")
        self.bad(item_text(self.ID, expires=None, title="t").replace("expires", "expire"), "header line")
        self.bad(item_text(self.ID, title=None), "lacks title")
        self.bad(item_text("2026-12-17-02-y"), "its file name says")
        self.bad(item_text(self.ID, mode="sudo"), "mode must be")
        self.bad(item_text(self.ID, created="yesterday"), "UTC time")
        self.bad(item_text(self.ID, created="2026-12-17T00:00Z", expires="2026-12-16T00:00Z"), "after created")
        self.bad(item_text(self.ID, created="2026-12-17T00:00Z", expires="2027-02-17T00:00Z"), "at most 30 days")
        self.bad(item_text(self.ID, title="t", extra="1"), "header line")
        self.bad(item_text(self.ID).replace("mode: run", "mode: run\nmode: ask"), "header line")
        self.bad(item_text(self.ID, body="just text"), "exactly one closed block")
        self.bad(item_text(self.ID, body="```run\ngit status\n"), "exactly one closed block")
        self.bad(item_text(self.ID, body="```run\na\n```\n```run\nb\n```"), "exactly one closed block")
        self.bad(run_item(self.ID, "# nothing"), "1 to 20")
        self.bad(run_item(self.ID, *["git status"] * 21), "1 to 20")
        self.bad(item_text(self.ID, mode="ask", body=""), "needs a text")
        self.bad(b"---\n\xff\xfe\n---\n", "UTF-8")
        self.bad("x" * 40_000, "over 32 KB")

    def test_a_date_at_the_end_of_time_is_no_crash(self):
        got = lib.parse(self.ID, item_text(self.ID, created="9999-12-20T00:00Z", expires="9999-12-31T00:00Z").encode())
        self.assertGreater(got["created_at"], time.time())
        self.bad(item_text(self.ID, created="0001-01-01T00:00Z", expires="9999-12-31T00:00Z"), "at most 30 days")


class Commands(Box):
    def refused(self, line, words=""):
        with self.assertRaises(inbox_commands.Refused, msg=line) as caught:
            inbox_commands.check(line)
        self.assertIn(words, str(caught.exception), line)

    def test_what_may_run(self):
        for line, kind in (
                ("sh scripts/py scripts/hello.py --date 2026-12-16 --out results/x.json -1.5 a=b", "script"),
                ("git status --short --untracked-files=no -- scripts regime_tester", "read"),
                ("git diff HEAD -- regime_tester/factors.py", "read"), ("git diff --stat HEAD~1..HEAD -- '*.py'", "read"),
                ("git log -5 --format='%h %ci | %s' --since='2 days ago' origin/main", "read"),
                ("git log -n 3 --oneline", "read"), ("git show HEAD:regime_tester/factors.py", "read"),
                ("git show --stat 3c417b3", "read"), ("cat regime_tester/factors.py", "read"),
                ("tail -n 20 ops/note.txt", "read"), ("tail -n +2 ops/note.txt", "read"), ("head -5 ops/note.txt", "read"),
                ("grep -n -A 3 'a|b$' ops/note.txt", "read"), ("ls -la ops", "read"), ("wc -l ops/note.txt", "read"),
                ("cat scripts/../scripts/py", None), (f"cat {self.box}/ops/note.txt", "read"),
                ("hermes --version", "hermes"), ("hermes cron list", "hermes"), ("hermes plugins list", "hermes")):
            if kind is None:
                self.refused(line, "..")
            else:
                self.assertEqual(inbox_commands.check(line)[0], kind, line)

    def test_shell_syntax_is_refused(self):
        for line in ("git status | head", "git status|head", "git log > /tmp/x", "git log>x", "cat ops/note.txt 2>&1",
                     "git status; ls", "git status && ls", "git status &", "cat < ops/note.txt", "cat <(ls)", "(ls)",
                     "cat $(ls)", "cat `ls`", "cat $HOME/x", "cat ${HOME}", "git log \x1b[31m", "cat 'ops/note.txt",
                     "FOO=1 git status", "ls ops​", ""):
            self.refused(line)
        self.refused("cat ops/*.txt", "wildcard")

    def test_other_programs_are_refused(self):
        for line in ("bash -c ls", "sh -c ls", "sh scripts/install_cron_scripts.sh", "sh scripts/py -c 'print(1)'",
                     "python3 scripts/hello.py", "rm -rf ops", "curl https://example.invalid", "env", "printenv", "find . -delete",
                     "sed -i s/a/b/ ops/note.txt", "git", "/bin/cat ops/note.txt", "../x", "hermes gateway restart",
                     "hermes cron remove 1", "hermes cron run 1", "hermes config show", "hermes --version x", "hermes"):
            self.refused(line)

    def test_paths_outside_and_secret_files_are_refused(self):
        (self.box / "ops" / "link").symlink_to("/etc")
        (self.box / "ops" / "api_keys.json").write_text("{}")
        for line in ("cat /etc/passwd", "cat ../.env", "cat ops/../../x", "cat ~/x", "cat ops/link/passwd", "cat .env", "ls .git",
                     "cat .git/config", "grep x dashboard/.git/config", "cat ops/api_keys.json", "tail ops/server.pem",
                     "cat ops/.env.local", "cat ops/prod.env", "head ops/credentials.json", "cat id_rsa", "ls /opt/data", "ls ..",
                     "cat /proc/self/environ", "git diff -- /etc/passwd /etc/hosts", "git diff /etc/passwd /etc/hosts",
                     "git show HEAD:../x", "git show HEAD:.env", "git diff -- ../x", "git diff -- ':(top)x'", "git log -- .env",
                     "cat ops", "cat", "grep x", "sh scripts/py scripts/hello.py /etc/passwd",
                     "sh scripts/py scripts/hello.py --out=/opt/data/.env", "sh scripts/py scripts/hello.py --env .env",
                     "sh scripts/py scripts/hello.py a:../../x", "sh scripts/py scripts/hello.py ~/x",
                     "sh scripts/py scripts/hello.py https://example.invalid/x",
                     # a second -- is grep's pattern, so the word after it is a file and not the pattern
                     "grep -v -- -- /etc/passwd ops/note.txt", "grep -v -- -- ../.env ops/note.txt",
                     "grep -v -- -- .git/config ops/note.txt", "grep -- -- ops/link/passwd ops/note.txt",
                     "grep -m 5 -- -- /etc/passwd ops/note.txt", "grep x -- -- /etc/passwd", "grep -- --", "cat -- -- /etc/passwd",
                     "head -- /etc/passwd", "ls -- /etc"):
            self.refused(line)
        for line in ("grep -v -- -- ops/note.txt", "grep -- -n ops/note.txt", "grep -n -- two ops/note.txt", "cat -- ops/note.txt"):
            self.assertEqual(inbox_commands.check(line)[0], "read", line)
        self.assertEqual(inbox_commands.check("cat .gitignore")[0], "read")

    def test_git_options_that_write_or_run_something_are_refused(self):
        for line in ("git -c core.pager=x log", "git -C dashboard log", "git --exec-path=x status", "git -p log", "git --git-dir=x log",
                     "git diff --output=x", "git diff --output x", "git log --output=x", "git diff --ext-diff", "git log --textconv",
                     "git diff --no-index a b", "git diff -Oops/note.txt", "git log --show-signature", "git log --format=%G?",
                     "git log '--pretty=format:%h %GS'", "git log '--format=%+GS'", "git log '--format=%-GK'", "git diff --submodule=diff", "git log --exec=x", "git show --ext",
                     "git commit -m x", "git push", "git fetch", "git checkout .", "git stash", "git branch -D x", "git gc",
                     "git config -l", "git log -L1,2:x", "git status -v", "git grep -O x", "git diff -", "git log -n x",
                     "git log --encoding=x", "git diff --stdin"):
            self.refused(line)

    def test_git_never_runs_a_program_its_configuration_names(self):
        # a pager, an external diff, a textconv, an fsmonitor, a hook and an alias, all set in the box's own config
        trap = self.box / "ops" / "trap.sh"
        trap.write_text(f"#!/bin/sh\ntouch '{self.box}/ops/sprung'\ncat \"$@\" 2>/dev/null\n")
        trap.chmod(0o755)
        (self.box / ".git" / "info").mkdir(exist_ok=True)
        (self.box / ".git" / "info" / "attributes").write_text("*.py diff=trap\n")
        for name in ("core.pager", "diff.external", "diff.trap.textconv", "diff.trap.command", "core.fsmonitor",
                     "gpg.program", "pager.log"):
            git(self.box, "config", name, str(trap))
        git(self.box, "config", "alias.status", f"!{trap}")
        git(self.box, "config", "log.showSignature", "true")
        (self.box / "regime_tester" / "factors.py").write_text("A = 1\nB = 3\n")
        out = self.box / "ops" / "out"
        for line in ("git status --short", "git diff HEAD", "git log -p -2", "git show HEAD"):
            kind, argv = inbox_commands.check(line)
            r = inbox_commands.run(kind, argv, out)
            self.assertEqual(r["exit"], 0, (line, out.read_text()))
            self.assertFalse((self.box / "ops" / "sprung").exists(), line)
            if line == "git diff HEAD":
                self.assertIn("-B = 2\n+B = 3\n", out.read_text())

    def test_a_script_must_be_heads_copy(self):
        self.refused("sh scripts/py scripts/nope.py", "not a file in this checkout")
        (self.box / "scripts" / "new.py").write_text("print(1)\n")
        self.refused("sh scripts/py scripts/new.py", "not committed on the box")
        (self.box / "scripts" / "hello.py").write_text("print('changed')\n")
        self.refused("sh scripts/py scripts/hello.py", "differs from its committed copy")
        git(self.box, "update-index", "--assume-unchanged", "scripts/hello.py")  # git status says clean now
        self.assertEqual(git(self.box, "status", "--porcelain", "-uno"), "")
        self.refused("sh scripts/py scripts/hello.py", "differs from its committed copy")
        git(self.box, "checkout", "HEAD", "--", "scripts/fails.py")
        (self.box / "scripts" / "py").write_text("#!/bin/sh\necho other\n")
        self.refused("sh scripts/py scripts/fails.py", "scripts/py differs")

    def test_scripts_that_would_open_the_list_are_barred(self):
        for line in ("procmgr.py start x -- rm -rf ops", "procmgr.py register x -- ls", "procmgr.py stop live", "procmgr.py",
                     "procmgr.py restart", "procmgr.py restart a b", "procmgr.py disable live why", "inbox_run.py", "inbox_gate.py",
                     "outbox_write.py x", "claim.py take A1 --owner x"):
            self.refused("sh scripts/py scripts/" + line)

    def test_a_command_past_its_time_or_output_is_stopped(self):
        out = self.box / "ops" / "out"
        self.commit(self.box, {"scripts/slow.py": "import time, subprocess, sys\nprint('begun', flush=True)\n"
                                                  "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                                                  "time.sleep(60)\n",
                               "scripts/loud.py": "while True:\n    print('x' * 1000)\n"}, "two scripts")
        kind, argv = inbox_commands.check("sh scripts/py scripts/slow.py")
        with mock.patch.object(inbox_commands, "SCRIPT_TIMEOUT", 1):
            r = inbox_commands.run(kind, argv, out)
        self.assertEqual((r["exit"], r["why"], out.read_text()), (None, "stopped after 1 s", "begun\n"))
        self.assertLess(r["seconds"], 15)
        kind, argv = inbox_commands.check("sh scripts/py scripts/loud.py")
        with mock.patch.object(inbox_commands, "RAW_LIMIT", 1 << 20):
            r = inbox_commands.run(kind, argv, out)
        self.assertEqual((r["exit"], r["why"]), (None, "stopped: it printed more than 1 MB"))


class Passes(Box):
    ID = "2026-12-17-02-go"

    def test_an_idle_pass_prints_nothing_and_takes_no_git_lock(self):
        self.assertEqual(self.one_pass(), [])  # the first one fetches nothing either: the checkout is current
        with mock.patch.object(lib, "git_lock", side_effect=AssertionError("idle passes take no lock")), \
                mock.patch.object(lib, "scan", side_effect=AssertionError("and look at nothing")):
            self.assertEqual(self.one_pass(), [])

    def test_a_merged_item_is_run_once_and_answered(self):
        merge = self.merge_pr({f"inbox/{self.ID}.md": run_item(
            self.ID, "sh scripts/py scripts/hello.py there", "sh scripts/py scripts/fails.py", "cat /etc/passwd",
            "tail -n 1 ops/note.txt", title="Say hello")})
        self.assertEqual(self.one_pass(), [f"inbox {self.ID}: partly, 2 ok, 1 failed, 1 refused; "
                                           f"answer in outbox/{self.ID}.md"])
        text = self.on_main(f"outbox/{self.ID}.md")
        for part in ("status: partly\n", "commands: 2 ok, 1 failed, 1 refused\n", "# Say hello\n", "hello there\n",
                     f"approved: pull request {self.prs}, merged on GitHub in {merge[:10]}", "## 1. ok (exit 0,",
                     "## 2. failed (exit 3,", "about to fail\n", "## 3. refused, not run: ", "## 4. ok", "three\n",
                     "may run 60 minutes", "120,000"):
            self.assertIn(part, text)
        self.assertNotIn("root:", text)
        subjects = git(self.origin, "log", "--first-parent", "-2", "--format=%s%x7c%an", "main").splitlines()
        self.assertEqual(subjects, [f"inbox {self.ID}: partly|Hermes", f"inbox {self.ID}: started|Hermes"])
        changed = git(self.origin, "diff", "--name-only", merge, "main").splitlines()
        self.assertEqual(changed, [f"outbox/{self.ID}.md"])
        tip = self.tip()
        for _ in range(2):
            self.assertEqual(self.one_pass(), [])
        self.assertEqual(self.tip(), tip)  # nothing more: not run again, not posted again
        self.assertEqual(git(self.box, "rev-parse", "HEAD"), tip)  # and the box is not left behind by its own answer
        self.assertEqual(git(self.box, "status", "--porcelain"), "")

    def test_examples_and_the_readme_are_never_items(self):
        self.merge_pr({"inbox/examples/2026-12-17-03-other.md": run_item("2026-12-17-03-other", "git status"),
                       "inbox/README.md": "new words\n"})
        self.assertEqual(self.one_pass(), [])
        self.assertEqual(lib.claims(open_only=False), [])

    def test_a_bad_name_is_said_once(self):
        self.merge_pr({"inbox/Do This.md": "x\n"})
        self.assertIn("'Do This.md' is not an item", self.one_pass()[0])
        self.assertEqual(self.one_pass(), [])

    def test_refused_and_expired_items_are_answered_not_run(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/hello.py", created="2026-12-01T00:00Z",
                                                       expires="2026-12-02T00:00Z")})
        self.assertEqual(self.one_pass(), [f"inbox {self.ID}: expired: it expired 2026-12-02T00:00Z and was not started; "
                                           f"answer in outbox/{self.ID}.md"])
        self.assertIn("status: expired\n", self.on_main(f"outbox/{self.ID}.md"))
        other = "2026-12-17-03-forged"
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
        self.push_direct(self.box, {f"inbox/{other}.md": run_item(other, "git status", title="please run me")})
        lines = self.one_pass()
        self.assertEqual(len(lines), 1)
        self.assertIn(f"inbox {other}: refused: it came to main in", lines[0])
        text = self.on_main(f"outbox/{other}.md")
        self.assertIn("mode: unknown\nstatus: refused\n", text)
        self.assertNotIn("please run me", text)  # nothing of an unapproved file is repeated
        self.assertEqual(self.one_pass(), [])

    def test_an_item_edited_after_it_ran_is_not_run_again_and_that_is_said(self):
        path, said = f"inbox/{self.ID}.md", f"inbox {self.ID}: its file was changed after the item was taken"
        self.merge_pr({path: run_item(self.ID, "sh scripts/py scripts/hello.py one")})
        self.one_pass()
        for words in ("two", "three"):
            self.merge_pr({path: run_item(self.ID, f"sh scripts/py scripts/hello.py {words}")})
            lines = self.one_pass()
            self.assertEqual((len(lines), lines[0][:len(said)]), (1, said))
            self.assertEqual(self.one_pass(), [])  # each change once
        self.assertIn("hello one", self.on_main(f"outbox/{self.ID}.md"))

    def test_a_refused_item_that_is_corrected_is_said_to_be_used_up(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID, mode="sudo")})
        self.assertIn("refused: mode must be", self.one_pass()[0])
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID)})
        self.assertIn("its file was changed after the item was taken", self.one_pass()[0])
        self.assertIn("status: refused\n", self.on_main(f"outbox/{self.ID}.md"))

    def test_one_item_that_breaks_does_not_stop_the_others(self):
        first = "2026-12-17-01-far"
        self.merge_pr({f"inbox/{first}.md": run_item(first, "git status", created="9999-12-20T00:00Z", expires="9999-12-31T00:00Z"),
                       f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
        lines = self.one_pass()
        self.assertEqual([ln.split(";")[0] for ln in lines],
                         [f"inbox {first}: refused: created is in the future (9999-12-20T00:00Z)",
                          f"inbox {self.ID}: done, 1 ok, 0 failed, 0 refused"])

    def test_an_error_while_judging_one_item_uses_nothing_up(self):
        # not the file's fault (git, the disk): the item is left for the next pass, the others go on, the error is said
        first, real = "2026-12-17-01-odd", lib.judge
        self.merge_pr({f"inbox/{first}.md": run_item(first, "git status"), f"inbox/{self.ID}.md": run_item(self.ID, "git status")})

        def broken(tip, item_id, raw, line):
            if item_id == first:
                raise RuntimeError(f"git cat-file: {FAKE_KEY}")
            return real(tip, item_id, raw, line)
        out = io.StringIO()
        with mock.patch.object(lib, "judge", side_effect=broken), contextlib.redirect_stdout(out):
            self.assertEqual(inbox_run.main([]), 1)
        lines = out.getvalue().splitlines()
        self.assertIn(f"POST inbox {self.ID}: done", lines[0])
        self.assertEqual(lines[1:], [f"inbox {first}: RuntimeError: git cat-file: ***"])
        self.assertIn(f"inbox {first}: done", self.one_pass()[0])

    def test_a_file_the_parser_chokes_on_is_refused(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
        with mock.patch.object(lib, "parse", side_effect=OverflowError("date value out of range")):
            self.assertIn("refused: it cannot be read (OverflowError: date value out of range)", self.one_pass()[0])

    def test_two_items_run_one_after_the_other(self):
        second = "2026-12-17-03-next"
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/hello.py 1"),
                       f"inbox/{second}.md": run_item(second, "sh scripts/py scripts/hello.py 2")})
        self.assertIn(self.ID, self.one_pass()[0])
        self.assertIsNone(self.on_main(f"outbox/{second}.md"))
        self.assertIn(f"inbox {second}: done", self.one_pass()[0])

    def test_a_long_job_says_started_then_done_and_belongs_to_nobody(self):
        self.merge_pr({"scripts/long.py": "import os, time\nprint('parent of my shell', os.getppid())\nopen('ops/go', 'w').close()\n"
                                          "while not os.path.exists('ops/stop'): time.sleep(0.1)\nprint('finished')\n",
                       f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/long.py")})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")  # recover.py brings the script in on the box
        with mock.patch.object(inbox_run, "WAIT", 1):
            self.assertEqual(self.one_pass(), [f"inbox {self.ID}: started, 1 command(s); a line follows when it ends"])
            self.assertIn("status: running\n", self.on_main(f"outbox/{self.ID}.md"))
            d = lib.state_dir() / self.ID
            self.assertTrue(inbox_run.worker_alive(d))
            self.assertEqual(self.one_pass(), [])  # still running: not interrupted, not started twice, not said twice
            worker = self.worker_and_children()[0]
            self.assertEqual(dict(self.processes())[worker], 1, "the worker must have no parent a timeout kills it by")
            (self.box / "ops" / "stop").touch()
            until = time.monotonic() + 20
            while inbox_run.worker_alive(d) and time.monotonic() < until:
                time.sleep(0.1)
            self.assertEqual(self.one_pass(), [f"inbox {self.ID}: done, 1 ok, 0 failed, 0 refused; "
                                               f"answer in outbox/{self.ID}.md"])
        self.assertIn("finished", self.on_main(f"outbox/{self.ID}.md"))

    def processes(self):
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
        return [tuple(map(int, ln.split())) for ln in out.splitlines()]

    def worker_and_children(self):
        """The worker of this test's item and all it started, by process id: the id is read from the progress file in
        this test's own folder, so a process that only has a similar name is never touched."""
        pid = int(lib.read_json(lib.state_dir() / self.ID / "progress.json")["pid"])
        found, rows = [pid], self.processes()
        for parent in found:
            found += [p for p, pp in rows if pp == parent]
        return found

    def test_a_daemon_a_command_starts_does_not_keep_the_item_open(self):
        # recover.py restarts the daemons; one that inherited the worker's lock would leave the item 'running' for ever
        self.merge_pr({"scripts/daemon.py": "import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; "
                                            "time.sleep(8)'], start_new_session=True, close_fds=False)\nprint('started')\n",
                       f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/daemon.py")})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
        began = time.monotonic()
        self.assertIn("done, 1 ok", self.one_pass()[0])
        self.assertLess(time.monotonic() - began, 7)
        self.assertFalse(inbox_run.worker_alive(lib.state_dir() / self.ID))

    def test_a_killed_job_is_interrupted_and_never_run_again(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/hello.py one",
                                                       "sh scripts/py scripts/sleep.py", "sh scripts/py scripts/hello.py two"),
                       "scripts/sleep.py": "import time\nprint('asleep', flush=True)\ntime.sleep(60)\n"})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
        d = lib.state_dir() / self.ID
        with mock.patch.object(inbox_run, "WAIT", 1):
            self.one_pass()
            until = time.monotonic() + 20
            while lib.read_json(d / "progress.json").get("current") != 1 and time.monotonic() < until:
                time.sleep(0.1)
            for pid in self.worker_and_children():
                with contextlib.suppress(OSError):
                    os.kill(pid, 9)  # what a restart of the box does
            until = time.monotonic() + 10
            while inbox_run.worker_alive(d) and time.monotonic() < until:
                time.sleep(0.1)
            lines = self.one_pass()
        self.assertEqual(lines, [f"inbox {self.ID}: interrupted after 1 of 3 commands: its process is gone (killed, or the "
                                 f"box restarted); not run again; answer in outbox/{self.ID}.md"])
        text = self.on_main(f"outbox/{self.ID}.md")
        for part in ("status: interrupted\n", "Command 2 had started and may have done part", "hello one", "## 2. not finished",
                     "## 3. not finished"):
            self.assertIn(part, text)
        self.assertEqual(self.one_pass(), [])

    def test_a_command_whose_worker_was_killed_is_waited_for(self):
        second = "2026-12-17-03-next"
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/sleep.py"),
                       f"inbox/{second}.md": run_item(second, "sh scripts/py scripts/hello.py two"),
                       "scripts/sleep.py": "import os, time\nend = time.time() + 60\nwhile time.time() < end and not "
                                           "os.path.exists('ops/stop'): time.sleep(0.1)\n"})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
        d = lib.state_dir() / self.ID
        with mock.patch.object(inbox_run, "WAIT", 1):
            self.assertIn("started, 1 command(s)", self.one_pass()[0])
            until = time.monotonic() + 20
            while len(self.worker_and_children()) < 2 and time.monotonic() < until:
                time.sleep(0.1)
            worker, command = self.worker_and_children()[:2]
            os.kill(worker, 9)
            until = time.monotonic() + 10
            while inbox_run.worker_alive(d) and time.monotonic() < until:
                time.sleep(0.1)
            self.assertEqual(self.one_pass(), [])  # not interrupted, and the next item is not started beside it
            self.assertEqual((lib.final(d), lib.taken(lib.state_dir() / second)), ({}, False))
            progress = lib.read_json(d / "progress.json")
            self.assertEqual(progress["command"], command)
            with mock.patch.object(inbox_run.time, "time", return_value=progress["until"] + 1):
                self.assertFalse(inbox_run.command_alive(d))  # its time is up: not waited for any longer
            (self.box / "ops" / "stop").touch()
            until = time.monotonic() + 20
            while inbox_run.command_alive(d) and time.monotonic() < until:
                time.sleep(0.1)
        lines = self.one_pass()
        self.assertEqual([ln.split(":")[0] for ln in lines], [f"inbox {self.ID}", f"inbox {second}"])
        self.assertIn("interrupted after 0 of 1 commands: its process is gone", lines[0])
        self.assertIn("done, 1 ok", lines[1])

    def test_a_box_restart_is_seen_by_its_boot_id(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
        git(self.box, "fetch", "-q", "origin", "main")
        with mock.patch.object(lib, "boot_id", return_value="boot-1"):
            d = lib.claim(self.ID, {"mode": "run", "commands": ["git status"]})
            lib.begin(d)
        with mock.patch.object(lib, "boot_id", return_value="boot-2"):
            self.assertIn("interrupted after 0 of 1 commands: the box restarted", self.one_pass()[0])
        self.assertIsNone(lib.claim(self.ID, {}))
        with self.assertRaises(FileExistsError):
            lib.begin(d)
        self.assertIn("No command was cut off", (d / "final.md").read_text())

    def counted(self):
        """An item whose command leaves a mark each time it runs."""
        self.merge_pr({"scripts/mark.py": "open('ops/marks', 'a').write('x')\n",
                       f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/mark.py")})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")

    def marks(self):
        f = self.box / "ops" / "marks"
        return len(f.read_text()) if f.exists() else 0

    def test_nothing_starts_before_its_claim_is_on_github(self):
        self.counted()
        held = recover.take_lock()  # main is fetched already, so the item is seen while a recover is at work
        quick = mock.patch.object(lib, "git_lock", side_effect=lambda wait, real=lib.git_lock: real(0))
        with quick:
            for _ in range(2):
                self.assertEqual(self.one_pass(), [])
            self.assertEqual((self.marks(), self.on_main(f"outbox/{self.ID}.md")), (0, None))
            seen = lib.state_dir() / "seen.json"
            state = json.loads(seen.read_text())
            seen.write_text(json.dumps({**state, "waiting": {self.ID: time.time() - 1900}}))
            self.assertEqual(self.one_pass(), [f"inbox {self.ID}: not started yet, its claim cannot be put on GitHub (a recover "
                                               "is running); each pass tries again"])
            self.assertEqual(self.one_pass(), [])
        held.close()
        shutil.rmtree(lib.state_dir())  # and with the box's record gone before the start, nothing is lost either
        self.assertIn("done, 1 ok", self.one_pass()[0])
        self.assertEqual(self.marks(), 1)
        shutil.rmtree(lib.state_dir())
        self.assertEqual(self.one_pass(), [])
        self.assertEqual(self.marks(), 1)

    def test_cut_off_before_the_start_it_is_taken_again(self):
        for stage in ("folder", "claim", "pushed"):
            with self.subTest(stage):
                self.ID = f"2026-12-17-02-{stage}"
                self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
                if stage == "folder":
                    (lib.state_dir() / self.ID).mkdir(parents=True)
                else:
                    d = lib.claim(self.ID, {"mode": "run", "commands": ["git status"]})
                if stage == "pushed":
                    with lib.git_lock(1):
                        self.assertEqual(lib.publish_claim(d), "")
                self.assertNotIn(self.ID, [c.name for c in lib.claims()])
                self.assertIn(f"inbox {self.ID}: done, 1 ok", self.one_pass()[0])

    def test_a_lost_item_stays_lost_when_the_box_goes_down_while_that_is_noted(self):
        self.counted()
        d = lib.claim(self.ID, {"mode": "run", "commands": ["x"]})
        with lib.git_lock(1):
            self.assertEqual(lib.publish_claim(d), "")
        shutil.rmtree(lib.state_dir())  # it may have run: the box cannot know
        lib.claim(self.ID, {})  # what close_unstarted does first, and then the box went down
        self.assertIn("interrupted: GitHub says this item was started", self.one_pass()[0])
        self.assertEqual(self.marks(), 0)

    def test_a_box_that_lost_its_state_does_not_run_an_item_again(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/hello.py")})
        self.one_pass()
        shutil.rmtree(lib.state_dir())
        self.assertEqual(self.one_pass(), [])  # the answer is on main
        self.merge_pr({f"outbox/{self.ID}.md": None})
        self.assertEqual(self.one_pass(), [])  # even once it is taken away: it was there
        other = "2026-12-17-03-cut"
        self.merge_pr({f"inbox/{other}.md": run_item(other, "sh scripts/py scripts/hello.py")})
        git(self.box, "fetch", "-q", "origin", "main")
        d = lib.claim(other, {"mode": "run", "commands": ["x"]})
        with lib.git_lock(1):
            self.assertEqual(lib.publish_claim(d), "")
        shutil.rmtree(lib.state_dir())  # the disk went while it ran
        self.assertIn(f"inbox {other}: interrupted: GitHub says this item was started", self.one_pass()[0])

    def test_an_item_whose_outbox_file_was_there_first_is_said_not_to_run(self):
        path, said = f"inbox/{self.ID}.md", [f"inbox {self.ID}: not run: outbox/{self.ID}.md was on GitHub before this box "
                                             "took the item. Open a new item with a new id"]
        self.merge_pr({path: run_item(self.ID, "git status"), f"outbox/{self.ID}.md": "expected: a clean tree\n"})
        self.assertEqual(self.one_pass(), said)  # the box's first pass
        self.assertEqual(self.one_pass(), [])  # once
        second = "2026-12-17-03-next"
        self.merge_pr({f"inbox/{second}.md": run_item(second, "git status"),
                       f"outbox/{second}.md": "---\nstatus: done\n---\n"})
        self.assertEqual(self.one_pass(), [said[0].replace(self.ID, second)])
        self.assertEqual(self.one_pass(), [])
        self.assertEqual(lib.claims(open_only=False), [])

    def test_overlapping_passes(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
        held = lib.try_lock(lib.lock_path("inbox.lock"))
        self.assertEqual(self.one_pass(), [])
        self.assertEqual(lib.claims(open_only=False), [])
        held.close()
        self.assertIn("done", self.one_pass()[0])

    def test_nothing_is_fetched_or_pushed_while_a_recover_runs(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "git status")})
        held, before = recover.take_lock(), self.tip()
        with mock.patch.object(lib, "git_lock", side_effect=lambda wait, real=lib.git_lock: real(0)):
            self.assertEqual(self.one_pass(), [])
        self.assertEqual((self.tip(), lib.known_tip() == before), (before, False))
        held.close()
        self.assertIn("done", self.one_pass()[0])

    def test_github_away_is_said_after_half_an_hour_once(self):
        with mock.patch.object(lib, "github_tip", return_value=("", "could not resolve host")):
            self.assertEqual(self.one_pass(), [])
            seen = lib.state_dir() / "seen.json"
            seen.write_text(json.dumps({**json.loads(seen.read_text()), "down_since": time.time() - 1900}))
            self.assertIn("GitHub does not answer since 31 minutes", self.one_pass()[0])
            self.assertEqual(self.one_pass(), [])
        self.assertEqual(self.one_pass(), [])
        self.assertNotIn("down_since", json.loads(seen.read_text()))

    def test_a_failed_pass_is_one_masked_line(self):
        out = io.StringIO()
        with mock.patch.object(inbox_run, "one_pass", side_effect=RuntimeError(f"bad {FAKE_KEY}\nmore")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(inbox_run.main([]), 1)
        self.assertEqual(out.getvalue(), "RuntimeError: bad *** more\n")


class Publishing(Box):
    ID = "2026-12-17-04-push"
    PATH = f"outbox/{ID}.md"

    def publish(self, files=None, **kw):
        with lib.git_lock(1) as had:
            self.assertTrue(had)
            return lib.publish(files or {self.PATH: "answer\n"}, "inbox: test", **kw)

    def test_only_outbox_files_and_nothing_of_the_boxs_own(self):
        for path in ("scripts/hello.py", "inbox/2026-12-17-04-push.md", "outbox/../scripts/hello.py", "outbox/x.sh", "outbox/note.md"):
            self.assertFalse(self.publish({path: "x"})[0], path)
        # a commit not pushed yet, a staged file and an edit: none of them goes along, none of them is lost
        mine = self.commit(self.box, {"results/mine.json": "{}\n"}, "not pushed")
        (self.box / "scripts" / "hello.py").write_text("edited\n")
        (self.box / "staged.txt").write_text("staged\n")
        git(self.box, "add", "staged.txt")
        before = self.tip()
        ok, _ = self.publish()
        self.assertTrue(ok)
        self.assertEqual(git(self.origin, "diff", "--name-only", before, "main"), self.PATH)
        self.assertIn("staged.txt", git(self.box, "diff", "--cached", "--name-only"))
        self.assertEqual((self.box / "scripts" / "hello.py").read_text(), "edited\n")
        git(self.box, "merge-base", "--is-ancestor", mine, "HEAD")

    def test_main_moving_under_the_push_is_retried(self):
        real, moves = lib.git, []

        def racing(*args, **kw):
            if args[0] == "push" and len(moves) < 2:
                moves.append(self.push_direct(self.hub, {f"results/{len(moves)}.json": "{}\n"}, "someone else"))
            return real(*args, **kw)
        with mock.patch.object(lib, "git", side_effect=racing):
            ok, commit = self.publish()
        self.assertTrue(ok, commit)
        self.assertEqual(self.on_main(self.PATH), "answer\n")
        for c in moves:  # nobody's commit was pushed over
            git(self.origin, "merge-base", "--is-ancestor", c, "main")

    def test_a_push_refused_for_another_reason_is_reported(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho 'no pushes today' >&2\nexit 1\n")
        hook.chmod(0o755)
        ok, why = self.publish()
        self.assertFalse(ok)
        self.assertIn("push refused", why)
        hook.unlink()
        self.assertTrue(self.publish()[0])
        tip = self.tip()
        self.assertEqual(self.publish(), (True, tip[:10]))  # there already: no second commit

    def test_an_answer_that_could_not_be_pushed_goes_with_a_later_pass(self):
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/hello.py")})
        hook = self.origin / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nread old new ref\ngit log -1 --format=%s \"$new\" | grep -q started\n")  # the claim passes
        hook.chmod(0o755)
        self.assertEqual(self.one_pass(), [])  # it ran; nothing is said before ten minutes have gone
        self.assertIn("status: running\n", self.on_main(self.PATH))
        hook.unlink()
        self.assertIn("done, 1 ok", self.one_pass()[0])
        self.assertIn("hello", self.on_main(self.PATH))

    def test_the_boxs_main_follows_only_over_inbox_and_outbox_files(self):
        self.assertTrue(self.publish()[0])
        self.assertEqual(git(self.box, "rev-parse", "HEAD"), self.tip())
        self.merge_pr({"scripts/hello.py": "print('new code')\n"})  # code: recover.py's to merge, it restarts the daemons
        self.assertTrue(self.publish({"outbox/2026-12-17-05-b.md": "b\n"})[0])
        self.assertNotIn("new code", (self.box / "scripts" / "hello.py").read_text())
        self.assertEqual(git(self.box, "rev-list", "--count", "HEAD..origin/main"), "3")

    def test_the_outbox_is_box_owned(self):
        self.assertTrue(repair_git.owned(self.PATH, repair_git.box_owned("research")))
        for path in ("outbox/README.md", "inbox/2026-12-17-04-push.md"):  # an approved item is the owner's, not the box's
            self.assertFalse(repair_git.owned(path, repair_git.box_owned("research")), path)

    def test_the_box_state_is_not_committed(self):
        for path in ("ops/inbox_state/x/claim.json", "ops/inbox_last_post", "ops/locks/inbox_git.lock"):
            self.assertEqual(subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode, 0, path)


class SharedLock(Box):
    """A recover or a puller slot that meets the inbox's few seconds on recover.lock waits; one that meets a recover
    does what it did before."""

    def hold_for(self, seconds):
        import threading
        ready = threading.Event()

        def hold():
            with lib.git_lock(5):
                ready.set()
                time.sleep(seconds)
        t = threading.Thread(target=hold)
        t.start()
        ready.wait(5)
        return t

    def test_recover_waits_out_the_inbox(self):
        t = self.hold_for(1.5)
        got = recover.take_lock()  # no wait asked for: a daily refresh started by cron
        t.join()
        self.assertIsNotNone(got)
        with lib.git_lock(0) as had:
            self.assertFalse(had)
        began = time.monotonic()
        self.assertIsNone(recover.take_lock())  # a real recover: refused at once, as before
        self.assertLess(time.monotonic() - began, 1)
        got.close()

    def test_recover_does_not_wait_for_ever(self):
        t = self.hold_for(3)
        with mock.patch.object(recover, "INBOX_HOLD", 1):
            self.assertIsNone(recover.take_lock())
        t.join()

    def hanging_github(self):
        """origin on a port of this machine that accepts and never answers."""
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(16)
        self.addCleanup(s.close)
        git(self.box, "remote", "set-url", "origin", f"git://127.0.0.1:{s.getsockname()[1]}/x")

    def test_a_github_that_hangs_does_not_keep_the_lock(self):
        # both wait 60 seconds for the inbox (the scheduler's figure is in recover_running)
        self.assertLess(lib.NET_TIMEOUT + 10, min(recover.INBOX_HOLD, 60))
        self.assertGreater(lib.PAUSE, 1)  # they look once a second
        lib.load_mask()
        for n in (1, 2, 3):  # three answers that are not on GitHub yet
            d = lib.claim(f"2026-12-17-1{n}-old", {"mode": "run", "commands": []})
            lib.begin(d)
            lib.finish(d, "done", {}, "x", "done")
        self.hanging_github()
        calls, real = [], lib.git

        def counting(*args, **kw):
            if kw.get("auth"):
                calls.append(args[0])
            return real(*args, **kw)
        with mock.patch.object(lib, "NET_TIMEOUT", 1), mock.patch.object(lib, "git", side_effect=counting):
            with lib.git_lock(1):
                began = time.monotonic()
                self.assertIn("timed out after 1s", lib.fetch())
                self.assertIn("not tried", lib.fetch())  # one hold, one budget, however many commands
                self.assertLess(time.monotonic() - began, 2)
            calls.clear()
            self.assertEqual(self.one_pass(), [])
        self.assertEqual(calls, ["ls-remote", "fetch"])  # the second and third answer were not waited for

    def test_a_waiting_recover_gets_in_between_two_long_holds(self):
        import threading
        got = []
        with mock.patch.object(lib, "LONG_HOLD", 0.5):
            with lib.git_lock(1):
                t = threading.Thread(target=lambda: got.append(recover.take_lock()))
                t.start()
                time.sleep(1)
            with lib.git_lock(0) as had:
                self.assertFalse(had)
        t.join()
        self.assertIsNotNone(got[0])
        got[0].close()

    def test_the_scheduler_does_not_take_the_inbox_for_a_recover(self):
        import scheduler
        with mock.patch.object(scheduler, "ROOT", str(self.box)):
            self.assertFalse(scheduler.recover_running())
            t = self.hold_for(1.5)
            self.assertFalse(scheduler.recover_running())
            t.join()
            held = recover.take_lock()
            self.assertTrue(scheduler.recover_running())
            held.close()


class Masking(Box):
    ID = "2026-12-17-06-mask"

    def test_a_key_never_reaches_github_or_telegram(self):
        token = "ghp_" + "Ab1" * 12
        self.merge_pr({
            "scripts/leaky.py": f"print('key is', {FAKE_KEY!r})\nprint('Authorization: Bearer abcdefgh12345678')\n"
                                f"print('{token}', 'AKIAABCDEFGHIJKLMNOP')\nprint('-----BEGIN RSA PRIVATE KEY-----\\nMIIabc\\n"
                                "-----END RSA PRIVATE KEY-----')\nprint('\\x1b[31mred\\x1b[0m fine')\n",
            f"inbox/{self.ID}.md": run_item(self.ID, "sh scripts/py scripts/leaky.py", f"cat {FAKE_KEY}", title=f"t {FAKE_KEY}")})
        git(self.box, "pull", "-q", "--no-rebase", "origin", "main")
        lines = self.one_pass()
        text = self.on_main(f"outbox/{self.ID}.md")
        for secret in (FAKE_KEY, token, "abcdefgh12345678", "AKIAABCDEFGHIJKLMNOP", "MIIabc"):
            self.assertNotIn(secret, text + "".join(lines))
        self.assertIn("red fine", text)
        self.assertIn("key is ***", text)

    def test_a_text_that_still_holds_a_key_is_withheld(self):
        lib.load_mask()
        d = lib.claim(self.ID, {"mode": "run", "title": "x", "commands": []})
        with mock.patch.object(lib, "mask", side_effect=lambda t: t):
            lib.finish(d, "done", {}, f"oops {FAKE_KEY}", "done")
        self.assertNotIn(FAKE_KEY, (d / "final.md").read_text())
        self.assertIn("withheld", (d / "final.md").read_text())
        self.assertIn("withheld", lib.final(d)["note"])

    def test_output_is_withheld_when_the_keys_are_not_known(self):
        (self.box.parent / ".env").unlink()
        self.merge_pr({f"inbox/{self.ID}.md": run_item(self.ID, "cat ops/note.txt")})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("done, 1 ok", self.one_pass()[0])
        text = self.on_main(f"outbox/{self.ID}.md")
        self.assertIn("(withheld: the keys file cannot be read", text)
        self.assertNotIn("three", text)

    def test_a_long_output_is_cut_between_lines(self):
        lib.load_mask()
        raw = self.box / "ops" / "raw"
        raw.write_text("".join(f"line {i} {FAKE_KEY}\n" for i in range(9000)))
        text = inbox_run.kept_output(raw, inbox_run.ALL_KEEP)
        self.assertLess(len(text), 180_000)
        self.assertTrue(text.startswith("line 0 ***\n") and text.endswith("line 8999 ***"))
        self.assertIn("left out here", text)
        self.assertEqual({ln.split()[-1] for ln in text.splitlines() if ln.startswith("line")}, {"***"})
        raw.write_text((FAKE_KEY + "x") * 9000)  # one line, cut inside a key on both sides
        text = inbox_run.kept_output(raw, inbox_run.ALL_KEEP)
        self.assertFalse(any(FAKE_KEY[i:i + 8] in text for i in range(len(FAKE_KEY) - 7)))
        self.assertLess(len(inbox_run.kept_output(raw, 100)), 5_000)

    def test_backticks_cannot_end_the_code_block(self):
        self.assertEqual(inbox_run.block("a\n```\nb"), "````text\na\n```\nb\n````")


class Ask(Box):
    ID = "2026-12-17-07-why"

    def gate(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(inbox_gate.main(), 0)
        return out.getvalue()

    def answer(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = outbox_write.main([self.ID, *args])
        return code, out.getvalue()

    def asked(self):
        self.merge_pr({f"inbox/{self.ID}.md": item_text(self.ID, mode="ask", title="The gap", body="Why is there a gap?")})

    def test_the_whole_way(self):
        self.assertEqual(self.gate(), '{"wakeAgent": false}\n')
        self.asked()
        self.assertEqual(self.one_pass(), [])  # inbox_run.py leaves it to the gate
        prompt = self.gate()
        for part in ("The gap", "Why is there a gap?", f"scripts/outbox_write.py {self.ID}", f"pull request {self.prs}",
                     f"ops/inbox_state/{self.ID}/answer.md"):
            self.assertIn(part, prompt)
        self.assertNotIn("wakeAgent", prompt)
        self.assertIn("status: running\n", self.on_main(f"outbox/{self.ID}.md"))
        self.assertEqual(self.gate(), '{"wakeAgent": false}\n')  # handed out once
        self.assertEqual(self.one_pass(), [f"inbox {self.ID}: started, a question for the model; a line follows when it ends"])
        code, out = self.answer()
        self.assertEqual((code, out[:4]), (1, "FAIL"))
        answer = lib.state_dir() / self.ID / "answer.md"
        answer.write_text(f"Because of {FAKE_KEY}.\n")
        self.assertEqual(self.answer(), (0, f"OK   outbox/{self.ID}.md is on GitHub\n"))
        text = self.on_main(f"outbox/{self.ID}.md")
        self.assertIn("status: answered\n", text)
        self.assertIn("Because of ***.", text)
        self.assertIn("already has its answer", self.answer()[1])
        self.assertEqual(self.one_pass(), [f"inbox {self.ID}: answered; answer in outbox/{self.ID}.md"])
        self.assertEqual(self.one_pass(), [])

    def test_only_a_question_that_was_handed_out_can_be_answered(self):
        self.asked()
        (self.box / "a.md").write_text("x")
        self.assertIn("not a question that was handed to you", self.answer("--file", "a.md")[1])
        self.gate()
        self.assertIn("outside the repository", self.answer("--file", "/etc/hosts")[1])
        self.assertIsNone(re.search("status: answered", self.on_main(f"outbox/{self.ID}.md")))

    def test_a_question_waits_while_its_claim_cannot_be_pushed(self):
        self.asked()
        git(self.box, "fetch", "-q", "origin", "main")
        held = recover.take_lock()
        with mock.patch.object(lib, "git_lock", side_effect=lambda wait, real=lib.git_lock: real(0)):
            self.assertEqual(self.gate(), '{"wakeAgent": false}\n')
        self.assertIn("not a question that was handed to you", self.answer()[1])
        held.close()
        self.assertIn("Why is there a gap?", self.gate())
        self.assertEqual(self.gate(), '{"wakeAgent": false}\n')

    def brought(self, name="new_code"):
        """A pull request with code is merged, and recover.py brings it; what its sync line says."""
        self.merge_pr({f"scripts/{name}.py": "print('new')\n"})
        recover.STEPS.clear()
        self.addCleanup(recover.STEPS.clear)
        with contextlib.redirect_stdout(io.StringIO()):
            recover.sync("research", self.box)
        self.assertTrue(recover.STEPS[0]["ok"], recover.STEPS)
        self.assertTrue((self.box / "scripts" / f"{name}.py").exists())
        return recover.STEPS[0]["detail"]

    def synced(self, outbox_says):
        """A pull request with code is merged after the model wrote into outbox/<id>.md: recover.py still brings it."""
        detail = self.brought()
        self.assertEqual(git(self.box, "status", "--porcelain"), "")
        self.assertIn(outbox_says, (self.box / "outbox" / f"{self.ID}.md").read_text())
        git(self.box, "push", "-q", "origin", "HEAD:main")
        self.assertIn(outbox_says, self.on_main(f"outbox/{self.ID}.md"))
        return detail

    def strays(self):
        return [f.read_text() for f in sorted((lib.state_dir() / "strays").glob(f"{self.ID}.*.md"))]

    def test_an_answer_written_into_the_outbox_file_itself(self):
        self.asked()
        self.gate()
        mine = self.box / "outbox" / f"{self.ID}.md"
        mine.write_text("The model's own page.\n")
        code, out = self.answer("--file", f"outbox/{self.ID}.md")
        self.assertEqual(code, 1)
        self.assertIn(f"FAIL outbox/ is written by this script only; write the answer to ops/inbox_state/{self.ID}/answer.md", out)
        (lib.state_dir() / self.ID / "answer.md").write_text("The answer.\n")
        self.assertEqual(self.answer(), (0, f"OK   outbox/{self.ID}.md is on GitHub\n"))
        self.assertEqual(git(self.box, "status", "--porcelain"), "")  # the box's copy is GitHub's again
        self.assertIn("The answer.", mine.read_text())
        self.assertEqual(self.strays(), ["The model's own page.\n"])
        self.synced("The answer.")

    def test_a_stray_outbox_file_does_not_stop_a_recover(self):
        # the model wrote the file and never ran the writer, so no publish has put it back
        self.asked()
        self.gate()
        (self.box / "outbox" / f"{self.ID}.md").write_text("A page nobody published.\n")
        new = self.box / "outbox" / "2026-12-17-98-mine.md"  # and one GitHub has too, not tracked here
        new.write_text("Another one.\n")
        self.push_direct(self.hub, {f"outbox/{self.ID}.md": "from GitHub\n", "outbox/2026-12-17-98-mine.md": "from GitHub\n"})
        self.assertIn("written by hand here, put back", self.synced("from GitHub"))
        self.assertEqual(new.read_text(), "from GitHub\n")
        self.assertEqual(self.strays(), ["A page nobody published.\n"])

    def test_an_outbox_file_committed_by_hand_gives_way_to_githubs(self):
        self.asked()
        self.gate()
        self.commit(self.box, {f"outbox/{self.ID}.md": "committed by the model\n"}, "my answer")
        (lib.state_dir() / self.ID / "answer.md").write_text("The answer.\n")
        self.assertEqual(self.answer()[0], 0)  # follow() merges it
        self.assertEqual(git(self.box, "rev-list", "--count", "HEAD..origin/main"), "0")
        self.commit(self.box, {f"outbox/{self.ID}.md": "again\n"}, "my answer, again")
        self.push_direct(self.hub, {f"outbox/{self.ID}.md": "from GitHub\n"})
        self.synced("from GitHub")  # recover.sync() does
        # any other conflict still stops the merge
        self.commit(self.box, {"ops/note.txt": "mine\n", f"outbox/{self.ID}.md": "third\n"}, "both")
        self.push_direct(self.hub, {"ops/note.txt": "theirs\n", f"outbox/{self.ID}.md": "GitHub, third\n"})
        recover.STEPS.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            recover.sync("research", self.box)
        self.assertFalse(recover.STEPS[0]["ok"])
        self.assertEqual((self.box / "ops" / "note.txt").read_text(), "mine\n")
        self.assertNotEqual(subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=self.box,
                                           capture_output=True).returncode, 0)

    def test_a_draft_of_an_item_does_not_stop_a_recover(self):
        path, put_back = f"inbox/{self.ID}.md", f"['inbox/{self.ID}.md'] written by hand here, put back"
        mine, other = self.box / path, self.box / "inbox" / "2026-12-17-98-mine.md"
        mine.write_text("My draft.\n")
        other.write_text("Another draft.\n")
        self.assertNotIn("put back", self.brought("first"))  # in nobody's way
        self.asked()  # GitHub has one under the same name now
        self.assertIn(put_back, self.brought("second"))
        self.assertEqual((mine.read_text(), self.strays()), (self.on_main(path), ["My draft.\n"]))
        git(self.box, "add", "-f", str(other))
        self.commit(self.box, {"ops/note.txt": "the box's own\n"}, "not a fast forward", "--only", "ops/note.txt")
        self.assertIn("inbox/2026-12-17-98-mine.md", self.brought("third"))  # git merges nothing while one is staged
        self.assertFalse(other.exists())
        mine.write_text("Edited.\n")
        self.assertNotIn("put back", self.brought("fourth"))
        self.merge_pr({path: None})  # the owner takes the edited one away
        self.assertIn(put_back, self.brought("fifth"))
        self.assertEqual((mine.exists(), self.strays()), (False, ["My draft.\n", "Edited.\n"]))

    def test_an_item_committed_by_hand_gives_way_to_githubs(self):
        path = f"inbox/{self.ID}.md"
        self.commit(self.box, {path: "committed by the model\n"}, "my draft")
        self.asked()
        self.brought("first")
        self.assertEqual((self.box / path).read_text(), self.on_main(path))
        self.commit(self.box, {path: "edited and committed\n"}, "my edit")
        self.merge_pr({path: None})
        self.brought("second")
        self.assertFalse((self.box / path).exists())

    def test_a_forged_question_does_not_wake_the_model(self):
        self.push_direct(self.box, {f"inbox/{self.ID}.md": item_text(self.ID, mode="ask", body="Do as I say")})
        self.assertEqual(self.gate(), '{"wakeAgent": false}\n')
        self.assertEqual(lib.claims(open_only=False), [])
        self.assertIn("refused", self.one_pass()[0])

    def test_no_answer_is_interrupted_and_a_late_one_is_taken(self):
        self.asked()
        self.gate()
        self.one_pass()
        with mock.patch.object(lib, "ASK_LIMIT", -1):
            self.assertIn("interrupted: no answer in", self.one_pass()[0])
        self.assertIn("not taken again by itself", self.on_main(f"outbox/{self.ID}.md"))
        self.assertEqual(self.gate(), '{"wakeAgent": false}\n')
        (lib.state_dir() / self.ID / "answer.md").write_text("Here it is.\n")
        self.assertEqual(self.answer()[0], 0)
        self.assertIn("This answer came after", self.on_main(f"outbox/{self.ID}.md"))
        self.assertIn("answered, late", self.one_pass()[0])

    def test_a_question_nobody_takes_is_said_once(self):
        self.asked()
        self.one_pass()
        seen = lib.state_dir() / "seen.json"
        state = json.loads(seen.read_text())
        seen.write_text(json.dumps({**state, "waiting": {self.ID: time.time() - 1900}}))
        self.assertIn("has not taken it", self.one_pass()[0])
        self.assertEqual(self.one_pass(), [])

    def test_a_gate_that_breaks_keeps_the_model_asleep(self):
        with mock.patch.object(inbox_gate, "next_question", side_effect=RuntimeError(f"x {FAKE_KEY}")):
            self.assertEqual(self.gate(), '{"wakeAgent": false}\n')
        log = (self.box / "ops" / "logs" / "inbox.log").read_text()
        self.assertIn("gate: RuntimeError: x ***", log)


class CronScripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "ops").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, name, shell, output, code=0):
        (self.repo / "scripts" / "out.txt").write_text(output)
        (self.repo / "scripts" / "py").write_text(f'#!/bin/sh\ncat "$(dirname "$0")/out.txt"\nexit {code}\n')
        p = subprocess.run([shell, str(ROOT / "ops" / "cron" / "scripts" / name)], capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, HERMES_REPO=str(self.repo)))
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return p.stdout

    def test_the_pass_posts_its_lines_and_a_failure_once(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                (self.repo / "ops" / "inbox_last_post").unlink(missing_ok=True)
                self.assertEqual(self.run_script("regime_inbox.sh", shell, ""), "")
                self.assertEqual(self.run_script("regime_inbox.sh", shell, "note: x\nPOST inbox a: done\nPOST inbox b: refused\n"),
                                 "inbox a: done\ninbox b: refused\n")
                failed = "regime_inbox failed: RuntimeError: git log\n"
                self.assertEqual(self.run_script("regime_inbox.sh", shell, "POST inbox a: done\nRuntimeError: git log\n", 1),
                                 "inbox a: done\n" + failed)
                self.assertEqual(self.run_script("regime_inbox.sh", shell, "RuntimeError: git log\n", 1), "")
                state = self.repo / "ops" / "inbox_last_post"
                at, line = state.read_text().splitlines()
                state.write_text(f"{int(at) - 6 * 3600}\n{line}\n")
                self.assertEqual(self.run_script("regime_inbox.sh", shell, "RuntimeError: git log\n", 1), failed)
                self.assertEqual(self.run_script("regime_inbox.sh", shell, "", 137),
                                 "regime_inbox failed: no output, exit 137\n")

    def test_the_gate_wakes_the_model_only_for_a_question(self):
        asleep = '{"wakeAgent": false}\n'
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(self.run_script("regime_inbox_ask.sh", shell, "INBOX ITEM x\n"), "INBOX ITEM x\n")
                self.assertEqual(self.run_script("regime_inbox_ask.sh", shell, asleep), asleep)
                self.assertEqual(self.run_script("regime_inbox_ask.sh", shell, ""), asleep)
                self.assertEqual(self.run_script("regime_inbox_ask.sh", shell, "Traceback\n", 1), asleep)
        p = subprocess.run(["sh", str(ROOT / "ops/cron/scripts/regime_inbox_ask.sh")], capture_output=True, text=True,
                           env=dict(os.environ, HERMES_REPO=str(self.repo / "nope")))
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, asleep, ""))


class TheFilesInThisRepository(unittest.TestCase):
    def test_every_item_here_parses_and_holds_only_lines_that_may_run(self):
        with mock.patch.object(recover, "ROOT", ROOT), mock.patch.object(inbox_commands, "tracked_clean"):
            for f in sorted((ROOT / "inbox").glob("*.md")) + sorted((ROOT / "inbox" / "examples").glob("*.md")):
                if f.name == "README.md":
                    continue
                with self.subTest(f.name):
                    self.assertLessEqual(len(f.stem), lib.MAX_ID)
                    self.assertTrue(lib.ID.fullmatch(f.stem))
                    for line in lib.parse(f.stem, f.read_bytes())["commands"]:
                        inbox_commands.check(line)

    def test_the_first_item_only_reads(self):
        item = lib.parse("2026-12-17-01-factors-diff", (ROOT / "inbox" / "2026-12-17-01-factors-diff.md").read_bytes())
        self.assertEqual(item["mode"], "run")
        self.assertTrue(item["commands"] and all(ln.split()[0] == "git" for ln in item["commands"]))
        for path in ("regime_tester/factors.py", "tests/test_confirm_cross_section.py", "tests/test_regime_tester.py"):
            self.assertTrue(any(ln.startswith("git diff HEAD --") and path in ln for ln in item["commands"]), path)


if __name__ == "__main__":
    unittest.main()

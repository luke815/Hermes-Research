"""Find and repair a damaged git object store in the research or the dashboard checkout.

Why (2026-12-14): on 2026-12-13 an empty loose object appeared in dashboard/.git/objects (cd/bef1968c...), most
likely a write cut short (git does not fsync its objects unless told to). From then on every push from that checkout
failed: the hosted data.json stayed at panel_end 2026-12-09 and live.json stopped too, while the box itself was
current. The only sign was a FAIL push line.

  sh scripts/py scripts/repair_git.py               check both checkouts; changes nothing
  sh scripts/py scripts/repair_git.py --repair      repair what the check finds, by the rules below; it takes
                                                    ops/locks/recover.lock, so it never runs beside a recover

Repair, per checkout on main, each step printed as one OK or FAIL line:
1. every empty or unreadable loose object is moved to ops/git_quarantine/<repo>/<stamp>/ (kept, never deleted). Only
   files named like an object count: objects/xx/tmp_obj_* is a write in progress (the live daemon writes one every
   5 minutes) or one a killed git left, and git ignores it. A file fsck's output names is moved only when it does not
   inflate whole and hash to its own name, so a loose parse of that output cannot move a good object aside;
2. origin/main is fetched again in full, into an empty scratch repository inside the git dir whose pack is then added
   to the checkout's store, and origin/main is moved to what came. A fetch in the checkout sends nothing the local
   refs already claim (fetch.negotiationAlgorithm=noop does not change that: exit 0, nothing sent, tried on git 2.48),
   and any fetch there, --refetch included, fails outright while main points at a missing commit; so a damaged
   object GitHub has comes back whole only this way, on any git version;
3. fsck runs again; when it is clean, the checkout is done;
4. otherwise the branch and the index are pointed at origin/main with `git reset --mixed origin/main` (the working
   tree is untouched) only when all of these hold: the fetch worked (else origin/main may be stale); fsck ran to the
   end (a timeout is not damage); the damage is in the commits GitHub lacks (`rev-list --objects HEAD --not
   origin/main` fails; damage elsewhere, in a stash say, a reset cannot mend); and every file the box changed (where
   the working tree, the index or HEAD differs from origin/main, files origin/main lacks included, and the box's copy
   is not the merge base's) is one the box writes itself (dashboard: data.json; research: the recover records and
   the box results recover commits). A file only GitHub changed (a merged pull request the box has not merged: the
   box's copy is the merge base's) is no obstacle: its working copy becomes GitHub's after the reset. The box's own
   files are then committed again at once (recover commits only today's records, so an earlier day's would never
   reach GitHub), ops/python_path aside (box state, never committed). Then the unreachable reflog entries of HEAD and
   main alone are expired, so fsck stops walking into the dropped commits; the stash and other branches keep theirs.
   The reset line names the old tip: git keeps its objects for two weeks. Anything else is left alone and the FAIL
   line says why: the owner decides;
5. core.fsync is set (first, so what the repair writes is synced too), and git syncs objects and refs from now on.
Exit 0 when every checkout ends clean, 1 otherwise. A failing git step is a FAIL line, never an exception: recover
calls repair() in the middle of its run. A key is never printed: fetches authenticate through git's environment, as
recover.py does.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# stdlib only at import. When recover.py runs as a script and imports this module, this loads a second copy of it
# under the name recover: its top level only defines, so the copy is harmless and reads the same ROOT and ENV.
import recover  # noqa: E402  its git() carries the token through the environment

OBJECT_NAME = re.compile(r"[0-9a-f]{38}(?:[0-9a-f]{24})?")  # the file name under objects/xx/: sha1, or sha256
OBJECT_PATH = re.compile(r"objects/([0-9a-f]{2})/([0-9a-f]{38}(?:[0-9a-f]{24})?)(?![0-9a-f])")
OBJECT_ID = re.compile(r"(?<![0-9a-f])([0-9a-f]{40}(?:[0-9a-f]{24})?)(?![0-9a-f])")
NAMES_BAD_OBJECT = ("corrupt", "unable to unpack", "inflate", "hash mismatch", "sha1 mismatch")
NEVER_COMMIT = ("ops/python_path",)  # recover.BOX_LOCAL: box state, gitignored
FSCK_TIMEOUT = 900
FETCH_TIMEOUT = 1800


def box_owned(name: str) -> tuple:
    """Patterns of the files the box writes itself in each checkout: the only differences a reset may carry over."""
    if name == "dashboard":
        return ("data.json",)
    return ("results/*_recover.json", "results/*_ls_board.json", "results/ls_ledger.csv", "ops/daemons.default.json",
            "reports/heat_data.json", "ops/python_path")


def line(ok: bool, step: str, detail: str) -> bool:
    print(f"{'OK  ' if ok else 'FAIL'} {step:<22} {detail}", flush=True)
    return ok


def objects_dir(repo: Path) -> Path:
    """The object store. A linked worktree shares its main checkout's: <git dir>/objects does not exist there."""
    p = subprocess.run(["git", "rev-parse", "--git-path", "objects"], cwd=str(repo), capture_output=True, text=True)
    out = p.stdout.strip()
    if p.returncode != 0 or not out:
        return repo / ".git" / "objects"
    path = Path(out)
    return path if path.is_absolute() else repo / path


def empty_objects(repo: Path) -> list:
    """Loose object files of zero bytes: a write cut short. Cheap, no git process needed."""
    root = objects_dir(repo)
    found = []
    if not root.is_dir():
        return found
    for sub in root.iterdir():
        if len(sub.name) != 2 or not sub.is_dir():
            continue
        for f in sub.iterdir():
            try:
                if OBJECT_NAME.fullmatch(f.name) and f.is_file() and f.stat().st_size == 0:
                    found.append(f)
            except OSError:  # renamed or pruned meanwhile
                continue
    return sorted(found)


def loose_ok(path: Path) -> bool:
    """A loose object file that inflates whole, carries the header git writes and hashes to its own name. fsck's
    lines are parsed loosely, so nothing is moved aside unless it fails this."""
    name = path.parent.name + path.name
    h = hashlib.sha1() if len(name) == 40 else hashlib.sha256()
    z = zlib.decompressobj()
    head, size, got = b"", None, 0
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 20):
                data = z.decompress(chunk)
                h.update(data)
                if size is None:
                    head += data
                    if b"\0" in head:
                        hdr, _, rest = head.partition(b"\0")
                        kind, _, n = hdr.partition(b" ")
                        if kind not in (b"blob", b"tree", b"commit", b"tag") or not n.isdigit():
                            return False
                        size, got = int(n), len(rest)
                else:
                    got += len(data)
            tail = z.flush()
            h.update(tail)
            got += len(tail)
    except (OSError, zlib.error):
        return False
    return z.eof and size is not None and got == size and h.hexdigest() == name


def fsck(repo: Path, timeout: int | None = None) -> tuple:
    """(clean, bad loose object files fsck names, the problem lines). clean is None when fsck did not finish: that is
    not known damage, and nothing is reset on it. Clean is fsck's own exit code, not a word search of its output."""
    timeout = timeout or FSCK_TIMEOUT
    try:
        p = subprocess.run(["git", "fsck", "--full", "--no-dangling", "--no-progress"], cwd=str(repo),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, [], [f"fsck timed out after {timeout}s"]
    lines = [ln.strip() for ln in ((p.stdout or "") + (p.stderr or "")).splitlines() if ln.strip()]
    problems = [ln for ln in lines if not ln.lower().startswith(("warning", "notice"))]
    if p.returncode != 0 and not problems:
        problems = lines or [f"fsck exit {p.returncode}"]
    objects = objects_dir(repo)
    paths = set()
    for ln in problems:
        for a, b in OBJECT_PATH.findall(ln):
            paths.add(objects / a / b)
        if any(w in ln.lower() for w in NAMES_BAD_OBJECT):
            for sha in OBJECT_ID.findall(ln):
                paths.add(objects / sha[:2] / sha[2:])
    bad = sorted(x for x in paths if x.is_file() and not loose_ok(x))
    return p.returncode == 0, bad, problems


def quarantine(repo: Path, name: str, files: list, stamp: str) -> list:
    """Move bad loose objects aside under ops/git_quarantine (inside the write root), keeping them for the record."""
    moved = []
    dest_root = recover.ROOT / "ops" / "git_quarantine" / name / stamp
    for f in files:
        dest = dest_root / f.parent.name / f.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest))
        moved.append(f"{f.parent.name}/{f.name}")
    return moved


def tree_blobs(repo: Path, rev: str) -> dict | None:
    """{path: blob id} of rev's tree; gitlinks (the dashboard inside research) left out. None when it cannot be read."""
    t = recover.git(repo, "ls-tree", "-r", "-z", rev)
    if t.returncode != 0:
        return None
    out = {}
    for rec in t.stdout.split("\0"):
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            out[path] = parts[2]
    return out


def index_blobs(repo: Path) -> dict | None:
    """{path: staged blob id} from the index alone (no object is read); a conflicted path maps to "conflict"."""
    s = recover.git(repo, "ls-files", "-s", "-z")
    if s.returncode != 0:
        return None
    out = {}
    for rec in s.stdout.split("\0"):
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[0] != "160000":
            out[path] = parts[1] if parts[2] == "0" else "conflict"
    return out


def differs_from_origin(repo: Path) -> dict | None:
    """{path: only GitHub changed it} for every path where the working tree, the index or HEAD differs from
    origin/main, over every path any of them knows: a file that only a local commit added is a difference too. A path
    maps to True when the box's copy (disk, index and HEAD alike) is the merge base's: a commit GitHub has and the box
    has not merged (a merged pull request), nothing of the box's own. Working copies are hashed from disk and compared
    by id, so no damaged object is read; HEAD's tree and the merge base are used when they can be read (HEAD may be the
    damaged part; without them every difference counts as the box's). None when origin/main or the index cannot be
    read."""
    origin, index = tree_blobs(repo, "origin/main"), index_blobs(repo)
    if origin is None or index is None:
        return None
    head = tree_blobs(repo, "HEAD")
    mb = recover.git(repo, "merge-base", "HEAD", "origin/main")
    base = tree_blobs(repo, mb.stdout.strip()) if mb.returncode == 0 and mb.stdout.strip() else None
    paths = sorted(set(origin) | set(index) | set(head or {}))
    present = [p for p in paths if (repo / p).is_file()]
    disk = {}
    if present:
        h = subprocess.run(["git", "hash-object", "--stdin-paths"], cwd=str(repo), input="\n".join(present) + "\n",
                           capture_output=True, text=True, timeout=FSCK_TIMEOUT)
        if h.returncode != 0:
            return None
        disk = dict(zip(present, h.stdout.split()))
    differ = {}
    for p in paths:
        want = origin.get(p)
        if disk.get(p) != want or index.get(p) != want or (head is not None and head.get(p) != want):
            was = base.get(p) if base is not None else "unknown"
            differ[p] = (base is not None and disk.get(p) == was and index.get(p) == was
                         and (head is None or head.get(p) == was))
    return differ


def take_github_copies(repo: Path, paths: list) -> tuple:
    """After the reset: the working copies of files only GitHub changed become GitHub's. Each copy was checked equal to
    the merge base's, which origin/main's history holds, so nothing is lost. (ok, detail)."""
    if not paths:
        return True, ""
    origin = tree_blobs(repo, "origin/main")
    if origin is None:  # never read as "GitHub deleted them all"
        return False, f"GitHub's copies not taken (origin/main unreadable): {', '.join(paths[:8])}"
    there = [p for p in paths if p in origin]
    if there:
        c = recover.git(repo, "checkout", "-q", "origin/main", "--", *there)
        if c.returncode != 0:
            return False, f"GitHub's copies not taken: {recover.tail(c.stderr)}"
    for p in paths:
        if p not in origin and (repo / p).is_file():  # deleted on GitHub
            (repo / p).unlink()
    return True, f"GitHub's copies taken (the box had not changed them): {', '.join(paths[:8])}" \
                 f"{' ...' if len(paths) > 8 else ''}"


def owned(path: str, patterns: tuple) -> bool:
    return any(fnmatch(path, pat) for pat in patterns)


def git_version(repo: Path) -> tuple:
    v = re.search(r"(\d+)\.(\d+)", recover.git(repo, "version").stdout or "")
    return (int(v.group(1)), int(v.group(2))) if v else (0, 0)


def refetch(repo: Path) -> subprocess.CompletedProcess:
    """origin/main with every object resent, whatever the local refs hold, then origin/main moved to it. Fetched into
    an empty scratch repository inside the git dir, whose pack is linked into this checkout's store where it lacks a
    file. A fetch in the checkout itself is no use: without --refetch (git 2.36) it sends nothing the local refs
    already claim, fetch.negotiationAlgorithm=noop included (exit 0, nothing sent; tried on 2.48), and with or without
    it, it fails outright while a local branch points at a missing commit ("bad object refs/heads/main")."""
    url = recover.git(repo, "config", "--get", "remote.origin.url").stdout.strip()
    if not url:
        return subprocess.CompletedProcess(["git", "fetch"], 1, "", "no remote.origin.url")
    objects = objects_dir(repo)
    for left in objects.parent.glob("repair-refetch-*"):  # a repair killed mid-fetch (one repair at a time: the lock)
        shutil.rmtree(left, ignore_errors=True)
    scratch = Path(tempfile.mkdtemp(prefix="repair-refetch-", dir=str(objects.parent)))
    try:
        i = recover.git(repo, "init", "-q", "--bare", str(scratch))
        if i.returncode != 0:
            return i
        on_scratch = (f"--git-dir={scratch}",)
        g = recover.git(repo, *on_scratch, "-c", "fetch.unpackLimit=1", "fetch", "-q", url,
                        "+refs/heads/main:refs/heads/main", auth=True, timeout=FETCH_TIMEOUT)
        if g.returncode != 0:
            return g
        tip = recover.git(repo, *on_scratch, "rev-parse", "--verify", "refs/heads/main").stdout.strip()
        src = scratch / "objects"
        added = 0

        def bring(a: Path, b: Path) -> None:
            nonlocal added
            if b.exists():
                return
            b.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(a, b)
            except OSError:
                shutil.copy2(a, b)
            added += 1

        for pack in sorted((src / "pack").glob("*.pack")):
            idx = pack.with_suffix(".idx")
            if idx.exists():  # the .pack first: git looks a pack up by its .idx
                bring(pack, objects / "pack" / pack.name)
                bring(idx, objects / "pack" / idx.name)
        for sub in src.iterdir():
            if len(sub.name) == 2 and sub.is_dir():
                for f in sub.iterdir():
                    if OBJECT_NAME.fullmatch(f.name):
                        bring(f, objects / sub.name / f.name)
        u = recover.git(repo, "update-ref", "-m", "repair_git: origin/main fetched in full", "refs/remotes/origin/main",
                        tip)
        if u.returncode != 0:
            return u
        return subprocess.CompletedProcess(g.args, 0, f"{added} file(s) added to the object store", "")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def set_fsync(repo: Path) -> str:
    """Make git sync what it writes: core.fsync from git 2.36, core.fsyncObjectFiles before that."""
    if git_version(repo) >= (2, 36):
        recover.git(repo, "config", "core.fsync", "committed")
        return "core.fsync=committed"
    recover.git(repo, "config", "core.fsyncObjectFiles", "true")
    return "core.fsyncObjectFiles=true"


def commit_box_files(repo: Path, name: str, files: list) -> tuple:
    """Commit the box files a reset carried over, as they are on disk. (ok, detail)."""
    files = [p for p in files if p not in NEVER_COMMIT and (repo / p).is_file()]
    if not files:
        return True, "nothing to commit again"
    a = recover.git(repo, "add", "-f", "--", *files)
    if a.returncode != 0:
        return False, f"git add failed: {recover.tail(a.stderr)}"
    if recover.git(repo, "diff", "--cached", "--quiet", "--", *files).returncode == 0:
        return True, "the box files already match origin/main"
    msg = f"repair_git: {name} box files committed again after a git repair (reset to origin/main)"
    c = recover.git(repo, "commit", "-q", "-m", msg, "--", *files)
    if c.returncode != 0:
        return False, f"git commit failed: {recover.tail(c.stdout + c.stderr)}"
    return True, f"committed again: {', '.join(files[:8])}{' ...' if len(files) > 8 else ''}"


def check(name: str, repo: Path) -> bool:
    if not (repo / ".git").exists():
        return line(False, f"git:{name}", f"{repo} is not a git checkout")
    empty = empty_objects(repo)
    clean, bad, problems = fsck(repo)
    detail = (f"{len(empty)} empty loose object(s){': ' + ', '.join(f'{p.parent.name}/{p.name}' for p in empty[:5]) if empty else ''}; "
              f"fsck {'clean' if clean else 'FAILED: ' + ' | '.join(problems[:3])}")
    return line(clean is True and not empty, f"git:{name}", detail)


def repair(name: str, repo: Path, stamp: str | None = None) -> bool:
    """The five steps in the module docstring. Returns True when the checkout ends clean. Never raises."""
    try:
        return _repair(name, repo, stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    except Exception as exc:  # noqa: BLE001 - a fetch past its timeout must not end recover's run
        return line(False, f"repair:{name}", f"stopped: {type(exc).__name__}: {recover.redact(str(exc))[:300]}")


def _repair(name: str, repo: Path, stamp: str) -> bool:
    if not (repo / ".git").exists():
        return line(False, f"repair:{name}", f"{repo} is not a git checkout")
    branch = recover.git(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()  # reads .git/HEAD only
    if branch != "main":
        return line(False, f"repair:{name}", f"on {branch or 'a detached HEAD'!r}, not main; not touched")
    fs = set_fsync(repo)
    clean, bad, problems = fsck(repo)
    bad = sorted(set(bad) | set(empty_objects(repo)))
    if clean and not bad:
        return line(True, f"repair:{name}", f"nothing to repair; {fs}")
    if clean is None and not bad:
        return line(False, f"repair:{name}", f"{problems[0]} and no empty loose object was found: nothing is known to "
                    "be damaged; not touched")
    moved = quarantine(repo, name, bad, stamp)
    line(True, f"quarantine:{name}", f"{len(moved)} object(s) to ops/git_quarantine/{name}/{stamp}: "
         f"{', '.join(moved[:5])}" if moved else "no loose object file to move")
    f = refetch(repo)
    fetched = f.returncode == 0
    line(fetched, f"fetch:{name}", "origin/main fetched in full" if fetched else recover.tail(f.stderr))
    clean, bad, problems = fsck(repo)
    if clean:
        return line(True, f"repair:{name}", f"fsck clean; {fs}")
    why = " | ".join(problems[:3])
    if clean is None:
        return line(False, f"repair:{name}", f"{why}; not reset: fsck did not finish")
    if not fetched:
        return line(False, f"repair:{name}", f"not reset: the fetch failed, so origin/main may be stale. fsck: {why}")
    if recover.git(repo, "rev-list", "--objects", "HEAD", "--not", "origin/main",
                   timeout=FSCK_TIMEOUT).returncode == 0:
        return line(False, f"repair:{name}", f"not reset: the commits GitHub lacks are whole, so the damage is "
                    f"elsewhere (a stash, another ref, a pack) and a reset would not mend it. fsck: {why}")
    diff = differs_from_origin(repo)
    if diff is None:
        return line(False, f"repair:{name}", f"origin/main or the index cannot be read; not touched. fsck: {why}")
    theirs = [p for p, github_only in diff.items() if github_only]
    mine = [p for p, github_only in diff.items() if not github_only]
    foreign = [p for p in mine if not owned(p, box_owned(name))]
    if foreign:
        return line(False, f"repair:{name}", f"the box changed files it does not own and GitHub lacks the change "
                    f"({', '.join(foreign[:8])}{' ...' if len(foreign) > 8 else ''}); not reset, the owner "
                    f"decides. fsck: {why}")
    old = recover.git(repo, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()
    r = recover.git(repo, "reset", "-q", "--mixed", "origin/main")
    if r.returncode != 0:
        return line(False, f"reset:{name}", recover.tail(r.stderr) or f"git reset exit {r.returncode}")
    took, took_detail = take_github_copies(repo, theirs)
    ok, detail = commit_box_files(repo, name, mine)  # the box's own changes, on top of GitHub's
    ok = ok and took
    line(ok, f"reset:{name}", f"branch and index at origin/main (was {old[:12] or 'unreadable'}; git keeps its "
         f"objects two weeks), working tree kept; {detail}" + (f"; {took_detail}" if took_detail else ""))
    # the reflog still names the dropped commits, and fsck walks it into the missing object: forget the entries of
    # HEAD and main that no ref reaches any more (the dropped commits). The stash is a reflog too: left alone.
    # --stale-fix: an entry naming a commit that is itself missing (the damaged object was the commit) is kept
    # without it, and fsck goes on failing on "HEAD: invalid reflog entry"
    recover.git(repo, "reflog", "expire", "--expire-unreachable=now", "--stale-fix", "HEAD", f"refs/heads/{branch}",
                timeout=FSCK_TIMEOUT)
    clean, bad, problems = fsck(repo)
    return line(clean is True and ok, f"repair:{name}",
                f"fsck clean; {fs}" if clean else f"fsck still fails: {' | '.join(problems[:3])}")


def checkouts() -> list:
    return [("research", recover.ROOT), ("dashboard", recover.DASH)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repair", action="store_true")
    a = ap.parse_args(argv)
    lock = recover.take_lock() if a.repair else None
    if a.repair and lock is None:  # a recover commits and pushes in these checkouts: never reset beneath it
        print("SUMMARY repair_git repair: a recover is running (ops/locks/recover.lock); nothing done, try again "
              "when it ends", flush=True)
        return 3
    try:
        ok = True
        for name, repo in checkouts():
            ok = (repair(name, repo) if a.repair else check(name, repo)) and ok
    finally:
        if lock is not None:
            lock.close()
    print(f"SUMMARY repair_git {'repair' if a.repair else 'check'}: {'clean' if ok else 'not clean'}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

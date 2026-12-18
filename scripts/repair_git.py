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
4. otherwise the branch and the index are pointed at origin/main with `git read-tree origin/main` and then `git reset
   --mixed origin/main` (the working tree is untouched; the reset alone dies on the damaged copy of a file changed
   since) only when all of these hold: the fetch worked (else origin/main may be stale); fsck ran to the end (a
   timeout is not damage); the damage is in the commits GitHub lacks (`rev-list --objects HEAD --not
   origin/main` fails; damage elsewhere, in a stash say, a reset cannot mend); and every file the box changed (where
   the working tree, the index or HEAD differs from origin/main, files origin/main lacks included, and the box's copy
   is not the merge base's) is one the box writes itself (dashboard: data.json; research: the recover records and
   the box results recover commits). A file only GitHub changed (a merged pull request the box has not merged: the
   box's copy is the merge base's) is no obstacle: its working copy becomes GitHub's after the reset; and no LS2
   gates or score record on the box is stamped with a commit origin/main lacks (the reset drops that commit from the
   history, and the record would never verify again; the study is scored once). The box's own files are then
   committed again at once (recover commits only today's records, so an earlier day's would never reach GitHub),
   ops/python_path aside (box state, never committed). Then the unreachable reflog entries of HEAD and main alone are
   expired, so fsck stops walking into the dropped commits; the stash and other branches keep theirs.
   The reset line names the old tip: git keeps its objects for two weeks. Anything else is left alone and the FAIL
   line says why: the owner decides;
4b. when the commits GitHub lacks are whole (so no reset), the damage is placed by what reaches it (added
   2026-12-14: on the box the three empty objects were live.json snapshots, and after they were moved aside fsck still
   failed on "broken link from tree 053d4ed... missing blob 95fdc18..."). fsck ignores a missing object that nothing
   reaches (its source says so; tried on git 2.39 and 2.48: a snapshot no ref names, blob gone, fsck clean), so that
   line means a root reaches the tree: a ref, a reflog, the index or a worktree's HEAD. The live daemon commits a
   snapshot with commit-tree and pushes it to the URL, which no local ref records; a `git fetch origin` (or a clone)
   does record it, in refs/remotes/origin/live and its reflog. Every root is walked as fsck walks it (replace refs
   not followed; a ref whose own tip is missing is damage, never skipped; reflog files read, both ids of each entry):
   - damage reached from HEAD, a worktree's HEAD, the index, or any ref outside refs/remotes/origin/ (a branch such
     as a local live, a tag, the stash, notes, another remote's refs) or its reflog: not touched, FAIL naming each;
   - damage reached only from refs/remotes/origin/* (a cache of where GitHub's branches were) or their reflogs: a
     ref whose own history is whole has its reflog expired; any other is deleted with its reflog, and origin is
     fetched again to recreate it;
   - nothing reaches a missing object: the damage is in an object itself (a corrupt packed one); not touched, FAIL.
   No object is moved in this step, and nothing outside refs/remotes/origin/ is changed;
5. core.fsync is set (first, so what the repair writes is synced too), and git syncs objects and refs from now on.
Exit 0 when every checkout ends clean, 1 otherwise. A failing git step is a FAIL line, never an exception: recover
calls repair() in the middle of its run. A key is never printed: fetches authenticate through git's environment, as
recover.py does.
"""

from __future__ import annotations

import argparse
import hashlib
import json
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
    """Patterns of the files the box writes itself in each checkout: the only differences a reset may carry over.
    The research patterns cover every file recover.research_files() names (the risk card's record, the l10_refresh
    record and the digest's joined them on 2026-12-17, the LS2 study's and the paper desk's files with them), and every
    day's l10_refresh, digest, gates, score and targets record (recover.l10_records, digest_records, desk_records). Also
    the inbox's answers (scripts/inbox_lib.py publish, which writes nothing that is not on this list); of those, a reset takes
    GitHub's copy: they are published there first."""
    if name == "dashboard":
        return ("data.json",)
    return ("results/*_recover.json", "results/*_ls_board.json", "results/*_risk_daily.json",
            "results/*_l10_refresh.json", "results/*_regime-daily-digest.json", "results/ls_ledger.csv",
            "results/*_ls2_gates.json", "results/*_ls2_score.json", "results/ls2_ledger.csv",
            "results/desk_targets/*.json", "results/desk_trades.csv", "results/desk_positions.csv", "results/desk_nav.csv",
            "ops/daemons.default.json", "reports/heat_data.json", "ops/python_path", "outbox/[0-9]*.md")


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


def stamped_off(repo: Path) -> list:
    """The LS2 gates and score records in the checkout whose stamp names a commit that origin/main does not contain.

    write_result stamps the HEAD of the moment, which is a commit GitHub lacks while pushes fail, and that is when a
    repair resets. results_io.verify_result wants the commit in the history; a reset to origin/main takes it out, and
    the record, written once, would never verify again. A record without a commit or one that cannot be read is left
    to the scripts that read it."""
    out = []
    for path in sorted([*repo.glob("results/*_ls2_gates.json"), *repo.glob("results/*_ls2_score.json")]):
        try:
            commit = (json.loads(path.read_text(encoding="utf-8")).get("provenance") or {}).get("commit")
        except (OSError, ValueError, AttributeError):
            continue
        if commit and recover.git(repo, "merge-base", "--is-ancestor", str(commit), "origin/main").returncode != 0:
            out.append(path.relative_to(repo).as_posix())
    return out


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
        # the checkout's object format: a sha1 scratch fetching from a sha256 remote fails ("mismatched algorithms").
        # Only sha256 is passed on: a git before 2.29 echoes the unknown --show-object-format back
        fmt = recover.git(repo, "rev-parse", "--show-object-format").stdout.strip()
        i = recover.git(repo, "init", "-q", "--bare", *(["--object-format=sha256"] if fmt == "sha256" else []),
                        str(scratch))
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


CACHE = "refs/remotes/origin/"  # where GitHub's branches were at the last fetch: a cache, fetched again at will
HEX_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def git_common(repo: Path) -> Path:
    """The git dir the checkout and its linked worktrees share (refs, logs, objects)."""
    p = recover.git(repo, "rev-parse", "--git-common-dir")
    out = Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else Path(".git")
    return out if out.is_absolute() else repo / out


def reflog_ids(common: Path) -> dict:
    """{reflog: every object id its entries name, old and new}, read from the log files as fsck reads them: logs/ of
    the shared git dir ("HEAD", "refs/...") and of each linked worktree ("worktrees/<id>/HEAD"). Not `git log -g`: it
    skips an entry whose commit is missing and fails outright on a ref whose own tip is, so damage read as none."""
    out = {}
    bases = [(common / "logs", "")] + [(wt / "logs", f"worktrees/{wt.name}/")
                                       for wt in sorted((common / "worktrees").glob("*"))]
    for base, prefix in bases:
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            try:
                if not f.is_file():
                    continue
                text = f.read_text(errors="replace")
            except OSError:
                continue
            ids = dict.fromkeys(oid for ln in text.splitlines() for oid in ln.split(" ", 2)[:2]
                                if HEX_ID.fullmatch(oid) and oid.strip("0"))
            out[prefix + f.relative_to(base).as_posix()] = list(ids)
    return out


def worktree_heads(common: Path) -> dict:
    """{"worktrees/<id>/HEAD": id} for each linked worktree on a detached HEAD (one on a branch is that branch)."""
    out = {}
    for wt in sorted((common / "worktrees").glob("*")):
        try:
            head = (wt / "HEAD").read_text().strip()
        except OSError:
            continue
        if HEX_ID.fullmatch(head):
            out[f"worktrees/{wt.name}/HEAD"] = head
    return out


def missing_from(repo: Path, args: list, roots: list) -> set | None:
    """The objects these roots reach that the store lacks: args are rev-list's own (--all, --indexed-objects), roots
    are ref names or object ids, fed on stdin. None when the walk cannot finish (before git 2.44 a missing root or a
    missing commit on the way; on any git an unreadable object, or the timeout): not known to be whole, so the caller
    counts it as damage. A missing root is never skipped: --ignore-missing skipped a ref whose own tip commit was the
    emptied object, and the ref read as whole. Replace refs are not followed, as fsck does not follow them: with one,
    a replaced commit's own tree read as unreachable while fsck walked it."""
    if not args and not roots:
        return set()
    try:
        p = subprocess.run(["git", "rev-list", "--objects", "--quiet", "--missing=print", *args, "--stdin"],
                           cwd=str(repo), input="".join(f"{r}\n" for r in roots), capture_output=True, text=True,
                           timeout=FSCK_TIMEOUT, env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
    except subprocess.TimeoutExpired:
        return None
    if p.returncode != 0:
        return None
    return {ln[1:].strip() for ln in p.stdout.splitlines() if ln.startswith("?")}


def place_damage(name: str, repo: Path) -> tuple:
    """Step 4b. (handled, detail): handled is True when fsck ends clean. Nothing outside refs/remotes/origin/ is
    changed and no object is moved: a root that reaches the damage and is not GitHub's cache is named, for the owner."""
    if git_version(repo) < (2, 17):
        return False, "this git has no rev-list --missing (git 2.17), so the damage cannot be placed; not touched"
    common = git_common(repo)
    logs = reflog_ids(common)
    listed = recover.git(repo, "for-each-ref", "--format=%(refname) %(symref)")
    if listed.returncode != 0:
        return False, f"the refs cannot be listed ({recover.tail(listed.stderr, 1)}); not touched"
    refs = [ln.split()[0] for ln in listed.stdout.splitlines() if len(ln.split()) == 1]  # symrefs name another ref
    # work: every root but GitHub's cache. --all also gives HEAD and each worktree's HEAD; fsck walks the same roots
    work = missing_from(repo, [f"--exclude={CACHE}*", "--all", "--indexed-objects"],
                        [i for log, ids in logs.items() if not log.startswith(CACHE) for i in ids])
    if work != set():
        groups = {r: [r] for r in ["HEAD"] + refs if not r.startswith(CACHE)}
        for log, head in worktree_heads(common).items():
            groups.setdefault(log, []).append(head)
        for log, ids in logs.items():
            if not log.startswith(CACHE):
                groups.setdefault(log, []).extend(ids)
        holders = [g for g, roots in groups.items() if missing_from(repo, [], roots) != set()]
        if missing_from(repo, ["--indexed-objects"], []) != set():
            holders.append("the index")
        what = (", ".join(i[:12] for i in sorted(work)[:3]) + (f" +{len(work) - 3}" if len(work) > 3 else "")
                if work else "an object that is missing or cannot be read")
        # the holders first: recover keeps the first 400 characters of the last three lines, quarantine's included
        return False, (f"damage reached from {', '.join(holders[:6]) or 'a root of another worktree'}"
                       f"{' ...' if len(holders) > 6 else ''} or a reflog of theirs: work or not GitHub's cache, "
                       f"not touched, the owner decides (missing: {what})")
    caches = [r for r in refs if r.startswith(CACHE)]
    cache_logs = {log: ids for log, ids in logs.items() if log.startswith(CACHE)}
    if missing_from(repo, [], caches + [i for ids in cache_logs.values() for i in ids]) == set():
        return False, ("no ref, reflog, worktree HEAD or index reaches a missing object (fsck ignores one nothing "
                       "reaches), so the damage is in an object itself; not touched")
    dropped, cleared, stuck = [], [], []
    for ref in sorted(set(caches) | set(cache_logs)):
        tip = missing_from(repo, [], [ref]) if ref in caches else set()
        if tip == set() and missing_from(repo, [], cache_logs.get(ref, [])) == set():
            continue
        if tip == set():  # the ref's own history is whole: only where GitHub was before is forgotten
            recover.git(repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now", ref,
                        timeout=FSCK_TIMEOUT)
            if missing_from(repo, [], reflog_ids(common).get(ref, [])) == set():
                cleared.append(ref)
                continue
            if ref not in caches:  # a symref's or an orphan reflog: no ref of its own to delete
                stuck.append(f"the reflog of {ref} could not be expired")
                continue
        d = recover.git(repo, "update-ref", "-d", ref)  # the ref and its reflog; the fetch below recreates it
        if d.returncode != 0:
            stuck.append(f"{ref} could not be deleted ({recover.tail(d.stderr, 1)})")
            continue
        dropped.append(ref)
    if not cleared and not dropped and not stuck:  # the walk of them all did not finish, each alone was whole
        return False, "the cached refs could not be walked to the end; not touched"
    did = [f"expired the reflog of {', '.join(cleared)}"] if cleared else []
    fetched = True
    if dropped:
        f = recover.git(repo, "fetch", "origin", auth=True, timeout=FETCH_TIMEOUT)
        fetched = f.returncode == 0
        did.append(f"dropped the cached {', '.join(dropped)} and " + ("fetched origin again" if fetched else
                   f"the fetch to recreate them failed ({recover.tail(f.stderr, 1)}); the next fetch does"))
    did += stuck
    line(fetched and not stuck, f"remotes:{name}", "; ".join(did))
    clean, _, problems = fsck(repo)
    if clean:
        return True, "GitHub's cached refs: " + "; ".join(did)
    return False, (f"{'; '.join(did)}, and fsck still " + ("did not finish" if clean is None else
                   "fails: " + " | ".join(problems[:3])))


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
        handled, detail = place_damage(name, repo)
        if handled:
            return line(True, f"repair:{name}", f"fsck clean; {detail}; {fs}")
        return line(False, f"repair:{name}", f"{detail}. Not reset: the commits GitHub lacks are whole, so a reset "
                    f"would not mend it. fsck: {why}")  # detail first: recover's record keeps 400 characters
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
    lost = stamped_off(repo)
    if lost:
        return line(False, f"repair:{name}", f"{', '.join(lost[:4])} {'is' if len(lost) == 1 else 'are'} stamped "
                    f"with a commit GitHub lacks, which the reset would drop: not reset, the owner decides. fsck: {why}")
    old = recover.git(repo, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()
    # the index is made origin/main's first: the reset reads the index's copy of a file whose working copy changed
    # since, and when that copy is the damaged blob it dies ("unable to read", git 2.48), as it would for the desk's
    # files, rewritten each night after their commit. read-tree takes origin/main's copies without reading the old ones
    r = recover.git(repo, "read-tree", "origin/main")
    r = recover.git(repo, "reset", "-q", "--mixed", "origin/main") if r.returncode == 0 else r
    if r.returncode != 0:
        return line(False, f"reset:{name}", recover.tail(r.stderr) or f"git reset exit {r.returncode}")
    if repo == recover.ROOT:
        recover.restore_outbox()  # an answer's real copy is GitHub's: an older one here must not be committed over it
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

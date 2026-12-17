"""code_since: did code change between the commit a process started from and HEAD? One rule, for everything that asks.

Why (2026-12-17): the box commits its own results several times a day, and every commit moves HEAD. procmgr status
called a daemon stale_code whenever its version was not HEAD, so every daemon read stale minutes after a restart, and
recover.py restarted the supervisor and the scheduler on every run for nothing. recover.py had the right question (did
any code change?) but asked it only for the other daemons. The question now lives here, where procmgr.py (status),
recover.py (what to restart, and whether to re-launch itself) and box_report.py (STALE) read it. It imports none of
them, so there is no import cycle. Stdlib only and read only, like its readers.

A process keeps the code it loaded at its start. CODE is everything one can have loaded: the daemons import more than
their own file, so any change under it counts. scripts/py is not here: it only picks the interpreter, and a restart
does not read it again.
"""

import os
import subprocess

CODE = ("scripts/*.py", "regime_tester/*.py")


def code_files(root, old, new="HEAD"):
    """The files under CODE that differ between two commits of the checkout at root; None when git cannot say (a name
    that is no commit, a commit this checkout does not have)."""
    try:
        p = subprocess.run(["git", "--no-optional-locks", "diff", "--name-only", str(old), str(new), "--", *CODE],
                           cwd=str(root), capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [ln for ln in p.stdout.splitlines() if ln.strip()] if p.returncode == 0 else None


def stale(root, version, head):
    """A process that started on `version` runs other code than `head` holds.

    Both are git's --short hashes, whose length grows with the repository, so one being the start of the other is the
    same commit. Otherwise the two trees are compared, not the history between them: a version that is no ancestor of
    HEAD (a git repair pointed the branch at GitHub's) is judged by its code like any other, and code that changed and
    was changed back is the same code. What git cannot compare ('unknown', a commit no longer here) counts as changed:
    a restart too many is cheap, a daemon left on old code is not. '?' (no version file) is never stale, as before:
    nothing says what it runs, so nothing is claimed about it."""
    version, head = str(version), str(head)
    if version == "?" or version == head or (version and head and (head.startswith(version) or version.startswith(head))):
        return False
    files = code_files(root, version, head)
    return files is None or bool(files)

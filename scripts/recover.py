"""Put the box back into a working state with one command, and say exactly what it did.

Why this exists (2026-12-08): on 2026-11-29 the disk filled, the live daemon died on a write and the daemon
registry was truncated to zero bytes, so the supervisor had nothing to restart. The hourly job stopped on the
stale panel before its supervisor step, so the scheduler (which runs the 05:30 refresh) stayed dead and the panel
stayed stale: ten days with no data. Hand recovery then improvised (data pulls written to /tmp, outside the write
root) instead of running the committed scripts. This script is the committed path.

Usage, always from the repo through scripts/py, which picks the interpreter with pandas (this script also
re-launches itself under one if the first cannot import pandas):
  sh scripts/py scripts/recover.py            all steps: sync both repos, check, restart daemons, refresh, rebuild, push
  sh scripts/py scripts/recover.py --check    read only (git fetch and ops/python_path aside): repos, disk, keys,
                                              registry, daemons, panel
  sh scripts/py scripts/recover.py --refresh  restart daemons, pull missing bars, rebuild panel and dashboard, push
                                              (no sync; re-launches only when a git repair moved the branch to new code)
  sh scripts/py scripts/recover.py --background [--by NAME]  start --refresh detached and return at once; output in
                                              ops/logs/recover.log (the scheduled jobs use this: a refresh can outlive a tool call)
  sh scripts/py scripts/recover.py --last     the last background run's SUMMARY line, or its last line if it crashed
  python3 scripts/recover.py --find-python    stdlib only, any python3: find an interpreter that imports pandas,
                                              write it to ops/python_path and print it on the last line (scripts/py
                                              runs this when that file is missing or wrong)

Rules it keeps: every step runs on its own and one failure does not stop the next; a key is never printed (every
output tail is redacted against the values in /opt/data/.env); nothing is written outside the repo; every data pull
is a committed script (refresh_coinalyze.py, laevitas_refresh.py, macro_pull.py), never a hand pull; git is merged,
never reset or forced, and a merge that conflicts is aborted and reported.
Writes results/<date>_recover.json (write_result when available), commits only the files it names, pushes with
scripts/push.py, and prints one line per step. Exit 0 when the panel is fresh, the push succeeded and no code
arrived at the push (code_after_push), else 1.

A running process keeps the code it started with. On 2026-12-17 the first sync merged three pull requests (PRs 16
to 18), and the run went on with the step list and restart logic it had loaded before them (no internals or risk
step), then merged the fourth (PR 19) at the push and restarted nothing. So when the first sync or a git repair
brings Python before the work begins, the run re-launches itself once on that code (the relaunch step), and code
that arrives later is a FAIL that says to run it again.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import code_since  # beside this file, stdlib only: whether code changed between two commits, procmgr's rule too

ROOT = Path(os.environ.get("HERMES_ROOT", "/opt/data/workspace/regime-tester"))
ENV = Path(os.environ.get("HERMES_ENV", "/opt/data/.env"))
DATA_ROOT = Path(os.environ.get("HERMES_DATA_ROOT", "/opt/data"))
DASH = ROOT / "dashboard"
REMOTES = {"research": "https://github.com/luke815/Hermes-Research.git",
           "dashboard": "https://github.com/luke815/Hermes-Dashboard-1.git"}
KEYS = ("GITHUB_TOKEN", "COINALYZE_API_KEY", "LAEVITAS_API_KEY")
REDACTED = (*KEYS, "TELEGRAM_BOT_TOKEN")  # masked in every line and record; recover itself needs only KEYS
REG = ROOT / "ops" / "daemons.json"
DEFAULT_REG = ROOT / "ops" / "daemons.default.json"
MAX_PANEL_AGE = 2  # days; the same bound as hourly_health.MAX_AGE
STEPS: list[dict] = []


# ---------------------------------------------------------------- interpreter
# ops/python_path is box state, not repository state: written here and by --find-python, read by scripts/py and by
# the older job prompts ($(cat ops/python_path)), never committed (.gitignore, untrack_box_local). Until 2026-12-10
# the run's own sys.executable was saved whenever pandas imported in-process. /opt/hermes/.venv/bin/python3 imports
# it only while PYTHONPATH points into /opt/data/.local, so recording it from such a run broke every job started
# from a fresh shell. Now a candidate is saved only after a fresh process imports pandas in a known environment.
PY_FILE = ROOT / "ops" / "python_path"
PY_NEEDS = "import sys, numpy, pandas; sys.exit(0 if int(pandas.__version__.split('.')[0]) >= 2 else 3)"
# RECOVER_RESYNCED and RECOVER_CARRY (relaunch) are not stripped: a tier re-launch of a re-launched run carries them
PY_STRIP = ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP", "PYTHONNOUSERSITE", "PYTHONPLATLIBDIR",
            "HERMES_REEXEC")
PY_NAME = re.compile(r"python3(\.\d+)?")
TOOL_PY_NAME = re.compile(r"python(3(\.\d+)?)?")  # the Hermes tool interpreters are named plain python
TIERS = {1: "a fresh shell", 2: "scripts/py, with PYTHONUSERBASE"}
# Set beside a PYTHONUSERBASE that scripts/py or a tier-2 re-launch added, with the same value. Without it a search
# started under either saw their PYTHONUSERBASE as the shell's own and passed tier-2-only interpreters as tier 1.
USERBASE_MARK = "HERMES_USERBASE_ADDED"
REEXEC_FROM = ""  # the interpreter this run was re-launched from, when it was


def tier_env(tier: int) -> dict:
    """The environment a candidate is verified in. Tier 1 is what a fresh shell gives a job: HOME kept, nothing that
    points one interpreter at another's packages, and no PYTHONUSERBASE that scripts/py added. Tier 2 adds what
    scripts/py sets: PYTHONUSERBASE=/opt/data/.local (where pandas is installed) when the shell has none and the
    directory exists."""
    env = {k: v for k, v in os.environ.items() if k not in PY_STRIP}
    added = env.pop(USERBASE_MARK, "")
    if added and env.get("PYTHONUSERBASE") == added:
        del env["PYTHONUSERBASE"]
    if tier == 2 and not env.get("PYTHONUSERBASE") and (DATA_ROOT / ".local").is_dir():
        env["PYTHONUSERBASE"] = env[USERBASE_MARK] = str(DATA_ROOT / ".local")
    return env


def has_pandas(python: str, tier: int = 1) -> bool:
    """pandas 2 or later and numpy import in a fresh process under tier_env(tier)."""
    if not python or not os.path.isabs(python) or not os.path.isfile(python) or not os.access(python, os.X_OK):
        return False
    try:
        return subprocess.run([python, "-c", PY_NEEDS], env=tier_env(tier), cwd="/", stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def saved_python() -> str:
    try:
        return PY_FILE.read_text(errors="replace").strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def python_candidates() -> list:
    """HERMES_PY first, then the saved choice (so a working one does not flip between runs), this process, every
    python3[.N] on PATH, /usr/local/bin and /usr/bin, the Hermes tool interpreters, then venvs under the repo and
    DATA_ROOT. The globs stay one or two levels deep and never list data/."""
    found = [os.environ.get("HERMES_PY", ""), saved_python(), sys.executable]
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(d)] + ["/usr/local/bin", "/usr/bin"]
    for d in dirs:
        found += sorted(p for p in glob.glob(os.path.join(glob.escape(d), "python3*"))
                        if PY_NAME.fullmatch(os.path.basename(p)))
    found += sorted(p for p in glob.glob("/opt/hermes/tools/*/bin/python*") if TOOL_PY_NAME.fullmatch(os.path.basename(p)))
    for base, patterns in ((ROOT, (".venv", "venv", "*")), (DATA_ROOT, (".venv", "venv", "*", "*/*"))):
        for pattern in patterns:
            found += sorted(glob.glob(os.path.join(glob.escape(str(base)), pattern, "bin", "python3")))
    out = []
    for p in found:
        if p and p not in out:
            out.append(p)
    return out


def find_python() -> tuple:
    """(path, tier) of the first candidate that passes in tier 1 (and in tier 2, which scripts/py runs it in), else
    the first that passes in tier 2; ('', 0) when none does. A tier-1 pass also serves the older prompts that still
    run $(cat ops/python_path) from a fresh shell."""
    candidates = python_candidates()
    same = tier_env(2) == tier_env(1)
    for tier in (1, 2):
        if tier == 2 and same:
            break  # nothing to add: the tier-1 answers stand
        for c in candidates:
            if has_pandas(c, tier) and (tier == 2 or same or has_pandas(c, 2)):
                return c, tier
    return "", 0


def no_python_line() -> str:
    local = DATA_ROOT / ".local"
    return (f"FAIL interpreter: no python imports pandas>=2 and numpy from a fresh shell or with PYTHONUSERBASE={local}"
            f"{'' if local.is_dir() else ' (missing)'}; set HERMES_PY=/path/to/python and rerun; tried "
            f"{', '.join(python_candidates())}")


def pandas_here() -> bool:
    try:
        import numpy  # noqa: F401
        import pandas
        return int(pandas.__version__.split(".")[0]) >= 2
    except Exception:  # noqa: BLE001
        return False


def ensure_interpreter() -> tuple:
    """(interpreter for the jobs, its tier); ('', 0) when no candidate passes.

    When pandas imports in this process the run continues as it is, so the pullers and the daemons it restarts keep
    the environment they were started with. Otherwise it re-launches under the found interpreter, in the environment
    that interpreter passed in. Either way the interpreter returned (and saved) is one a fresh process verified,
    never sys.executable on the strength of an in-process import."""
    global REEXEC_FROM
    REEXEC_FROM = os.environ.pop("HERMES_REEXEC", "")  # popped, so the scripts and daemons this run starts lack it
    found, tier = find_python()
    if pandas_here():
        return found, tier
    if REEXEC_FROM or not found:
        print(no_python_line())
        sys.exit(2)
    os.execve(found, [found] + sys.argv, {**tier_env(tier), "HERMES_REEXEC": sys.executable})


# ---------------------------------------------------------------- secrets
def env_values() -> dict:
    """Values of the REDACTED names, from the process env first, then /opt/data/.env. Used only for redaction and
    auth."""
    out = {}
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    for name in REDACTED:
        if os.environ.get(name):
            out[name] = os.environ[name]
            continue
        for line in lines:
            if line.startswith(name + "="):
                out[name] = line.split("=", 1)[1].strip().strip('"').strip("'")
    return out


def env_presence() -> dict:
    """present / empty / missing per key. Never a value."""
    vals = env_values()
    return {k: ("present" if vals.get(k) else "empty" if k in vals else "missing") for k in KEYS}


def redact(text: str) -> str:
    for v in env_values().values():
        if v and len(v) >= 6:
            text = text.replace(v, "***")
            text = text.replace(base64.b64encode(f"x-access-token:{v}".encode()).decode(), "***")
    return text


# ---------------------------------------------------------------- step runner
def record(name: str, ok: bool, detail: str, **extra) -> dict:
    row = {"step": name, "ok": bool(ok), "detail": redact(str(detail))[:400], **extra}
    STEPS.append(row)
    print(f"{'OK  ' if ok else 'FAIL'} {name:<16} {row['detail']}", flush=True)
    return row


def tail(text: str, n: int = 3) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return " | ".join(lines[-n:])


def summary_line(text: str) -> str:
    """The script's own last SUMMARY line, if it printed one (refresh_coinalyze.py always does)."""
    return next((ln.strip() for ln in reversed((text or "").splitlines()) if ln.startswith("SUMMARY")), "")


def run(name: str, cmd: list, *, timeout: int = 900, retries: int = 0, wait: int = 120,
        retry_if=None, ok_codes=(0,), env: dict | None = None, cwd: Path | None = None) -> dict:
    """Run one committed script; retry while retry_if(output, code) says so. Never raises.

    A step whose last attempt still meets retry_if is a FAIL whatever its exit code: refresh_coinalyze.py used to
    exit 0 after a rate-limit stop, and recording that as OK hid four days of funding, OI, liquidations and
    long/short (2026-12-09 and 12-10)."""
    attempts, code, out = 0, None, ""
    for attempts in range(1, retries + 2):
        try:
            p = subprocess.run(cmd, cwd=str(cwd or ROOT), capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, **(env or {})})
            code, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired as exc:
            # what it printed before the kill says where it hung (macro sat at 900 s for three days, silent). On
            # POSIX the exception carries the raw bytes read so far even under text=True (None when nothing came),
            # and both streams: refresh_coinalyze.py and the tracebacks write to stderr
            partial = "\n".join(s.decode(errors="replace") if isinstance(s, bytes) else (s or "")
                                for s in (exc.stdout, exc.stderr))
            code, out = -9, f"timed out after {timeout}s; last output: {tail(partial, 2) or 'none'}"
        except FileNotFoundError as exc:
            code, out = -2, f"missing: {exc}"
        if retry_if and attempts <= retries and retry_if(out, code):
            time.sleep(wait)
            continue
        break
    gave_up = bool(retry_if and retry_if(out, code))
    why = f" still {'stopped' if code in ok_codes else 'failing'} after the last attempt;" if gave_up else ""
    # the script's SUMMARY goes first: stderr comes after stdout in out, so it can fall out of the tail, and the
    # detail is cut at 400 characters, which refresh_coinalyze.py's 10-symbol request lines alone can fill
    summary = summary_line(out)
    rest = tail("\n".join(ln for ln in (out or "").splitlines() if ln.strip() != summary), 2 if summary else 3)
    shown = " | ".join(s for s in (summary, rest) if s)
    return record(name, code in ok_codes and not gave_up, f"exit {code}, {attempts} attempt(s):{why} {shown}",
                  exit=code, attempts=attempts, gave_up=gave_up)


def script(name: str) -> list:
    return [sys.executable, str(ROOT / "scripts" / name)]


# ---------------------------------------------------------------- git
def git(repo: Path, *args: str, auth: bool = False, timeout: int = 300,
        extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, **(extra_env or {}))
    tok = env_values().get("GITHUB_TOKEN")
    if auth and tok:  # header auth through the environment: never in argv, a URL, a remote or the output
        basic = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    return subprocess.run(["git", "-c", "user.name=Hermes", "-c", "user.email=hermes@local", *args],
                          cwd=str(repo), capture_output=True, text=True, timeout=timeout, env=env)


BOX_LOCAL = ("ops/python_path",)  # box state, gitignored; a checkout that still tracks one stops tracking it here
# The repository's Python: this script, what it imports in-process (code_since.py, push.py, env_token.py,
# repair_git.py, regime_tester/results_io.py) and every script and daemon it starts. A process keeps the code it loaded,
# so a merge that changes any of it leaves this run, and each daemon, on the old code until it starts again. scripts/py
# is not here: a re-launch execs this interpreter directly, so a new launcher takes effect at the next run anyway.
CODE = code_since.CODE


def head(repo: Path | None = None) -> str:
    """The full hash of HEAD, or '' when git cannot say."""
    r = git(repo or ROOT, "rev-parse", "--verify", "-q", "HEAD")
    return r.stdout.strip() if r.returncode == 0 else ""


def code_files(old: str, new: str) -> list | None:
    """The files under CODE that differ between two commits of the research checkout; None when git cannot say."""
    return code_since.code_files(ROOT, old, new)


def untrack_box_local(repo: Path) -> None:
    """Stop tracking box-local files, keeping them on disk. Before a merge, so a GitHub side that dropped one neither
    conflicts (modify/delete) nor deletes the box's copy; before a push, so the push carries the removal.

    `git commit -- <path>` cannot commit a cached deletion while the file exists, and a plain commit would take
    whatever else is staged. So the commit is built from HEAD minus the file in a scratch index, and lands only if
    HEAD has not moved meanwhile; everything else staged stays staged."""
    for p in BOX_LOCAL:
        if git(repo, "cat-file", "-e", f"HEAD:{p}").returncode != 0:
            if git(repo, "ls-files", "--error-unmatch", "--", p).returncode == 0:  # staged, never committed
                r = git(repo, "rm", "-q", "--cached", "-f", "--", p)
                record(f"untrack:{p}", r.returncode == 0, "unstaged; the file stays on disk" if r.returncode == 0
                       else f"git rm --cached failed: {tail(r.stderr)}")
            continue
        scratch = git(repo, "rev-parse", "--git-path", "recover-untrack.index").stdout.strip()
        scratch = scratch if os.path.isabs(scratch) else str(repo / scratch)
        on_scratch = {"GIT_INDEX_FILE": scratch}
        msg = f"recover: stop tracking box-local {p} (kept on disk, gitignored)"

        def must(*args: str, **kw) -> str:
            r = git(repo, *args, **kw)
            if r.returncode != 0:
                raise RuntimeError(f"git {args[0]}: {tail(r.stderr or r.stdout) or f'exit {r.returncode}'}")
            return r.stdout.strip()

        landed = ""
        try:
            # a run killed inside read-tree leaves this lock, and every later run would fail on it; only a recover
            # uses the scratch index, and recover runs under its own lock
            Path(scratch + ".lock").unlink(missing_ok=True)
            head = must("rev-parse", "--verify", "HEAD")
            must("read-tree", head, extra_env=on_scratch)
            must("rm", "-q", "--cached", "-f", "--", p, extra_env=on_scratch)
            new = must("commit-tree", must("write-tree", extra_env=on_scratch), "-p", head, "-m", msg)
            must("update-ref", "-m", msg, "HEAD", new, head)  # refused if HEAD moved since it was read
            landed = new
            must("rm", "-q", "--cached", "-f", "--", p)  # the real index: anything else staged stays staged
            record(f"untrack:{p}", True, f"committed {landed[:10]}: {p} is no longer tracked; the file stays on disk")
        except RuntimeError as exc:
            if landed:  # a commit made from this index before the next run would track the file again
                record(f"untrack:{p}", False, f"committed {landed[:10]}, but the index still lists {p} ({exc}); "
                       "the next run unstages it")
            else:
                record(f"untrack:{p}", False, f"still tracked ({exc}); the next run tries again")
        finally:
            Path(scratch).unlink(missing_ok=True)


OUTBOX = ":(glob)outbox/[0-9]*.md"  # the inbox's answers (scripts/inbox_lib.py), README.md aside
ITEMS = ":(glob)inbox/[0-9]*.md"  # and its items, which come by a merged pull request only


def restore_outbox() -> list:
    """Put every outbox/<id>.md that was written by hand in the research checkout back to HEAD's copy, or away when HEAD
    has none, and return their names. Answers are published straight to GitHub's main and come here by a merge only. A
    model that writes its answer into that file (2026-12-17, found in review) leaves an edit that makes git refuse every
    later merge of main, so no merged pull request would reach the box. What was written is kept in
    ops/inbox_state/strays/. Nothing is touched while a merge is open: its own new answers look the same.
    The same for an inbox/<id>.md drafted or edited here, once it is in the way: GitHub's main has another one under that
    name, or it is staged. A draft that stops no merge stays where it is."""
    if git(ROOT, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        return []
    r = git(ROOT, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", OUTBOX, ITEMS)
    paths = [rec[3:] for rec in r.stdout.split("\0") if rec and (
        rec[3:].startswith("outbox/") or rec[0] not in " ?"
        or git(ROOT, "diff", "--quiet", "HEAD", "origin/main", "--", rec[3:]).returncode == 1)] if r.returncode == 0 else []
    for path in paths:
        full = ROOT / path
        if full.is_file() and not full.is_symlink():
            strays = ROOT / "ops" / "inbox_state" / "strays"
            strays.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(full, strays / f"{full.stem}.{time.time_ns()}.md")
        if git(ROOT, "cat-file", "-e", f"HEAD:{path}").returncode == 0:
            git(ROOT, "checkout", "-q", "HEAD", "--", path)
        else:
            git(ROOT, "rm", "-q", "--cached", "-f", "--ignore-unmatch", "--", path)
            full.unlink(missing_ok=True)
    return paths


def settle_conflicts(repo: Path, keep_local: tuple = ()) -> bool:
    """After a merge of origin/main that stopped: True when every conflict could be settled without a judgement, so the
    merge can be committed. A file in keep_local is generated here: the local build stays. An answer of the inbox
    (OUTBOX) and an item (ITEMS) are GitHub's: a copy committed here by hand gives way."""
    conflicts = git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
    theirs = (git(repo, "diff", "--name-only", "--diff-filter=U", "--", OUTBOX, ITEMS).stdout.split()
              if repo == ROOT else [])
    if not conflicts or not set(conflicts) <= {*keep_local, *theirs}:
        return False
    for path in conflicts:
        if path in theirs and git(repo, "cat-file", "-e", f"MERGE_HEAD:{path}").returncode != 0:
            git(repo, "rm", "-q", "-f", "--", path)  # GitHub's main has no such file any more
            continue
        git(repo, "checkout", "--theirs" if path in theirs else "--ours", "--", path)
        git(repo, "add", "--", path)
    return True


def code_like(path: str) -> bool:
    return path.endswith((".py", ".sh")) or path == "scripts/py"


def tree(repo: Path, commit: str, paths: list) -> dict:
    """{path: (mode, blob)} of those paths in a commit; a path it does not have is not in it."""
    r = git(repo, "ls-tree", "-z", "--full-tree", commit, "--", *paths, extra_env={"GIT_LITERAL_PATHSPECS": "1"})
    rows = (rec.partition("\t") for rec in r.stdout.split("\0") if rec)
    return {path: (meta.split()[0], meta.split()[2]) for meta, _, path in rows}


def put_back_same(repo: Path, skip: tuple = ()) -> list:
    """Before a merge: every tracked file edited here into what origin/main has goes back to HEAD's copy. Returns
    [(path, its bytes or None, its file mode, its index entry or None)], for redo_edits.

    Git refuses a merge over an edited file also when the merge would write the very same bytes. On 2026-12-17 three
    files on the box held edits that a pull request was to bring word for word: from its merge on, no merged code would
    have reached the box. Nothing is lost by this, because the merge brings the same content a moment later, and only
    under these conditions, or the file is left alone like any other edit:
      - only GitHub changed the file since the two sides parted. With a commit of it here as well, the merged file
        would be a third one
      - the file as it lies here, and what is staged of it, are each HEAD's or origin/main's. A third version that was
        staged, or a file mode that neither side has, would be gone
      - a file deleted here goes back too when origin/main has deleted it. One that origin/main deletes and that holds
        an edit here stays
    Not looked at: a symbolic link, an open merge, an untracked file."""
    if git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        return []
    base = git(repo, "merge-base", "HEAD", "origin/main").stdout.strip()
    r = git(repo, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=no", "--ignore-submodules=all")
    edited = [rec[3:] for rec in r.stdout.split("\0") if rec and "U" not in rec[:2] and rec[3:] not in {*skip, *BOX_LOCAL}]
    if not base or not edited:
        return []
    head, main, old = (tree(repo, commit, edited) for commit in ("HEAD", "origin/main", base))
    literal = {"GIT_LITERAL_PATHSPECS": "1"}
    modes = git(repo, "config", "--bool", "core.fileMode").stdout.strip() != "false"  # else git looks at no file's mode
    out = []
    for path in edited:
        full, mine, theirs = repo / path, head.get(path), main.get(path)
        if mine != old.get(path) or theirs == mine or full.is_symlink() or full.is_dir():
            continue
        listed = git(repo, "ls-files", "-s", "-z", "--", path, extra_env=literal).stdout.split("\0")[0].split()
        staged, here, data, mode = (listed[0], listed[1]) if listed else None, None, None, 0
        if full.is_file():
            blob = git(repo, "hash-object", "--", path).stdout.strip()
            data, mode = full.read_bytes(), full.stat().st_mode
            here = (("100755" if mode & 0o100 else "100644") if modes or not (staged or mine) else (staged or mine)[0], blob)

        def kept(entry, mine=mine, theirs=theirs) -> bool:
            """Nothing of this version is lost once the file is origin/main's."""
            if entry in (mine, theirs):
                return True
            return bool(entry and theirs and entry[1] == theirs[1] and entry[0] in (theirs[0], mine[0] if mine else ""))
        # edited on disk into main's copy (a mode that only main changed aside), or only staged as it
        if not kept(here) or not kept(staged) or (here == mine and staged == mine):
            continue
        if mine:
            done = git(repo, "checkout", "-q", "HEAD", "--", path, extra_env=literal).returncode == 0
        else:  # staged as a new file, and origin/main has it
            done = git(repo, "rm", "-q", "--cached", "-f", "--", path, extra_env=literal).returncode == 0
            if done:
                full.unlink(missing_ok=True)
        if done:
            out.append((path, data, mode, staged))
    return out


def redo_edits(repo: Path, put_back: list) -> None:
    """The merge did not come about: every file of put_back_same as it was, on disk and in the index, so the box goes on
    running what it ran."""
    for path, data, mode, staged in put_back:
        full = repo / path
        if data is None:
            full.unlink(missing_ok=True)
        else:
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(data)
            full.chmod(mode & 0o7777)
        if staged:
            git(repo, "update-index", "--add", "--cacheinfo", f"{staged[0]},{staged[1]},{path}")
        else:
            git(repo, "update-index", "--force-remove", "--", path)


def sync(name: str, repo: Path, keep_local: tuple = ()) -> None:
    """Fetch origin and merge origin/main. Local edits to tracked files are committed first so nothing is lost;
    for files in keep_local a conflicting hunk keeps the local side (generated files only), and the inbox's answers and
    items are always GitHub's (restore_outbox, settle_conflicts). An edit that origin/main has word for word makes way
    for the merge (put_back_same). Any other conflict aborts."""
    if not (repo / ".git").exists():
        record(f"sync:{name}", False, f"{repo} is not a git checkout")
        return
    f = git(repo, "fetch", "origin", "main", auth=True)
    if f.returncode != 0:
        record(f"sync:{name}", False, f"fetch failed: {tail(f.stderr)} (is GITHUB_TOKEN in {ENV}?)")
        return
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != "main":
        record(f"sync:{name}", False, f"{repo} is on {branch!r}, not main; not merged")
        return
    put_back = []
    if repo == ROOT:
        untrack_box_local(repo)
        put_back = restore_outbox()
    dirty = [ln[3:] for ln in git(repo, "status", "--porcelain", "--untracked-files=no",
                                  "--ignore-submodules=all").stdout.splitlines() if ln.strip()]
    mine = [p for p in keep_local if p in dirty]
    if mine:  # only the generated files this script owns are committed; other edits stay uncommitted
        git(repo, "commit", "-q", "-m", f"recover: {', '.join(mine)} before sync", "--", *mine)
    same = put_back_same(repo, keep_local)
    names = [row[0] for row in same]
    edits = [p for p in dirty if p not in mine]
    dirty = [p for p in edits if p not in names]
    # the detail is cut at 400 characters, so code edits go first and the full list goes in its own field:
    # a code file edited on the box changes what every run computes and must never be cut off the record
    code = [p for p in dirty if code_like(p)]
    left = (f"{len(dirty)} uncommitted edits left as they were, code first: {code + [p for p in dirty if p not in code]}"
            if dirty else "uncommitted edits left as they were: none")
    if put_back:
        left = f"{put_back} written by hand here, put back (copies in ops/inbox_state/strays); {left}"
    if names:  # first: it is why these files are no edits any more
        left = f"{len(names)} file(s) edited here into what origin/main has, put back to HEAD for the merge: {names}; {left}"
    behind = git(repo, "rev-list", "--count", "HEAD..origin/main").stdout.strip() or "?"
    ahead = git(repo, "rev-list", "--count", "origin/main..HEAD").stdout.strip() or "?"
    m = git(repo, "merge", "--no-edit", "origin/main")
    if m.returncode != 0 and settle_conflicts(repo, keep_local):
        m = git(repo, "commit", "-q", "--no-edit")
    if m.returncode != 0:
        conflicts = git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
            git(repo, "merge", "--abort")
        if same:
            redo_edits(repo, same)
            left = left.replace(" put back to HEAD for the merge:", " put back for the merge and, as it failed, edited again:")
        record(f"sync:{name}", False, f"merge with origin/main failed ({conflicts or tail(m.stdout + m.stderr)}); "
               f"aborted; {left}", uncommitted=edits, uncommitted_code=[p for p in edits if code_like(p)],
               same_as_github=names)
        return
    record(f"sync:{name}", True, f"was {behind} behind and {ahead} ahead of origin; merged; {left}",
           behind=behind, ahead=ahead, uncommitted=dirty, uncommitted_code=code, same_as_github=names)


# ---------------------------------------------------------------- re-launch on merged code
# Set by relaunch() for the one process it execs, read and removed by relaunched(). RESYNCED holds <old>..<new>: the
# syncs and the disk, keys and git checks are done and HEAD moved to new code, so the new process does none of them
# again and never re-launches (at most one re-launch per run, never a loop). CARRY holds the steps recorded before
# the re-launch, how HEAD moved, the fd of the held recover.lock and the interpreter a tier re-launch came from, so
# the record is whole and the lock never let go.
RESYNCED = "RECOVER_RESYNCED"
CARRY = "RECOVER_CARRY"
# What recover.py prints for --relaunch-protocol when it takes over a run handed to it as above. One without the flag
# (an older recover.py, a revert of this say) would open recover.lock anew once exec'd, find it held by the very fd it
# inherited, print 'another recover is running' and do nothing; so it is not exec'd. Change the number with the carry.
PROTOCOL = "recover relaunch protocol 1"
SELF = Path(__file__).resolve()


def relaunch(before: str, lock, argv=None, synced: str | None = None) -> None:
    """After the syncs and the git check, before any daemon or refresh step: when HEAD moved from `before` (the commit
    this process loaded its code from) and the move changed CODE, replace this process with a fresh one of the
    recover.py now on disk, same interpreter, same arguments, same environment plus RESYNCED and CARRY. Returns only
    when it did not re-launch. Nothing before this point is done twice: the new process carries the steps so far,
    goes on from the registry check, and keeps the lock (its fd is inherited across the exec).

    synced: HEAD right after the research sync. A move after it came from the git check, whose repair can point the
    branch at GitHub's (a reset, not a merge), and the lines say so.

    A recover.py on disk that cannot start, or that does not take over a handed-over run (PROTOCOL), is not exec'd:
    a FAIL relaunch step, and this run goes on with the code it started with rather than dying with no record or
    doing nothing."""
    after = head()
    if not before or not after or before == after:
        return
    files = code_files(before, after)
    if files == []:
        return  # results, data or docs only: the code this process loaded is still the checkout's
    synced = synced or after
    how = "merged" if synced == after else "git repair moved" if synced == before else "merged and git repair moved"
    rng, count = f"{before[:7]}..{after[:7]}", "?" if files is None else str(len(files))
    what = f"{how} {rng} with code changes to {count} files"
    try:  # stdlib only and read only, like --last: it proves the file compiles, imports and parses its arguments
        p = subprocess.run([sys.executable, str(SELF), "--relaunch-protocol"], cwd=str(ROOT), capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
        out = (p.stdout or "") + (p.stderr or "")
        takes = p.returncode == 0 and PROTOCOL in (p.stdout or "").splitlines()
        # argparse refuses a flag it does not know with exit 2: that recover.py starts, it is just older
        starts = p.returncode == 0 or (p.returncode == 2 and "unrecognized arguments" in out)
        why = f"exit {p.returncode}: {tail(out, 2)}"
    except Exception as exc:  # noqa: BLE001
        takes, starts, why = False, False, f"{type(exc).__name__}: {exc}"
    if not takes:
        record("relaunch", False, f"{what}, but recover.py at {after[:7]} " + (
            "does not take over a re-launched run (an older recover.py, a revert say); this run goes on with the code "
            "it started with; run recover.py again" if starts else
            f"does not start ({why}); this run goes on with the code it started with; run recover.py again once a fix "
            "is merged"))
        return
    fd = lock.fileno() if hasattr(lock, "fileno") else None
    carry = {"steps": [s for s in STEPS if s.get("step") != "interpreter"], "lock_fd": fd,
             "reexec_from": REEXEC_FROM or None, "how": how, "count": count, "files": (files or [])[:30],
             "to": after[:7]}
    args = sys.argv[1:] if argv is None else list(argv)
    print(f"relaunch: {what}; re-launching recover.py on {after[:7]}", flush=True)
    try:
        if fd is not None:
            os.set_inheritable(fd, True)  # the flock belongs to the open file, which the exec keeps open
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, [sys.executable, str(SELF), *args],
                  {**os.environ, RESYNCED: rng, CARRY: json.dumps(carry, default=str)})
    except OSError as exc:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.set_inheritable(fd, False)
        record("relaunch", False, f"{what}, but the re-launch failed ({exc}); this run goes on with the code it "
               "started with; run recover.py again")


def relaunched() -> dict:
    """What relaunch() handed this process: {} for a run that was not re-launched. Read after ensure_interpreter, so
    a tier re-launch of the re-launched process still carries it; removed from the environment, so the scripts and
    daemons this run starts never see it."""
    global REEXEC_FROM
    rng, raw = os.environ.pop(RESYNCED, ""), os.environ.pop(CARRY, "")
    if not rng:
        return {}
    try:
        carry = json.loads(raw) if raw else {}
    except ValueError:
        carry = {}
    carry = carry if isinstance(carry, dict) else {}
    # the tier re-launch's source, which HERMES_REEXEC would carry only by also blocking a needed tier re-launch here
    REEXEC_FROM = REEXEC_FROM or str(carry.get("reexec_from") or "")
    return {**carry, "range": rng}


# ---------------------------------------------------------------- checks
def dir_size(path: Path) -> int:
    total = 0
    for dirpath, _, files in os.walk(path, onerror=lambda e: None):
        for fn in files:
            try:
                total += os.lstat(os.path.join(dirpath, fn)).st_size
            except OSError:
                pass
    return total


def check_disk() -> None:
    target = DATA_ROOT if DATA_ROOT.exists() else ROOT
    du = shutil.disk_usage(target)
    pct = 100 * du.used / du.total
    big = []
    for base in (ROOT, ROOT / "data", ROOT / "results", ROOT / "ops", Path("/tmp")):
        if not base.exists():
            continue
        for child in base.iterdir():
            if child.is_dir() and not child.is_symlink() and child.name != ".git":
                big.append((dir_size(child), str(child)))
    big.sort(reverse=True)
    top = ", ".join(f"{p.replace(str(ROOT) + '/', '')} {s / 1e9:.1f}G" for s, p in big[:8])
    record("disk", pct < 80, f"{target} {pct:.0f}% used, {du.free / 1e9:.1f}G free; largest: {top}",
           used_pct=round(pct, 1), largest=[[p, s] for s, p in big[:15]])


def check_env() -> None:
    pres = env_presence()
    record("keys", all(v == "present" for v in pres.values()), ", ".join(f"{k} {v}" for k, v in pres.items()), keys=pres)


def read_json(path: Path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def write_json_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    if tmp.stat().st_size < 2:
        raise OSError("write came out empty")
    tmp.replace(path)


def check_registry() -> None:
    reg, default = read_json(REG), read_json(DEFAULT_REG)
    reg_ok = isinstance(reg, dict) and len(reg) > 0
    def_ok = isinstance(default, dict) and len(default) > 0
    if not reg_ok and def_ok:
        write_json_atomic(REG, default)
        record("registry", True, f"ops/daemons.json was {'empty' if reg == {} else 'unreadable or missing'}; restored {len(default)} daemons from ops/daemons.default.json")
    elif reg_ok and not def_ok:
        write_json_atomic(DEFAULT_REG, reg)
        record("registry", True, f"{len(reg)} daemons registered; wrote ops/daemons.default.json (commit it)")
    elif reg_ok:
        added = sorted(set(reg) - set(default))
        if added:
            write_json_atomic(DEFAULT_REG, {**default, **reg})
        record("registry", True, f"{len(reg)} daemons registered; default holds {len(default)}" + (f", added {added}" if added else ""))
    else:
        record("registry", False, "ops/daemons.json is empty and there is no default: register each daemon with "
               "procmgr.py register NAME -- CMD (the scripts are in scripts/*daemon*.py and scheduler.py), then rerun")


def daemon_rows() -> list:
    """procmgr status, one dict per registered daemon (lines that are not JSON skipped)."""
    p = subprocess.run(script("procmgr.py") + ["status"], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    rows = []
    for ln in (p.stdout or "").splitlines():
        try:
            row = json.loads(ln)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def restart_due(row: dict) -> bool:
    """supervise()'s rule: a live daemon is restarted when code changed since it started (procmgr's stale_code, from
    code_since.stale; never set for a daemon with no version file, '?'). The supervisor and the scheduler too: until
    2026-12-17 they were restarted whenever HEAD moved, because they import procmgr and hourly_health once, but both
    files are in CODE, and this run's own commits of results move HEAD every time."""
    return bool(row.get("stale_code")) and not row.get("disabled")


def code_after_push(since: str) -> str:
    """Code that reached the checkout after the daemons were restarted and the refresh began on `since`: the merge
    before a rejected push, or the git repair after a push that failed on a damaged object. Returns the number of such
    commits ('' when none) and records a FAIL naming the files and the code of the daemons the next run restarts.

    CODE is the set supervise() restarts on, whichever script changed: the daemons import more than their own file, and
    this run built the page with the code from before, so any of it is reported. Reported, not acted on: this process
    is the code from before that merge, so restarting daemons onto code it never loaded would repeat 2026-12-17 one
    step later; the next run re-launches on it, restarts the daemons through supervise() and rebuilds the page with
    it. Until then the daemons run what they ran before."""
    now = head()
    if not since or not now or since == now:
        return ""
    files = code_files(since, now)
    if files == []:
        return ""
    n = git(ROOT, "rev-list", "--count", f"{since}..{now}", "--", *CODE).stdout.strip() or "?"
    shown = "unknown files, git diff failed" if files is None else \
        ", ".join(files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else "")
    try:
        rows = daemon_rows()
    except Exception:  # noqa: BLE001 - the report must not cost the record
        rows = []
    stale = [r for r in rows if restart_due(r)]  # the ones the next run restarts: a version '?' is never among them
    versions = sorted({str(r.get("version")) for r in stale})
    runs = f"daemons run {', '.join(versions)}" if versions else "no running daemon is on the older code"
    record("code_after_push", False, f"{n} commits with code arrived during this run ({shown}); {runs}; "
           "run recover.py again",
           commits=n, files=files, since=since[:7], head=now[:7], stale_daemons=[r.get("name") for r in stale])
    return n


def daemons_step(rows: list) -> tuple:
    """(ok, detail, extra) of the daemons step from procmgr status rows. blocked: the lock is held by a process that is
    not the daemon (procmgr lock 'orphan'), so supervise cannot start it and kills nothing. held: the lock is held by a
    process procmgr cannot name, and supervise counts the daemon as running. dead: nothing holds it. On 2026-12-17
    status said dead while supervise saw the lock held, and nothing said which."""
    live = [r for r in rows if not r.get("disabled")]
    alive = [r.get("name") for r in rows if r.get("alive")]
    blocked = [r for r in live if r.get("lock") == "orphan"]
    held = [r.get("name") for r in live if r.get("lock") == "held" and not r.get("alive")]
    dead = [r.get("name") for r in live if not r.get("alive") and r not in blocked and r.get("name") not in held]
    detail = f"{len(alive)} alive; dead: {dead or 'none'}"
    if blocked:
        detail += "; blocked: " + "; ".join(r.get("holder_note") or f"{r.get('name')} lock held by pid "
                                            f"{r.get('holder_pid')}" for r in blocked) + " (not started, not killed)"
    if held:
        detail += (f"; lock held by a process procmgr cannot name: {held} (supervise counts them as running; see "
                   f"holder_note in procmgr status)")
    # the holder's command line reaches the committed record: masked here too, as the detail is by record()
    extra = {"alive": alive, "dead": dead, "held": held,
             "blocked": {r.get("name"): {"pid": r.get("holder_pid"), "cmd": redact(str(r.get("holder_cmd") or ""))
                                         or None} for r in blocked}}
    return not dead and not blocked and not held, detail, extra


def supervise() -> None:
    run("supervise", script("procmgr.py") + ["supervise"], timeout=180)
    rows = daemon_rows()
    ok, detail, extra = daemons_step(rows)
    record("daemons", ok, detail, **extra)
    # a long-running daemon keeps the code it started with until restarted, so after a merge restart every one that
    # started before code changed (restart_due); a commit of results alone restarts nothing
    for r in rows:
        if restart_due(r):
            run(f"restart:{r['name']}", script("procmgr.py") + ["restart", r["name"]], timeout=120)


# ---------------------------------------------------------------- refresh and rebuild
def panel_end() -> str | None:
    try:
        import pandas as pd
        p = pd.read_csv(ROOT / "data" / "panel.csv", index_col=0, parse_dates=True)
        return str(p.dropna(subset=["btc_price"]).index.max().date())
    except Exception:  # noqa: BLE001
        return None


def panel_fresh(pe: str | None) -> bool:
    return pe is not None and (datetime.now(timezone.utc).date() - datetime.fromisoformat(pe).date()).days <= MAX_PANEL_AGE


def record_panel_end(before: str | None = None) -> None:
    pe = panel_end()
    record("panel_end", panel_fresh(pe), f"panel ends {pe}" + ("" if before is None else f" (was {before})")
           + ("" if panel_fresh(pe) else f"; more than {MAX_PANEL_AGE} days old"), panel_end=pe)


def refresh() -> None:
    """Pull, build and assemble, in this order (contract C8). Each step runs on its own: a FAIL never stops the next."""
    # refresh_coinalyze.py paces itself and waits for its own lock, so no retries here; its deadline counts from its
    # start, lock wait included. Exit 75 (work left: vendor 429 or budget, deadline, or another copy holding the lock)
    # is a FAIL, and its SUMMARY line says what is behind
    run("coinalyze", script("refresh_coinalyze.py") + ["--deadline", "1080", "--wait-lock", "900"], timeout=1500)
    # exit 3 is a shape guard refusing the vendor's rows (backlog N10): the same rows come back after 90 s
    run("laevitas", script("laevitas_refresh.py"), timeout=1800, retries=1, wait=90,
        retry_if=lambda o, c: c not in (0, 3) and "missing" not in (o or "").lower())
    before = panel_end()
    run("panel", [sys.executable, "-m", "regime_tester.panel"], timeout=600)
    record_panel_end(before)
    run("heat", script("rebuild_dashboard.py"), timeout=900)
    # the newest heat day's forecast row into research/ledger.csv (box-only, written tmp, synced and renamed), before
    # data_json scores the ledger onto the page
    run("ledger", script("append_ledger.py"), timeout=120)
    run("data_json", script("build_data_json.py"), timeout=900)
    run("derivatives_key", script("build_derivatives_key.py"), timeout=600)
    run("heat_stats", script("build_heat_stats.py"), timeout=600, ok_codes=(0, 3))  # 3: panel stale, said above
    # 2: a source failed and its last good file is recent. 3: a series has had no print for more than 5 business days,
    # a FAIL. Either way its SUMMARY, first in the detail, gives every series' last print and age
    run("macro", script("macro_pull.py"), timeout=900, ok_codes=(0, 2))
    run("ls_board", script("alt_ls_board.py") + ["--mode", "xs"], timeout=1800)
    # the breadth key, rebuilt daily from data/panel_xs; exit 3 (no complete day, or THIN-BREADTH: fewer than half the
    # names have a full 50-day window, as after a panel_xs hole) writes nothing and is a FAIL, the last key stays
    run("internals", script("internals.py"), timeout=300)
    # the whole risk card from one walk of today's panel, so the push below carries it for panel_end; exit 3 is a
    # card whose parts disagree (RISK-CARD-REFUSED), nothing written. score_r2.py at 06:48 runs the same build again
    run("risk", script("build_risk.py"), timeout=600)
    # the paper desk, after the board whose list and history test it shows and before its key goes on the page. 75: it
    # waits for something, or the scheduler's :50 run is at work. 2 and 3 are FAILs: ops/RUNBOOK.md, "The paper desk"
    run("desk", script("desk_run.py"), timeout=900, ok_codes=(0, 75))
    # the open week's baskets at live prices, from the ledger and the board just written, and after the desk, so that a
    # list it froze in this run is said to be frozen; the push carries the key in data.json, and the scheduler's :10
    # slot puts the same key on GitHub each hour (ops/RUNBOOK.md, "The long/short book on the page"). No --push here:
    # this run holds the lock that one takes
    run("ls_live", script("ls_live.py"), timeout=300)
    run("assemble", script("assemble_dashboard.py") + ["--no-push"], timeout=300)  # commit_and_push pushes it


def push_attempt(name: str) -> tuple:
    """scripts/push.py's push() for one repo. (ok, detail, stderr): the detail carries the last lines of git's stderr
    (redacted when recorded); the whole stderr is returned for git_damaged only and never recorded."""
    sys.path.insert(0, str(ROOT / "scripts"))
    err = io.StringIO()
    try:
        import push as pushmod
        with contextlib.redirect_stderr(err):
            line = pushmod.push(name)
        return True, str(line), err.getvalue()
    except SystemExit as exc:
        return False, f"{exc} {tail(err.getvalue())}", err.getvalue()
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc} {tail(err.getvalue())}", err.getvalue()


def push_repo(name: str) -> tuple:
    """push_attempt without the stderr: (ok, detail)."""
    return push_attempt(name)[:2]


GIT_DAMAGE = ("empty", "corrupt", "unable to read", "bad object", "invalid object", "missing blob", "missing tree",
              "loose object", "inflate", "unable to unpack")


def git_damaged(repo: Path, stderr: str) -> bool:
    """A failed push that a damaged object store explains: git's words for it anywhere in the push's stderr, or an
    empty loose object in the checkout. The whole stderr, not the detail's tail: a push that cannot read an object
    names it first ('object file ... is empty', 'unable to read <sha>') and ends with 'remote rejected (unpacker
    error)' and 'failed to push some refs', so the last three lines (all the detail keeps) do not carry it."""
    if any(w in (stderr or "").lower() for w in GIT_DAMAGE):
        return True
    try:
        import repair_git
        return bool(repair_git.empty_objects(repo))
    except Exception:  # noqa: BLE001 - a failed look is not damage; the merge-and-retry path still runs
        return False


def run_repair(name: str, repo: Path) -> tuple:
    """scripts/repair_git.py's repair on one checkout, its lines captured. (ok, last lines). It never raises: a fetch
    past its timeout or a refused quarantine move is a FAIL with its message, and the steps after it still run."""
    out = io.StringIO()
    try:
        import repair_git
        with contextlib.redirect_stdout(out):
            ok = repair_git.repair(name, repo)
        return bool(ok), tail(out.getvalue(), 3)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:160]}; {tail(out.getvalue(), 2) or 'no step finished'}"


def check_git(repair: bool) -> None:
    """An empty loose object in the dashboard checkout (2026-12-13) failed every push for two days while the box was
    current. Look for one in each checkout (cheap: file sizes only) and, when repair is set, run scripts/repair_git.py's
    repair on that checkout, which never resets work that is not the box's own. Without repair (--check) nothing is
    written. A failure here is recorded and the run goes on."""
    for name, repo in (("research", ROOT), ("dashboard", DASH)):
        if not (repo / ".git").exists():
            continue
        try:
            import repair_git
            empty = repair_git.empty_objects(repo)
        except Exception as exc:  # noqa: BLE001 - e.g. an object file renamed by a concurrent git write mid-scan
            record(f"git:{name}", False, f"could not look for empty loose objects: {type(exc).__name__}: {exc}")
            continue
        if not empty:
            record(f"git:{name}", True, "no empty loose object")
        elif not repair:
            record(f"git:{name}", False, f"{len(empty)} empty loose object(s); run sh scripts/py scripts/repair_git.py --repair")
        else:
            ok, how = run_repair(name, repo)
            record(f"git:{name}", ok, f"{len(empty)} empty loose object(s); repair: {how}")


DIGEST = "_regime-daily-digest.json"
DIGEST_WRITERS = ("scripts/write_daily_digest.py", "scripts/record_daily_digest.py")
# Tokens known by their shape, whatever name they have in the env file: GitHub, Telegram bot, 'sk-' and 'xai-' API keys,
# Fly.io. No ordinary word in a digest looks like one (a job name, a path, a hash and a time do not).
TOKEN_SHAPE = re.compile(r"\b(?:gh[oprsu]|github_pat)_[A-Za-z0-9_]{16,}|(?<!\d)\d{6,}:[A-Za-z0-9_-]{30,}"
                         r"|\b(?:sk|xai)-[A-Za-z0-9_-]{20,}|\bf[mo]\d[a-z]?_[A-Za-z0-9+/=_-]{16,}")


def research_files(today: str) -> list:
    """The research files a run on `today` may commit. repair_git.box_owned('research') must cover every one, or a
    git repair refuses to reset over a recovery commit GitHub lacks (a test checks this)."""
    # reports/heat_data.json is tracked and only the box can build it (the heat step): committed here, so the box
    # copy never sits dirty and a later merge cannot be refused over it
    # results/<date>_l10_refresh.json is the record of laevitas_refresh.py (recover's laevitas step and the 05:37
    # slot, merged across the day's runs); the N10 notice cites it, so it goes to GitHub with the run's record.
    # commit_research adds an earlier day's left behind (l10_records)
    # results/<date>_regime-daily-digest.json is the 07:30 digest's record: on GitHub it shows an outside check that the
    # digest ran. The daily refresh is at 06:35, so the digest is usually committed by the next day's (digest_records)
    # the LS2 study's records, its weekly ledger and the paper desk's files: targets that are on GitHub before their entry
    # close are what shows that nothing was filled in afterwards. desk_records adds an earlier day's
    day = date.fromisoformat(today)
    monday = day - timedelta(days=(day.weekday() - 1) % 7 + 1)  # the last one that is over, whose list is frozen by now
    return [f"results/{today}_recover.json", f"results/{today}_ls_board.json", "results/ls_ledger.csv",
            f"results/{today}_risk_daily.json", f"results/{today}_l10_refresh.json", f"results/{today}{DIGEST}",
            f"results/{today}_ls2_gates.json", f"results/{today}_ls2_score.json", "results/ls2_ledger.csv",
            f"results/desk_targets/{monday}.json", "results/desk_trades.csv", "results/desk_positions.csv",
            "results/desk_nav.csv", "ops/daemons.default.json", "reports/heat_data.json"]


def l10_records() -> list:
    """Every day's results/<date>_l10_refresh.json on the box. An earlier day's can be left uncommitted: a run past
    midnight commits under the new date, and the 2026-12-17 one, which the N10 notice cites, was written by a
    recover.py that did not commit it. git add of one already committed and unchanged adds nothing."""
    return sorted(f"results/{f.name}" for f in (ROOT / "results").glob("*_l10_refresh.json") if f.is_file())


def digest_records() -> list:
    """Every day's results/<date>_regime-daily-digest.json on the box that may be committed. None reached GitHub from
    2026-10-29 to 2026-12-17: nothing committed them.

    What the two digest scripts write is this repository's own: the heat numbers, daemon names and states, counts of
    cron runs by job name (no prompt and no delivery target), headings of research/log.md, the last recover record's
    outcome, and write_result's stamp. But a model runs the job, so a file goes out only as a script wrote it:
      - one that neither script stamped (all from before 2026-11-22), or that cannot be read, stays on the box;
      - one changed since, whose payload no longer has the hash in its stamp, stays too, and a digest_record line names
        it: an outside check would otherwise take the missing file for a digest that did not run;
      - one that holds a secret stays and is a FAIL step. A secret is the value of a REDACTED name or anything shaped
        like a token (TOKEN_SHAPE). A key with neither, under another name in the env file, is not recognised.
    The hash covers the payload, not the stamp, and shows an edit, not a forgery: whoever recomputes it passes."""
    out, changed, files = [], [], sorted((ROOT / "results").glob(f"*{DIGEST}"))
    if not files:
        return out
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from regime_tester.results_io import payload_sha256
    except ImportError as exc:
        record("digest_record", False, f"no digest committed, its hash cannot be checked: {exc}")
        return out
    for f in files:
        try:
            text = f.read_text()
            payload = json.loads(text)
            stamp = payload.pop("provenance", None)
        except (OSError, ValueError, AttributeError, TypeError):  # cut short, or not an object
            continue
        if not isinstance(stamp, dict) or stamp.get("script") not in DIGEST_WRITERS:
            continue
        intact = False
        with contextlib.suppress(ValueError):  # a NaN: write_result never writes one
            intact = stamp.get("payload_sha256") == payload_sha256(payload)
        if redact(text) != text or TOKEN_SHAPE.search(text):
            record("digest_record", False, f"results/{f.name} holds a key or token (a value in {ENV}, or the shape of "
                   "one); not committed, tell the owner")
        elif intact:
            out.append(f"results/{f.name}")
        else:
            changed.append(f.name)
    if changed:  # not a failure of this run, and the file stays: a FAIL here would come back every day
        record("digest_record", True, f"{len(changed)} left on the box, changed after the script wrote it: "
               + ", ".join(reversed(changed)))
    return out


DESK_RECORDS = ("*_ls2_gates.json", "*_ls2_score.json", "desk_targets/*.json")  # in results/


def desk_records() -> list:
    """Every day's LS2 gates and score record and every frozen week of the paper desk on the box, as they were written. The
    study runs at 02:12 and the desk every hour, so a run may well find one of an earlier day, or one written while it
    worked past midnight.

    One that was changed since it was written stays on the box and is a FAIL: GitHub's copy is what the runbook puts back,
    and a changed one committed over it would take that away. So does one that cannot be read."""
    files = sorted(f for pattern in DESK_RECORDS for f in (ROOT / "results").glob(pattern) if f.is_file())
    out, changed = [], []
    if not files:
        return out
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from regime_tester.results_io import payload_sha256
    except ImportError as exc:
        record("desk_record", False, f"no LS2 or desk record committed, its hash cannot be checked: {exc}")
        return out
    for f in files:
        good = False
        with contextlib.suppress(OSError, ValueError, KeyError, AttributeError, TypeError):
            payload = json.loads(f.read_text())
            good = payload.pop("provenance")["payload_sha256"] == payload_sha256(payload)
        (out if good else changed).append(f"results/{f.relative_to(ROOT / 'results')}")
    if changed:
        record("desk_record", False, f"{len(changed)} changed after it was written, not committed: {', '.join(changed)}; "
               "ops/RUNBOOK.md, The paper desk, says how to put GitHub's copy back")
    return out


def commit_research(label: str, pe: str | None) -> None:
    """Commit only the files this run wrote, an earlier day's l10 record, the digest's records and those of the LS2 study
    and the paper desk (ops/python_path is box state and is never committed)."""
    today = datetime.now(timezone.utc).date().isoformat()
    by_hash = digest_records() + desk_records()  # these only as a script wrote them, today's too
    checked = (DIGEST, "_ls2_gates.json", "_ls2_score.json")
    mine = [m for m in research_files(today) if (ROOT / m).exists() and not m.endswith(checked)
            and not m.startswith("results/desk_targets/")]
    mine += [m for m in l10_records() + by_hash if m not in mine]
    if mine:
        git(ROOT, "add", "-f", "--", *mine)
        if git(ROOT, "diff", "--cached", "--name-only", "--", *mine).stdout.strip():
            git(ROOT, "commit", "-q", "-m", f"{label}: recovery record, panel_end {pe}", "--", *mine)


def commit_and_push(label: str) -> None:
    pe = panel_end()
    # dashboard: data.json only
    if (DASH / ".git").exists():
        git(DASH, "add", "--", "data.json")
        c = git(DASH, "commit", "-q", "-m", f"{label}: data panel_end {pe}", "--", "data.json")
        if git(DASH, "status", "--porcelain", "--", "data.json").stdout.strip():
            record("commit:dashboard", False, f"data.json not committed: {tail(c.stdout + c.stderr)}")
    # research: only the files this run wrote
    commit_research(label, pe)
    if (ROOT / ".git").exists():
        untrack_box_local(ROOT)
    # each repo on its own, so a rejected research push cannot stop the dashboard push; a rejection usually means
    # GitHub has commits the box lacks (merged pull requests), so merge them once and retry
    for name, repo, keep in (("dashboard", DASH, ("data.json",)), ("research", ROOT, ())):
        if not (repo / ".git").exists():
            record(f"push:{name}", False, f"{repo} is not a git checkout")
            continue
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != "main":
            record(f"push:{name}", False, f"{repo} is on {branch!r}, not main; push.py pushes HEAD:main, so not pushed")
            continue
        ok, detail, err = push_attempt(name)
        if not ok and git_damaged(repo, err):  # one repair, one push: no loop
            fixed, how = run_repair(name, repo)
            record(f"repair:{name}", fixed, how)
            if fixed:
                # a repair that pointed the branch at origin/main dropped the local commits of the box's own files and
                # kept them in the working tree: commit them again, the same named files and nothing else
                if name == "dashboard":
                    git(DASH, "add", "--", "data.json")
                    git(DASH, "commit", "-q", "-m", f"{label}: data panel_end {pe} (after a git repair)", "--", "data.json")
                else:
                    commit_research(f"{label} (after a git repair)", pe)
                ok, detail = push_repo(name)
                detail = f"after the repair: {detail}"
        if not ok:
            sync(name, repo, keep_local=keep)
            ok, detail = push_repo(name)
            detail = f"after merging origin: {detail}"
        record(f"push:{name}", ok, detail)


def launch_env() -> dict:
    """How this run's interpreter reached pandas, so the box's own records show what a venv did. Path variables and
    flags only, never a key."""
    import site
    userbase = os.environ.get("PYTHONUSERBASE")
    return {"pythonpath_set": bool(os.environ.get("PYTHONPATH")), "pythonuserbase": userbase,
            "pythonuserbase_added": bool(userbase) and os.environ.get(USERBASE_MARK) == userbase,  # not the shell's
            "home": os.environ.get("HOME"), "enable_user_site": site.ENABLE_USER_SITE,
            "venv": sys.prefix != sys.base_prefix, "relaunched_from": REEXEC_FROM or None}


def write_record(mode: str, interpreter: str, tier: int) -> str:
    payload = {"mode": mode, "interpreter": sys.executable, "jobs_python": interpreter or None,
               "jobs_python_tier": tier or None, "launch_env": launch_env(), "panel_end": panel_end(),
               "steps": STEPS, "written_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        sys.path.insert(0, str(ROOT))
        from regime_tester.results_io import write_result
        inputs = [p for p in ("data/panel.csv", "ops/daemons.json") if (ROOT / p).exists()] or ["scripts/recover.py"]
        return str(write_result("recover", payload, inputs=inputs))
    except Exception as exc:  # noqa: BLE001 - the record must not be lost because the stamp failed
        out = ROOT / "results" / f"{datetime.now(timezone.utc).date().isoformat()}_recover.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(out, {**payload, "unstamped_reason": str(exc)[:200]})
        return str(out)


def push_record(path: str, mode: str) -> tuple:
    """Commit the record that now carries the push steps, alone, and push research once more. (ok, detail); the
    outcome goes only to the log and the SUMMARY line, since a record cannot contain the push that carries it."""
    rel = os.path.relpath(path, ROOT)
    git(ROOT, "add", "-f", "--", rel)
    c = git(ROOT, "commit", "-q", "-m", f"recover {mode}: record with push results", "--", rel)
    if c.returncode != 0:
        return False, f"not committed: {tail(c.stdout + c.stderr)}"
    return push_repo("research")


def save_python_path(interpreter: str) -> None:
    """ops/python_path, written only when it changes and atomically: scripts/py and the older prompts read it, so a
    file truncated by a full disk would cost every job a search (or, under an older prompt, the job)."""
    try:
        PY_FILE.parent.mkdir(parents=True, exist_ok=True)
        if saved_python() == interpreter:
            return
        tmp = PY_FILE.with_name(f"python_path.{os.getpid()}.tmp")
        with open(tmp, "w") as fh:
            fh.write(interpreter + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(PY_FILE)
    except OSError:
        pass


LOG = ROOT / "ops" / "logs" / "recover.log"
START = "== recover --refresh start"


def last_run() -> str:
    """The SUMMARY of the last background run, or its last line when it ended without one (a crash shows)."""
    if not LOG.exists():
        return "none yet"
    seg = [ln for ln in LOG.read_text(errors="replace").rsplit(START, 1)[-1].splitlines() if ln.strip()]
    sums = [ln for ln in seg if ln.startswith("SUMMARY")]
    if sums:
        return sums[-1]
    return f"no SUMMARY (still running or crashed); last line: {seg[-1][:160]}" if seg else "none yet"


def spawn_background(by: str) -> str:
    """Start recover.py --refresh detached (its own session, output in ops/logs/recover.log) and return at once.
    A refresh with vendor retries can take longer than an agent's tool call lives; the next hourly run reports it."""
    previous = last_run()
    held = take_lock()
    if held is None:
        return f"not started: a recover is already running (ops/locks/recover.lock); its log so far: {previous}"
    held.close()  # released: the child takes it for the whole run, retrying for 30 s so this gap cannot lose it
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as out:
        out.write(f"{START} {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} by {by}\n")
        out.flush()
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--refresh", "--lock-wait", "30"],
                             cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    return f"started recover --refresh in the background, pid {p.pid}, log ops/logs/recover.log; previous run: {previous}"


def adopt_lock(fd, path: Path):
    """The recover.lock a re-launch handed over as an open fd, or None when fd is not that file or the lock cannot be
    had on it. The exec keeps the fd open and the flock belongs to the open file, so the lock is never let go between
    the two processes; locking it again on the same open file succeeds at once. A second open() of the file would be
    refused by that very lock."""
    import fcntl
    if not isinstance(fd, int) or isinstance(fd, bool) or fd < 0:
        return None
    try:
        got, want = os.fstat(fd), os.stat(path)
        if (got.st_dev, got.st_ino) != (want.st_dev, want.st_ino):
            return None  # the number names another file now: not ours to lock or close
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.set_inheritable(fd, False)  # no further exec of this run needs it
        return os.fdopen(fd, "a+")
    except (OSError, ValueError):
        return None


INBOX_LOCK = "inbox_git.lock"
INBOX_HOLD = 60  # seconds to wait out the inbox: one hold has at most 40 s of network (inbox_lib.NET_TIMEOUT)


def inbox_holds_lock() -> bool:
    """The GitHub inbox (scripts/inbox_lib.py git_lock, since 2026-12-17) holds recover.lock, for the seconds a fetch
    or a push takes. It holds ops/locks/inbox_git.lock around that, so whoever finds recover.lock taken can tell. A
    recover started in those seconds would otherwise end with 'another recover is running', and the daily refresh
    be lost for a day."""
    import fcntl
    path = ROOT / "ops" / "locks" / INBOX_LOCK
    if not path.exists():
        return False
    with open(path, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def take_lock(wait: float = 0, inherited=None):
    """One recover at a time: the hourly catch-up and the daily refresh must not run the pullers twice at once.
    wait: seconds to keep trying before giving up (a background child, which starts just after its parent let go).
    While the holder is the inbox, it is waited out for INBOX_HOLD seconds whatever wait says.
    inherited: the fd of the lock a re-launch handed over (adopt_lock); the file is opened anew only without one."""
    import fcntl
    path = ROOT / "ops" / "locks" / "recover.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    if inherited is not None:
        held = adopt_lock(inherited, path)
        if held is not None:
            return held
    fh = open(path, "a+")
    start = time.monotonic()
    again = False  # tried once more since the inbox was last seen to hold it: it may have let go between two looks
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh  # held until the process exits
        except OSError:
            waited, brief = time.monotonic() - start, inbox_holds_lock()
            if waited >= max(wait, INBOX_HOLD if brief else 0):
                if brief or again:
                    fh.close()
                    return None
                again = True
                continue
            again = False
            time.sleep(1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--background", action="store_true", help="start --refresh detached and return at once")
    g.add_argument("--last", action="store_true", help="print the last background run's SUMMARY and exit")
    g.add_argument("--find-python", action="store_true",
                   help="stdlib only: find an interpreter that imports pandas, save it to ops/python_path, print it")
    g.add_argument("--relaunch-protocol", action="store_true", help=argparse.SUPPRESS)  # relaunch() asks before exec
    ap.add_argument("--by", default="hand")
    ap.add_argument("--lock-wait", type=float, default=0, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.relaunch_protocol:
        print(PROTOCOL)
        return 0
    if a.last:
        print(last_run())
        return 0
    if a.find_python:  # before ensure_interpreter: any python3 runs this, which is how scripts/py bootstraps
        found, tier = find_python()
        if not found:
            print(no_python_line())
            return 2
        save_python_path(found)
        print(f"interpreter verified for {TIERS[tier]} (tier {tier}); saved to ops/python_path")
        print(found)
        return 0
    mode = "check" if a.check else "refresh" if a.refresh else "background" if a.background else "all"
    interpreter, tier = ensure_interpreter()
    carried = relaunched()  # after ensure_interpreter: its own re-launch must still carry it
    # only a run that syncs or repairs git can move HEAD under itself before its work, so only such a run re-launches
    carried = carried if mode in ("all", "refresh") else {}
    if interpreter:
        save_python_path(interpreter)
    if mode == "background":
        print(spawn_background(a.by))  # exactly one line: the daily job posts it, the hourly catch-up reads it
        return 0
    now = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
    moved = f"{carried.get('how') or 'merged'} {carried['range']}" if carried else ""
    to = (carried.get("to") or carried["range"].split("..")[-1]) if carried else ""
    # a re-launched run is the same run: its first line differs, so a log reader (box_report.RUN_WITH) counts one
    print(f"recover {mode} relaunched {now} with {sys.executable} on {to} ({moved})" if carried
          else f"recover {mode} {now} with {sys.executable}", flush=True)
    record("interpreter", bool(interpreter),
           f"jobs: {interpreter or 'none passes from a fresh shell or scripts/py'}"
           + (f" (tier {tier}: {TIERS[tier]})" if tier else "") + f"; this run: {sys.executable}"
           + (f", re-launched from {REEXEC_FROM}" if REEXEC_FROM else ""), jobs_python=interpreter or None, tier=tier or None)
    os.chdir(ROOT)
    lock = take_lock(a.lock_wait, inherited=carried.get("lock_fd")) if mode != "check" else True
    if lock is None:
        print(f"SUMMARY recover {mode}: another recover is running (ops/locks/recover.lock); nothing done")
        return 3
    if carried:  # the steps the process before the exec recorded and printed, then what it did
        STEPS.extend(s for s in carried.get("steps") or [] if isinstance(s, dict))
        record("relaunch", True, f"{moved} with code changes to {carried.get('count', '?')} files; relaunched on {to}",
               files=carried.get("files"))
    else:
        before = synced = head() if mode != "check" else ""  # the commit this process loaded its code from
        if mode == "all":
            sync("research", ROOT)
            synced = head()
            sync("dashboard", DASH, keep_local=("data.json",))
            if interpreter:
                save_python_path(interpreter)  # again: a merge that deleted a still-tracked copy leaves a verified one
        check_disk()
        check_env()
        check_git(repair=mode != "check")
        if mode != "check":
            # after the git check too: its repair can point the branch at GitHub's, code this process never loaded
            relaunch(before, lock, argv, synced=synced)  # returns only when it did not re-launch
    if mode == "check":
        reg = read_json(REG)
        record("registry", isinstance(reg, dict) and len(reg) > 0, f"{len(reg) if isinstance(reg, dict) else 'unreadable'} daemons registered")
        p = subprocess.run(script("procmgr.py") + ["status"], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        rows = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
        ok, detail, _ = daemons_step(rows)
        record("daemons", p.returncode == 0 and ok, detail)
        record_panel_end()
        behind = {}
        for name, repo in (("research", ROOT), ("dashboard", DASH)):
            if (repo / ".git").exists():
                f = git(repo, "fetch", "origin", "main", auth=True)
                n = git(repo, "rev-list", "--count", "HEAD..origin/main").stdout.strip() if f.returncode == 0 else "fetch failed"
                behind[name] = n
        record("repos", all(v == "0" for v in behind.values()), f"commits on GitHub the box lacks: {behind}")
        print("check mode repairs nothing (it writes only the box-local ops/python_path; procmgr status restores an "
              "empty registry from its default); run without --check to repair")
        return 0
    check_registry()
    started_on = head()  # the code the daemons are restarted onto and the refresh runs with
    supervise()
    refresh()
    path = write_record(mode, interpreter, tier)
    commit_and_push(f"recover {mode}")
    late = code_after_push(started_on)  # before the second write, so the pushed record carries it
    pe = panel_end()
    fresh = panel_fresh(pe)
    pushed = all(any(s["step"] == f"push:{n}" and s["ok"] for s in STEPS) for n in ("dashboard", "research")) \
        and not any(s["step"] == "commit:dashboard" for s in STEPS)
    path = write_record(mode, interpreter, tier)  # again, with the push steps
    print(f"record {path}")
    record_pushed = "skipped"
    if pushed:  # commit that second write alone, so GitHub's copy says how the pushes went
        ok, detail = push_record(path, mode)
        record_pushed = str(ok)
        print(redact(f"record push: {detail}"))
    print(f"SUMMARY recover {mode}: panel_end={pe} fresh={fresh} pushed={pushed} record_pushed={record_pushed} "
          f"relaunched={carried.get('range') or 'no'} code_after_push={late or 'none'} "
          f"failed={[s['step'] for s in STEPS if not s['ok']] or 'none'}")
    return 0 if fresh and pushed and not late else 1


if __name__ == "__main__":
    sys.exit(main())

"""Put the box back into a working state with one command, and say exactly what it did.

Why this exists (2026-12-08): on 2026-11-29 the disk filled, the live daemon died on a write and the daemon
registry was truncated to zero bytes, so the supervisor had nothing to restart. The hourly job stopped on the
stale panel before its supervisor step, so the scheduler (which runs the 05:30 refresh) stayed dead and the panel
stayed stale: ten days with no data. Hand recovery then improvised (data pulls written to /tmp, outside the write
root) instead of running the committed scripts. This script is the committed path.

Usage, always from the repo with the interpreter that has pandas (the script re-launches itself under one if the
first does not):
  python scripts/recover.py            all steps: sync both repos, check, restart daemons, refresh, rebuild, push
  python scripts/recover.py --check    read only (git fetch and ops/python_path aside): repos, disk, keys, registry,
                                       daemons, panel
  python scripts/recover.py --refresh  restart daemons, pull missing bars, rebuild panel and dashboard, push (no sync)
  python scripts/recover.py --background [--by NAME]  start --refresh detached and return at once; output in
                                       ops/logs/recover.log (the scheduled jobs use this: a refresh can outlive a tool call)
  python scripts/recover.py --last     the last background run's SUMMARY line, or its last line if it crashed

Rules it keeps: every step runs on its own and one failure does not stop the next; a key is never printed (every
output tail is redacted against the values in /opt/data/.env); nothing is written outside the repo; every data pull
is a committed script (refresh_coinalyze.py, laevitas_refresh.py, macro_pull.py), never a hand pull; git is merged,
never reset or forced, and a merge that conflicts is aborted and reported.
Writes results/<date>_recover.json (write_result when available), commits only the files it names, pushes with
scripts/push.py, and prints one line per step. Exit 0 when the panel is fresh and the push succeeded, else 1.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("HERMES_ROOT", "/opt/data/workspace/regime-tester"))
ENV = Path(os.environ.get("HERMES_ENV", "/opt/data/.env"))
DATA_ROOT = Path(os.environ.get("HERMES_DATA_ROOT", "/opt/data"))
DASH = ROOT / "dashboard"
REMOTES = {"research": "https://github.com/luke815/Hermes-Research.git",
           "dashboard": "https://github.com/luke815/Hermes-Dashboard-1.git"}
KEYS = ("GITHUB_TOKEN", "COINALYZE_API_KEY", "LAEVITAS_API_KEY")
REG = ROOT / "ops" / "daemons.json"
DEFAULT_REG = ROOT / "ops" / "daemons.default.json"
STEPS: list[dict] = []


# ---------------------------------------------------------------- interpreter
def has_pandas(python: str) -> bool:
    try:
        return subprocess.run([python, "-c", "import pandas, numpy"], capture_output=True, timeout=60).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def ensure_interpreter() -> str:
    """Re-launch under an interpreter that has pandas; the box's default python3 does not."""
    try:
        import pandas  # noqa: F401
        return sys.executable
    except ImportError:
        pass
    candidates = [os.environ.get("HERMES_PY", ""), str(ROOT / ".venv/bin/python"), str(ROOT / "venv/bin/python"),
                  str(DATA_ROOT / "venv/bin/python"), str(DATA_ROOT / ".venv/bin/python")]
    saved = ROOT / "ops" / "python_path"
    if saved.exists():
        candidates.insert(0, saved.read_text().strip())
    for pattern in ("*/bin/python3", "*/*/bin/python3", "*/*/*/bin/python3"):
        candidates += sorted(glob.glob(str(DATA_ROOT / pattern)))
    if os.environ.get("HERMES_REEXEC"):
        print("FAIL interpreter: re-launched but pandas is still missing"); sys.exit(2)
    for c in candidates:
        if c and os.path.exists(c) and has_pandas(c):
            os.environ["HERMES_REEXEC"] = "1"
            os.execv(c, [c] + sys.argv)
    print("FAIL interpreter: no python with pandas found; set HERMES_PY=/path/to/venv/bin/python and rerun")
    sys.exit(2)


# ---------------------------------------------------------------- secrets
def env_values() -> dict:
    """Values of the known keys, from the process env first, then /opt/data/.env. Used only for redaction and auth."""
    out = {}
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    for name in KEYS:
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


def run(name: str, cmd: list, *, timeout: int = 900, retries: int = 0, wait: int = 120,
        retry_if=None, ok_codes=(0,), env: dict | None = None, cwd: Path | None = None) -> dict:
    """Run one committed script; retry while retry_if(output, code) says so. Never raises."""
    attempts, code, out = 0, None, ""
    for attempts in range(1, retries + 2):
        try:
            p = subprocess.run(cmd, cwd=str(cwd or ROOT), capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, **(env or {})})
            code, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            code, out = -9, f"timed out after {timeout}s"
        except FileNotFoundError as exc:
            code, out = -2, f"missing: {exc}"
        if retry_if and attempts <= retries and retry_if(out, code):
            time.sleep(wait)
            continue
        break
    return record(name, code in ok_codes, f"exit {code}, {attempts} attempt(s): {tail(out)}", exit=code, attempts=attempts)


def script(name: str) -> list:
    return [sys.executable, str(ROOT / "scripts" / name)]


# ---------------------------------------------------------------- git
def git(repo: Path, *args: str, auth: bool = False, timeout: int = 300) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    tok = env_values().get("GITHUB_TOKEN")
    if auth and tok:  # header auth through the environment: never in argv, a URL, a remote or the output
        basic = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    return subprocess.run(["git", "-c", "user.name=Hermes", "-c", "user.email=hermes@local", *args],
                          cwd=str(repo), capture_output=True, text=True, timeout=timeout, env=env)


def sync(name: str, repo: Path, keep_local: tuple = ()) -> None:
    """Fetch origin and merge origin/main. Local edits to tracked files are committed first so nothing is lost;
    for files in keep_local a conflicting hunk keeps the local side (generated files only). A conflict aborts."""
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
    dirty = [ln[3:] for ln in git(repo, "status", "--porcelain", "--untracked-files=no",
                                  "--ignore-submodules=all").stdout.splitlines() if ln.strip()]
    mine = [p for p in keep_local if p in dirty]
    if mine:  # only the generated files this script owns are committed; other edits stay uncommitted
        git(repo, "commit", "-q", "-m", f"recover: {', '.join(mine)} before sync", "--", *mine)
    dirty = [p for p in dirty if p not in mine]
    behind = git(repo, "rev-list", "--count", "HEAD..origin/main").stdout.strip() or "?"
    ahead = git(repo, "rev-list", "--count", "origin/main..HEAD").stdout.strip() or "?"
    m = git(repo, "merge", "--no-edit", "origin/main")
    if m.returncode != 0:
        conflicts = git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if conflicts and set(conflicts) <= set(keep_local):  # generated files only: keep the local build
            git(repo, "checkout", "--ours", "--", *conflicts)
            git(repo, "add", "--", *conflicts)
            m = git(repo, "commit", "-q", "--no-edit")
    if m.returncode != 0:
        conflicts = git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
            git(repo, "merge", "--abort")
        record(f"sync:{name}", False, f"merge with origin/main failed ({conflicts or tail(m.stdout + m.stderr)}); "
               f"aborted; uncommitted edits left as they were: {dirty or 'none'}")
        return
    record(f"sync:{name}", True, f"was {behind} behind and {ahead} ahead of origin; merged; uncommitted edits left as they were: {dirty or 'none'}",
           behind=behind, ahead=ahead)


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


def supervise() -> None:
    run("supervise", script("procmgr.py") + ["supervise"], timeout=180)
    p = subprocess.run(script("procmgr.py") + ["status"], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    rows = []
    for ln in p.stdout.splitlines():
        try:
            rows.append(json.loads(ln))
        except Exception:  # noqa: BLE001
            continue
    alive = [r.get("name") for r in rows if r.get("alive")]
    dead = [r.get("name") for r in rows if not r.get("alive") and not r.get("disabled")]
    record("daemons", not dead, f"{len(alive)} alive; dead: {dead or 'none'}", alive=alive, dead=dead)
    # the supervisor and the scheduler import procmgr and hourly_health once and keep that code until restarted, so
    # after a merge they would keep the old registry write and the old hourly stall; restart them onto the new code
    for r in rows:
        if r.get("stale_code") and r.get("name") in ("supervisor", "scheduler"):
            run(f"restart:{r['name']}", script("procmgr.py") + ["restart", r["name"]], timeout=120)


# ---------------------------------------------------------------- refresh and rebuild
def panel_end() -> str | None:
    try:
        import pandas as pd
        p = pd.read_csv(ROOT / "data" / "panel.csv", index_col=0, parse_dates=True)
        return str(p.dropna(subset=["btc_price"]).index.max().date())
    except Exception:  # noqa: BLE001
        return None


def refresh() -> None:
    def stopped(out, code):
        """The vendor stopped the pull (refresh_coinalyze prints a line starting 'stopped' on a rate-limit budget
        stop) or returned 429. A missing key or a crash is not retried: waiting does not fix it."""
        low = (out or "").lower()
        if "missing key" in low or "is not in the environment" in low:
            return False
        return any(ln.strip().startswith("stopped") for ln in low.splitlines()) or "http error 429" in low or "429 too many" in low
    run("coinalyze", script("refresh_coinalyze.py"), timeout=1200, retries=4, wait=120, retry_if=stopped)
    run("laevitas", script("laevitas_refresh.py"), timeout=1800, retries=1, wait=90,
        retry_if=lambda o, c: c != 0 and "missing" not in (o or "").lower())
    before = panel_end()
    run("panel", [sys.executable, "-m", "regime_tester.panel"], timeout=600)
    record("panel_end", panel_end() is not None, f"panel ends {panel_end()} (was {before})", panel_end=panel_end())
    run("data_json", script("build_data_json.py"), timeout=900)
    run("macro", script("macro_pull.py"), timeout=900, ok_codes=(0, 2))
    if (ROOT / "scripts" / "alt_ls_board.py").exists():
        run("ls_board", script("alt_ls_board.py") + ["--mode", "xs"], timeout=1800)
    run("assemble", script("assemble_dashboard.py"), timeout=300)


def push_repo(name: str) -> tuple:
    """scripts/push.py's push() for one repo, its stderr captured and redacted. Returns (ok, detail)."""
    import contextlib
    import io
    sys.path.insert(0, str(ROOT / "scripts"))
    err = io.StringIO()
    try:
        import push as pushmod
        with contextlib.redirect_stderr(err):
            line = pushmod.push(name)
        return True, str(line)
    except SystemExit as exc:
        return False, f"{exc} {tail(err.getvalue())}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc} {tail(err.getvalue())}"


def commit_and_push(label: str) -> None:
    pe = panel_end()
    # dashboard: data.json only
    if (DASH / ".git").exists():
        git(DASH, "add", "--", "data.json")
        c = git(DASH, "commit", "-q", "-m", f"{label}: data panel_end {pe}", "--", "data.json")
        if git(DASH, "status", "--porcelain", "--", "data.json").stdout.strip():
            record("commit:dashboard", False, f"data.json not committed: {tail(c.stdout + c.stderr)}")
    # research: only the files this run wrote
    today = datetime.now(timezone.utc).date().isoformat()
    mine = [f"results/{today}_recover.json", f"results/{today}_ls_board.json", "results/ls_ledger.csv",
            "ops/daemons.default.json", "ops/python_path"]
    mine = [m for m in mine if (ROOT / m).exists()]
    if mine:
        git(ROOT, "add", "-f", "--", *mine)
        if git(ROOT, "diff", "--cached", "--name-only", "--", *mine).stdout.strip():
            git(ROOT, "commit", "-q", "-m", f"{label}: recovery record, panel_end {pe}", "--", *mine)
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
        ok, detail = push_repo(name)
        if not ok:
            sync(name, repo, keep_local=keep)
            ok, detail = push_repo(name)
            detail = f"after merging origin: {detail}"
        record(f"push:{name}", ok, detail)


def write_record(mode: str, interpreter: str) -> str:
    payload = {"mode": mode, "interpreter": interpreter, "panel_end": panel_end(),
               "steps": STEPS, "written_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        sys.path.insert(0, str(ROOT))
        from regime_tester.results_io import write_result
        inputs = [p for p in ("data/panel.csv", "ops/daemons.json") if (ROOT / p).exists()] or ["scripts/recover.py"]
        return str(write_result("recover", payload, inputs=inputs))
    except Exception as exc:  # noqa: BLE001 - the record must not be lost because the stamp failed
        out = ROOT / "results" / f"{datetime.now(timezone.utc).date().isoformat()}_recover.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({**payload, "unstamped_reason": str(exc)[:200]}, indent=1))
        return str(out)


def save_python_path(interpreter: str) -> None:
    """ops/python_path, written only when it changes and atomically: every scheduled job runs $(cat ops/python_path),
    so a file truncated by a full disk would stop all of them."""
    pp = ROOT / "ops" / "python_path"
    try:
        pp.parent.mkdir(parents=True, exist_ok=True)
        if pp.exists() and pp.read_text().strip() == interpreter:
            return
        tmp = pp.with_name(f"python_path.{os.getpid()}.tmp")
        with open(tmp, "w") as fh:
            fh.write(interpreter + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(pp)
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
    held.close()  # released: the child takes it for the whole run
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as out:
        out.write(f"{START} {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} by {by}\n")
        out.flush()
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--refresh"], cwd=str(ROOT),
                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return f"started recover --refresh in the background, pid {p.pid}, log ops/logs/recover.log; previous run: {previous}"


def take_lock():
    """One recover at a time: the hourly catch-up and the daily refresh must not run the pullers twice at once."""
    import fcntl
    path = ROOT / "ops" / "locks" / "recover.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh  # held until the process exits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--background", action="store_true", help="start --refresh detached and return at once")
    g.add_argument("--last", action="store_true", help="print the last background run's SUMMARY and exit")
    ap.add_argument("--by", default="hand")
    a = ap.parse_args(argv)
    if a.last:
        print(last_run())
        return 0
    mode = "check" if a.check else "refresh" if a.refresh else "background" if a.background else "all"
    interpreter = ensure_interpreter()
    save_python_path(interpreter)  # every mode, so any python3 bootstraps ops/python_path for the job prompts
    if mode == "background":
        print(spawn_background(a.by))
        return 0
    print(f"recover {mode} {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} with {interpreter}", flush=True)
    os.chdir(ROOT)
    lock = take_lock() if mode != "check" else True
    if lock is None:
        print(f"SUMMARY recover {mode}: another recover is running (ops/locks/recover.lock); nothing done")
        return 3
    if mode == "all":
        sync("research", ROOT)
        sync("dashboard", DASH, keep_local=("data.json",))
    check_disk()
    check_env()
    if mode == "check":
        reg = read_json(REG)
        record("registry", isinstance(reg, dict) and len(reg) > 0, f"{len(reg) if isinstance(reg, dict) else 'unreadable'} daemons registered")
        p = subprocess.run(script("procmgr.py") + ["status"], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        rows = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
        dead = [r["name"] for r in rows if not r.get("alive") and not r.get("disabled")]
        record("daemons", p.returncode == 0 and not dead, f"{len(rows) - len(dead)} alive; dead: {dead or 'none'}")
        record("panel_end", panel_end() is not None, f"panel ends {panel_end()}")
        behind = {}
        for name, repo in (("research", ROOT), ("dashboard", DASH)):
            if (repo / ".git").exists():
                f = git(repo, "fetch", "origin", "main", auth=True)
                n = git(repo, "rev-list", "--count", "HEAD..origin/main").stdout.strip() if f.returncode == 0 else "fetch failed"
                behind[name] = n
        record("repos", all(v == "0" for v in behind.values()), f"commits on GitHub the box lacks: {behind}")
        print("check mode repairs nothing (it writes only ops/python_path; procmgr status restores an empty registry "
              "from its default); run without --check to repair")
        return 0
    check_registry()
    supervise()
    refresh()
    path = write_record(mode, interpreter)
    commit_and_push(f"recover {mode}")
    today = datetime.now(timezone.utc).date()
    pe = panel_end()
    fresh = pe is not None and (today - datetime.fromisoformat(pe).date()).days <= 2
    pushed = all(any(s["step"] == f"push:{n}" and s["ok"] for s in STEPS) for n in ("dashboard", "research")) \
        and not any(s["step"] == "commit:dashboard" for s in STEPS)
    path = write_record(mode, interpreter)  # again, with the push steps; the next run commits it
    print(f"record {path}")
    print(f"SUMMARY recover {mode}: panel_end={pe} fresh={fresh} pushed={pushed} "
          f"failed={[s['step'] for s in STEPS if not s['ok']] or 'none'}")
    return 0 if fresh and pushed else 1


if __name__ == "__main__":
    sys.exit(main())

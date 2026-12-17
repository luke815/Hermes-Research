#!/usr/bin/env python3
"""box_report: one read-only command that prints the box facts the 2026-12-10 diagnosis could not read from GitHub.

    python3 scripts/box_report.py                    every section
    python3 scripts/box_report.py --only coinalyze,panel
    python3 scripts/box_report.py --list

Stdlib only, so any python3 runs it, from any directory, and plain `python3` is the way to run it: it needs no pandas
and writes nothing. `sh scripts/py scripts/box_report.py` also works, but the launcher is not read-only: when
ops/python_path fails its check it runs recover.py --find-python, which rewrites the file before the report can show
what it held. The report then says so (how long ago the file was written, the parent shell's own PYTHONPATH and
PYTHONUSERBASE, and a PYTHONUSERBASE the launcher added), and probes the fresh-shell case without the launcher's.

Why: the 2026-12-10 diagnosis (Coinalyze 429s, the panel stuck at 2026-12-07, the dead basis/oiw/rv series, the
flipping ops/python_path, the hourly health posts, the CAKEUSDT shrink) ended in about forty 'BOX:' shell one-liners.
Retyping them invites mistakes, and one of them would have printed a key. They are all here, as sections; the agent
runs this one committed command and posts the output unedited.

Rules it keeps:
  - nothing is written: files are opened read-only, git runs with --no-optional-locks (and GIT_OPTIONAL_LOCKS=0 for
    the git calls of the repo modules it loads), no bytecode is cached, child pythons run with -B, and procmgr is not
    called (its status creates lock files and can rewrite the registry);
  - no network: no git fetch, no DNS, no vendor call (the diagnosis's 2-request Coinalyze probe needs Luke's
    approval and is not here);
  - no key or token is printed, only whether a name is present: every line is redacted against the values in
    /opt/data/.env, the secret-looking values in /opt/data/config.yaml, and key=value and URL-credential patterns;
  - one failing section prints 'section X failed: <error>' and the next one runs;
  - one fact per line, at most 300 characters a line, each section within its own line budget and the whole report
    within 480 lines, so one long section cannot push the others out;
  - each section is printed as soon as it ends, and the whole run stops starting sections after --budget seconds
    (600), so a tool call that times out still has every section that finished.
Takes about a minute. Exit 0 whenever the report printed, whatever it found.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # the report writes nothing, not even bytecode caches of the repo modules it loads

import argparse  # noqa: E402
import base64  # noqa: E402
import csv  # noqa: E402
import glob  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import ipaddress  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import textwrap  # noqa: E402
import time  # noqa: E402
from collections import Counter, defaultdict, deque  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from datetime import date, datetime, timedelta, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(os.environ.get("HERMES_ROOT") or Path(__file__).resolve().parent.parent)
DATA_ROOT = Path(os.environ.get("HERMES_DATA_ROOT") or "/opt/data")
SCAN_TMP = Path(os.environ.get("HERMES_SCAN_TMP") or "/tmp")
VENV = Path(os.environ.get("HERMES_VENV") or "/opt/hermes/.venv")
PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup")  # cgroup v2: memory.max, memory.peak, memory.events (oom, oom_kill)

MAX_LINE = 300
MAX_LINES = 480  # 400 until 2026-12-17, when the box section was added; 440 until it read the boot record and Hermes logs
BUDGET = 600  # seconds for the whole report; no section starts after it, and none runs past it
PATH_VARS = ("HOME", "PYTHONPATH", "PYTHONUSERBASE", "VIRTUAL_ENV")  # how an interpreter finds pandas; never a key
PARSE_LIMIT = 64 * 1024 * 1024  # JSON files larger than this (coinalyze_ohlcv_1h.json is ~190 MB) are described, not parsed
DAY = 86400
KEYS = ("COINALYZE_API_KEY", "LAEVITAS_API_KEY", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN")
BOX_PYTHONS = ("/opt/hermes/.venv/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3")
JOBS = ("ls2_study", "universe_refresh", "daily_refresh", "laevitas_refresh", "rerank", "laevitas_snapshot",
        "derivatives_key", "heat_stats", "risk_state", "macro_pull")  # the scheduler's daily jobs, in its order (a test compares them)
LAEVITAS_STEMS = ("basis_btc", "basis_eth", "oiw_funding_btc", "oiw_funding_eth", "rv_btc", "rv_eth", "atmiv_btc",
                  "atmiv_eth", "atm_iv_btc", "atm_iv_eth")
CRON_WORDS = ("coinalyze", "save_mcp_result", "extract_items", "merge_items", "basis_btc", "oiw_funding",
              "rebuild_dashboard", "write_refresh_result", "append_ledger", "assemble_dashboard", "push_dashboard",
              "python_path", "PYTHONPATH", "scripts/py", "recover.py", "hourly_health", "refresh_coinalyze")
CAKE = "binance_CAKEUSDT.csv"

_SECRETS: list = []


# ---------------------------------------------------------------- redaction and line shape
SECRET_NAME = re.compile(r"key|token|secret|passw|auth|cred", re.I)
PATTERNS = (
    # Fly.io tokens, first: 'FlyV1 fm2_...' (macaroons, base64 with + / =, several joined by commas) and fo1_ access
    # tokens. The scheme word and the body are split by a space, so name=value below masks only 'FlyV1', and the token
    # sits in the gateway's environment, not this process's, so load_secrets cannot know its value.
    (re.compile(r"(?<![A-Za-z0-9])(?:fm\d[a-z]?|fo\d)_[A-Za-z0-9+/=_-]{8,}"
                r"(?:,(?:fm\d[a-z]?|fo\d)_[A-Za-z0-9+/=_-]+)*"), "***"),
    (re.compile(r"(?i)\bFlyV1\s+[^\s\"';}]+"), "FlyV1 ***"),
    (re.compile(r"(?i)\b(basic|bearer)\s+[A-Za-z0-9+/=._-]{8,}"), r"\1 ***"),
    # 'Authorization: token X' and the like: the scheme word is not the secret, what follows it is
    (re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?(?:token|bearer|basic)?\s*)[^\s\"',;}]+"), r"\1***"),
    # a command line's '--api-key X' / '--token X': the value follows a space, which name=value below cannot see
    (re.compile(r"(?i)((?<![\w-])--?[\w-]*(?:api[_-]?key|apikey|token|secret|passw(?:or)?d)[\w-]*[\"']?\s+[\"']?)"
                r"(?!-)[^\s\"',]+"), r"\1***"),
    (re.compile(r"(?i)(https?://)[^/\s@]+@"), r"\1***@"),
    (re.compile(r"bot\d{5,}:[\w-]{20,}"), "bot***"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{16,}"), "***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "***"),
)
# name=value and "name": value, for names that look secret. The name is found first, anchored at the start of an
# identifier, and its value redacted by position: one regex with a leading [\w.-]* backtracks quadratically on a long
# run of word characters (a 1000-character line took a second).
NAMED = re.compile(r"(?<![\w.-])[\w.-]+(?=[\"']?\s*[=:])")
SECRET_WORD = re.compile(r"(?i)api[_-]?key|apikey|token|secret|passw(?:or)?d|authorization")
VALUE = re.compile(r"[\"']?\s*[=:]\s*(\"[^\"]*\"|'[^']*'|[^\s,;&\"'}]+)")
WINDOW = 8192  # characters of a line that are redacted and kept; far more than a 300-character line can show


def _env_lines(path: Path) -> list:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def env_file() -> Path:
    """HERMES_ENV overrides it, as in recover.py."""
    return Path(os.environ.get("HERMES_ENV") or DATA_ROOT / ".env")


def env_name_ok(name: str) -> bool:
    """A name that looks like an environment variable. A key pasted on a line of its own ('abcd...==' or 'KEY VALUE')
    splits into a 'name' that is really the secret, and the keys section must not list that."""
    return (bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name)) and sum(c.isdigit() for c in name) <= 4
            and all(len(part) <= 16 for part in name.split("_")))


def env_entries(path: Path | None = None) -> dict:
    """name -> value from the env file, for lines whose name looks like one. Used for presence and redaction only;
    never printed."""
    out = {}
    for line in _env_lines(path or env_file()):
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        name = name[len("export "):].strip() if name.startswith("export ") else name
        if env_name_ok(name):
            out[name] = value.strip().strip('"').strip("'")
    return out


def env_stray(path: Path | None = None) -> list:
    """Lines of the env file that are not NAME=value (a key pasted on its own line, say): counted, never shown, and
    every token of them redacted."""
    out = []
    for line in _env_lines(path or env_file()):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name = text.split("=", 1)[0].strip()
        name = name[len("export "):].strip() if name.startswith("export ") else name
        if "=" not in text or not env_name_ok(name):
            out.append(text)
    return out


CONFIG_FLAG = re.compile(r"(?i)(?<![\w-])--?[\w-]*(?:key|token|secret|passw|auth)[\w-]*[\"']?(?:\s*,\s*|\s+|=)?[\"']?"
                         r"([^\s\"',\]}]*)")
RANDOM_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,}")


def config_secrets(lines: list) -> list:
    """Secret-looking values of config.yaml wherever they sit on a line: 'apikey: X' at the start or inside a flow
    mapping ('headers: {apikey: "X"}'), a flag's argument ('--api-key X', or on the next list item), and any long
    token mixing letters and digits (a key, whatever it is called)."""
    vals, pending = [], False
    for line in lines:
        body = line.split(" #", 1)[0]
        if pending:
            item = re.match(r"\s*-\s*[\"']?([^\s\"']+)", body)
            if item:
                vals.append(item.group(1))
        pending = False
        for m in NAMED.finditer(body):  # names found without consuming values, so '{headers: {apikey: X}}' is seen
            v = VALUE.match(body, m.end()) if SECRET_NAME.search(m.group(0)) else None
            if v:
                vals.append(v.group(1).strip().strip('"').strip("'"))
        for m in CONFIG_FLAG.finditer(body):
            if m.group(1):
                vals.append(m.group(1))
            else:
                pending = True  # '- --api-key' alone: the value is the next list item
        vals += [t for t in RANDOM_TOKEN.findall(body) if re.search(r"\d", t) and re.search(r"[A-Za-z]", t)]
    # a path, a URL, an ${ENV} reference, a number ('max_tokens: 128000') or a YAML word is not the secret (a key
    # inside a URL's query is found as a pair above)
    return [v for v in vals if len(v) >= 6 and not v.startswith(("/", "~", "$", ".")) and "://" not in v
            and not re.fullmatch(r"(?i)[\d.]+|true|false|null|none|enabled|disabled", v)]


def load_secrets() -> list:
    """Every value that must never reach the output: .env values (a path or a short flag is not a secret), with and
    without an inline comment, and stray .env lines; the secret-looking values of config.yaml; and the process
    environment's own keys and tokens."""
    vals = []
    # both files when HERMES_ENV points elsewhere: an override must not stop the box's own keys being redacted
    for path in dict.fromkeys((env_file(), DATA_ROOT / ".env")):
        for name, value in env_entries(path).items():
            for v in {value, value.split(" #", 1)[0].strip().strip('"').strip("'")}:
                if (SECRET_NAME.search(name) and len(v) >= 4) or (len(v) >= 8 and not v.startswith(("/", "~", "."))):
                    vals.append(v)
        for line in env_stray(path):  # 'COINALYZE_API_KEY xyz' (no '='): the value goes, the name stays readable
            vals += [t for t in re.split(r"[\s=:\"']+", line) if len(t) >= 8 and t not in KEYS] + [line]
    vals += config_secrets(_env_lines(DATA_ROOT / "config.yaml"))
    for name, value in os.environ.items():
        if re.search(r"(?i)(api_?key|token|secret|password)$", name) and len(value) >= 6:
            vals.append(value)
    extra = [base64.b64encode(f"x-access-token:{v}".encode()).decode() for v in vals]
    return sorted(set(vals + extra), key=len, reverse=True)


def redact(text) -> str:
    text = str(text)
    for value in _SECRETS:
        text = text.replace(value, "***")
    for pattern, repl in PATTERNS:
        text = pattern.sub(repl, text)
    spans = []
    for m in NAMED.finditer(text):
        if SECRET_WORD.search(m.group(0)):
            v = VALUE.match(text, m.end())
            if v:
                spans.append(v.span(1))
    out, last = [], 0
    for a, b in spans:
        if a >= last:  # a value can contain another name=value; the outer one is redacted whole
            out += [text[last:a], "***"]
            last = b
    return "".join(out) + text[last:]


def snip(text, n: int, end: bool = True) -> str:
    """Redacted first, cut second: cutting first could leave half a key that no longer matches. Only a window of
    n + WINDOW characters is redacted, so a key cut at the window's edge lies far outside the n kept."""
    text = str(text or "")
    text = " ".join(redact(text[-(n + WINDOW):] if end else text[:n + WINDOW]).split())
    if len(text) <= n:
        return text
    return "..." + text[-n:] if end else text[:n] + "..."


def clean(line) -> str:
    line = redact(str(line)[:MAX_LINE + WINDOW])
    line = "".join(ch if ch.isprintable() else " " for ch in line)
    return line if len(line) <= MAX_LINE else line[:MAX_LINE - 3] + "..."


def compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, default=str)


# ---------------------------------------------------------------- reading, never writing
def iso(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return str(ts)


def day(ts) -> str | None:
    """ISO date of an epoch stamp in seconds or milliseconds."""
    if isinstance(ts, bool):
        return None
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return None
    if t > 1e11:
        t /= 1000
    try:
        return datetime.fromtimestamp(t, timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def today() -> date:
    return datetime.now(timezone.utc).date()


def rel(path) -> str:
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def mb(n: int) -> str:
    return f"{n / 1e6:.1f}MB"


def describe(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "missing"
    return f"{st.st_size} bytes, mtime {iso(st.st_mtime)}"


def load_json(path: Path, limit: int = PARSE_LIMIT):
    size = path.stat().st_size
    if size > limit:
        raise ValueError(f"{rel(path)} is {mb(size)}, over the {limit >> 20} MB parse limit")
    with open(path, encoding="utf-8", errors="replace") as fh:
        return json.load(fh)


def read_text(path: Path, limit: int = 8 * 1024 * 1024) -> str:
    with open(path, "rb") as fh:
        return fh.read(limit).decode("utf-8", errors="replace")


def first_line(path: Path) -> str:
    try:
        return (read_text(path, 4096).splitlines() or [""])[0].strip()
    except OSError:
        return ""


def stream(path: Path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            yield line.rstrip("\n")


def tail_lines(path: Path, n: int, chunk: int = 1 << 18) -> list:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - chunk))
        lines = fh.read().decode("utf-8", errors="replace").splitlines()
    if size > chunk and lines:
        lines = lines[1:]  # the first line of the chunk is a partial one
    return [ln for ln in lines if ln.strip()][-n:]


def grep_tail(path: Path, pattern: str, n: int) -> tuple:
    """(count, last n 'lineno: line') of the lines matching pattern, like grep -n | tail."""
    rx, count, last = re.compile(pattern), 0, deque(maxlen=n)
    for i, line in enumerate(stream(path), 1):
        if rx.search(line):
            count += 1
            last.append(f"{i}: {line}")
    return count, list(last)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def child_env(**extra) -> dict:
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **extra}


def git(repo: Path, *args: str, timeout: int = 60) -> str:
    """Read-only git: no optional locks (status would refresh .git/index), no fsmonitor, no prompt, never a fetch."""
    p = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(repo), *args],
                       capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       env=child_env(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0"))
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()[:160]}")
    return p.stdout


def fact(say, label: str, fn) -> None:
    """One item of a section: its failure is one line and the section goes on (a corrupt file is itself a fact)."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        say(f"{label}: unreadable ({type(exc).__name__}: {snip(exc, 140, end=False)})")


def load_from_root(relpath: str, name: str):
    """A repo module loaded from ROOT by path, not from wherever this script was started (tests use a fake ROOT)."""
    path = ROOT / relpath
    if not path.exists():
        raise ImportError(f"{relpath} not found under {ROOT}")
    spec = importlib.util.spec_from_file_location(f"box_report_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_BESIDE: dict = {}


def beside(name: str):
    """scripts/<name>.py from beside this file, not from ROOT: the tests run the report over a fake tree."""
    if name not in _BESIDE:
        spec = importlib.util.spec_from_file_location(f"box_report_{name}", Path(__file__).resolve().parent / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BESIDE[name] = mod
    return _BESIDE[name]


# ---------------------------------------------------------------- /proc (Linux); every reader returns nothing elsewhere
def pids() -> list:
    try:
        return sorted(int(n) for n in os.listdir(PROC) if n.isdigit())
    except OSError:
        return []


def proc_cmd(pid: int) -> str:
    try:
        raw = (PROC / str(pid) / "cmdline").read_bytes()
    except OSError:
        return ""
    return " ".join(x.decode("utf-8", errors="replace") for x in raw.split(b"\0") if x)


def boot_time() -> float | None:
    try:
        for line in (PROC / "stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def proc_start(pid: int) -> tuple:
    """(ppid, start epoch) from /proc/<pid>/stat; (None, None) when unreadable."""
    try:
        fields = (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        btime = boot_time()
        start = btime + int(fields[19]) / os.sysconf("SC_CLK_TCK") if btime is not None else None
        return int(fields[1]), start
    except (OSError, ValueError, IndexError):
        return None, None


def proc_env(pid: int, names: tuple) -> dict:
    """Only the named variables of a process's environment; nothing else is read out."""
    try:
        raw = (PROC / str(pid) / "environ").read_bytes()
    except OSError:
        return {}
    out = {}
    for item in raw.split(b"\0"):
        name, _, value = item.decode("utf-8", errors="replace").partition("=")
        if name in names:
            out[name] = value
    return out


def proc_exe(pid: int) -> str:
    try:
        return os.readlink(PROC / str(pid) / "exe")
    except OSError:
        return "?"


def alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)  # signal 0 only checks that the process exists
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False
    return True


def lock_holders() -> dict:
    """inode -> pid holding a lock on it, from /proc/locks: who holds a lock, without touching the lock file."""
    out = {}
    try:
        lines = (PROC / "locks").read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        tok = line.split()
        if len(tok) > 1 and tok[1] == "->":
            continue  # a waiter, not the holder
        try:
            out[int(tok[5].split(":")[-1])] = int(tok[4])
        except (IndexError, ValueError):
            continue
    return out


def hex_ip(h: str) -> str:
    b = bytes.fromhex(h)
    if len(b) == 4:
        return str(ipaddress.IPv4Address(b[::-1]))
    ip = ipaddress.IPv6Address(b"".join(b[i:i + 4][::-1] for i in range(0, 16, 4)))
    return str(ip.ipv4_mapped or ip)


def connections_443() -> tuple:
    """({pid: {remote ip}}, sockets not mapped to a readable process) for established TCP connections to port 443."""
    socks = {}
    for name in ("tcp", "tcp6"):
        try:
            lines = (PROC / "net" / name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 10 or f[3] != "01":
                continue
            addr, port = f[2].split(":")
            if int(port, 16) == 443:
                socks[int(f[9])] = hex_ip(addr)
    found, seen = defaultdict(set), set()
    for pid in pids():
        try:
            fds = os.listdir(PROC / str(pid) / "fd")
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(PROC / str(pid) / "fd" / fd)
            except OSError:
                continue
            if link.startswith("socket:["):
                inode = int(link[8:-1])
                if inode in socks:
                    found[pid].add(socks[inode])
                    seen.add(inode)
    return dict(found), len(set(socks) - seen)


# ---------------------------------------------------------------- interpreters (diagnosis interpreter_recover 1a-1d)
PROBE = textwrap.dedent("""\
    import json, site, sys
    r = {"v": sys.version.split()[0], "venv": sys.prefix != sys.base_prefix, "usersite": bool(site.ENABLE_USER_SITE),
         "userpath": site.getusersitepackages()}
    try:
        import pandas as pd
        r["pandas"] = pd.__version__
        r["from"] = pd.__file__.rsplit("/pandas/", 1)[0]
        try:
            r["pct_change"] = str(pd.Series([1.0, None, 3.0]).pct_change().tolist())
        except Exception as e:
            r["pct_change"] = type(e).__name__
    except Exception as e:
        r["pandas"] = None
        r["err"] = (type(e).__name__ + ": " + str(e))[:90]
    try:
        import numpy
        r["numpy"] = numpy.__version__
    except Exception:
        r["numpy"] = None
    print(json.dumps(r))
""")
STRIP = ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP", "PYTHONNOUSERSITE", "PYTHONPLATLIBDIR",
         "HERMES_REEXEC")
USERBASE_MARK = "HERMES_USERBASE_ADDED"  # scripts/py sets it beside a PYTHONUSERBASE it added (recover.py tier_env)
PY_NAME = re.compile(r"python(3(\.\d+)?)?")


def which_all(name: str) -> list:
    out = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if d and os.path.isfile(p) and os.access(p, os.X_OK) and p not in out:
            out.append(p)
    return out


def is_venv_python(path: str) -> bool:
    return (Path(path).parent.parent / "pyvenv.cfg").exists()


def candidates() -> list:
    """[(path, [where it came from])]. A venv python is kept apart from the binary it links to (the venv changes what
    it imports); two non-venv paths to the same binary are probed once."""
    found: dict = {}
    real_seen: dict = {}

    def add(path: str, label: str):
        if not path:
            return
        path = os.path.abspath(path)
        if path in found:
            found[path].append(label)
            return
        if os.path.exists(path) and not is_venv_python(path):
            real = os.path.realpath(path)
            if real in real_seen:
                found[real_seen[real]].append(f"{label} {path}")
                return
            real_seen[real] = path
        found[path] = [label]

    add(first_line(ROOT / "ops" / "python_path"), "ops/python_path")
    add(os.environ.get("HERMES_PY", ""), "HERMES_PY")
    add(sys.executable, "this run")
    listed = os.environ.get("HERMES_REPORT_PYTHONS")
    if listed is not None:  # tests list their own interpreters instead of the box's
        for p in listed.split(os.pathsep):
            add(p, "listed")
    else:
        for p in BOX_PYTHONS:
            add(p, "box")
        for p in sorted(glob.glob("/opt/hermes/tools/*/bin/python*")):
            if PY_NAME.fullmatch(os.path.basename(p)):
                add(p, "tools")
        for p in which_all("python3"):
            add(p, "PATH")
    return list(found.items())


def probe_envs() -> list:
    """The environments a job can meet, as recover.py's tiers define them: this one; a fresh shell running
    $(cat ops/python_path) (PYTHONPATH and friends removed, HOME kept, and no PYTHONUSERBASE that scripts/py added:
    run through the launcher, this process carries one the agent's shell never had); and that plus
    PYTHONUSERBASE=<data root>/.local (what scripts/py gives). Two that come out identical are probed once, under
    both labels."""
    bare = {k: v for k, v in os.environ.items() if k not in STRIP}
    added = bare.pop(USERBASE_MARK, "")
    if added and bare.get("PYTHONUSERBASE") == added:
        del bare["PYTHONUSERBASE"]
    out = []
    for label, env in (("env", dict(os.environ)), ("fresh shell: no PYTHONPATH", bare),
                       (f"PYTHONUSERBASE={DATA_ROOT}/.local", {**bare, "PYTHONUSERBASE": str(DATA_ROOT / ".local")})):
        same = next((i for i, (_, e) in enumerate(out) if e == env), None)
        if same is None:
            out.append((label, env))
        else:
            out[same] = (f"{out[same][0]} = {label}", env)
    return out


def probe(python: str, env: dict) -> str:
    try:
        p = subprocess.run([python, "-B", "-c", PROBE], cwd="/", capture_output=True, text=True, timeout=45,
                           stdin=subprocess.DEVNULL, env={**env, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        return "probe timed out after 45s"
    except OSError as exc:
        return f"does not run: {exc}"
    try:
        r = json.loads((p.stdout.strip().splitlines() or [""])[-1])
    except (json.JSONDecodeError, IndexError):
        return f"exit {p.returncode}: {snip(p.stderr or p.stdout, 120)}"
    user = f"on {r.get('userpath')}" if r["usersite"] else "off"
    head = f"{r['v']} venv {'yes' if r['venv'] else 'no'}, user site {user}"
    if not r.get("pandas"):
        return f"{head}: no pandas ({r.get('err')})"
    return (f"{head}: pandas {r['pandas']} from {r.get('from')}, numpy {r.get('numpy')}, "
            f"pct_change([1, nan, 3]) {r.get('pct_change')}")


def parent_env() -> str:
    """The shell that started this report, as it was started. Under scripts/py this process's own PYTHONPATH and
    PYTHONUSERBASE are the launcher's (it execs python, so the parent is the agent's shell, not the launcher)."""
    ppid = os.getppid()
    if not (PROC / str(ppid)).is_dir():
        return f"parent pid {ppid}: no /proc here, its environment is not readable"
    env = proc_env(ppid, PATH_VARS)
    return (f"parent pid {ppid} ({snip(proc_cmd(ppid), 60, end=False)}) started with: "
            + " ".join(f"{k}={env.get(k, 'unset')}" for k in PATH_VARS))


def sec_interpreters(say):
    env = os.environ
    say(f"this run: {sys.executable} {sys.version.split()[0]} venv {'yes' if sys.prefix != sys.base_prefix else 'no'}")
    launcher = bool(env.get(USERBASE_MARK)) and env.get(USERBASE_MARK) == env.get("PYTHONUSERBASE")
    say("env: " + " ".join(f"{k}={env[k] if k in env else 'unset'}"
                           for k in ("HOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONHOME", "VIRTUAL_ENV", "HERMES_PY"))
        + (" (PYTHONUSERBASE added by scripts/py, not the shell's)" if launcher else ""))
    say(parent_env())
    say(f"python3 on PATH: {which_all('python3') or 'none'}")
    cfg = VENV / "pyvenv.cfg"
    try:
        say(f"{cfg}: " + "; ".join(ln.strip() for ln in read_text(cfg).splitlines() if ln.strip()))
    except OSError:
        say(f"{cfg}: missing")
    pp = ROOT / "ops" / "python_path"
    if pp.exists():
        age = int(time.time() - pp.stat().st_mtime)
        say(f"ops/python_path written {age}s ago"  # the age first: a long path must not push it past the cut
            + (" (scripts/py rewrites it when it fails; this may be that rewrite)" if age < 600 else "")
            + f": {first_line(pp)!r}, {describe(pp)}")
    else:
        say("ops/python_path: missing")
    envs = probe_envs()
    for path, labels in candidates():
        if not os.path.exists(path):
            say(f"{path} ({', '.join(labels)}): missing")
            continue
        if not os.access(path, os.X_OK) or os.path.isdir(path):
            say(f"{path} ({', '.join(labels)}): not executable")
            continue
        if not re.fullmatch(r"python[\d.]*", os.path.basename(path)):
            # ops/python_path has been hand-written before (2026-12-09); whatever else it names is not run
            say(f"{path} ({', '.join(labels)}): not named like a python, not run")
            continue
        real = os.path.realpath(path)
        say(f"{path} ({', '.join(labels)})" + (f" -> {real}" if real != path else ""))
        for label, e in envs:
            say(f"  [{label}] {probe(path, e)}")


def sec_keys(say):
    names = env_entries()
    # a file this user cannot read is not a missing key; and its values then cannot be redacted by value
    unreadable = env_file().exists() and not os.access(env_file(), os.R_OK)
    if unreadable:
        say(f"{env_file()}: exists but this user ({os.getuid() if hasattr(os, 'getuid') else '?'}) cannot read it; "
            "key presence unknown, and redaction falls back to name=value and token patterns")
    for k in KEYS:
        state = ("present" if names[k] else "empty") if k in names else "unknown" if unreadable else "missing"
        say(f"{k} in {env_file()} {state}; in this process env {'set' if os.environ.get(k) else 'unset'}")
    try:
        mode = oct(env_file().stat().st_mode & 0o777)
    except OSError:
        mode = "missing"
    stray = len(env_stray())  # a pasted key would print as a 'name'; such lines are counted, never listed
    say(f"{env_file()}: mode {mode}, {len(names)} names; others {sorted(set(names) - set(KEYS)) or 'none'}"
        + (f"; {stray} lines that are not NAME=value (not shown)" if stray else ""))
    cfg = DATA_ROOT / "config.yaml"
    lines = _env_lines(cfg)
    if not lines and not cfg.exists():
        say(f"{cfg}: missing")
        return
    for word in ("coinalyze", "laevitas"):
        hits = [ln for ln in lines if word in ln.lower()]
        keys = sorted({ln.split(":", 1)[0].strip().strip("-").strip().strip("'\"") for ln in hits if ":" in ln})
        keys = [k for k in keys if re.fullmatch(r"[\w.-]{1,60}", k)]
        say(f"{cfg}: {len(hits)} lines mention {word}; their key names (values never shown) {keys or 'none'}")


# ---------------------------------------------------------------- coinalyze (diagnosis coinalyze 1-6, verify 2 and 4)
REQUESTED = re.compile(r"([a-z-]+-history): (\d+) -> (\d+) \((\d+) symbols\)")


def bar_stamp(t) -> str:
    if isinstance(t, (int, float)) and t % DAY:
        return iso(t)
    return day(t) or str(t)


def peek_big(path: Path) -> str:
    """The symbols map and newest bar stamp of a file too big to parse, read from its first and last megabyte."""
    size = path.stat().st_size
    with open(path, "rb") as fh:
        head = fh.read(1 << 20).decode("utf-8", errors="replace")
        fh.seek(max(0, size - (1 << 20)))
        tail = fh.read().decode("utf-8", errors="replace")
    tokens = None
    for text in (head, tail):
        m = re.search(r'"symbols"\s*:\s*(\{[^{}]*\})', text)
        if m:
            try:
                tokens = sorted(json.loads(m.group(1)))
                break
            except ValueError:
                continue
    stamps = [int(t) for t in re.findall(r'"t"\s*:\s*(\d+)', tail)]
    return (f"symbols map {len(tokens)} {tokens[:12]}" if tokens is not None else "symbols map not in the first or last MB") \
        + f"; newest 't' in the last MB {bar_stamp(max(stamps)) if stamps else None}"


def sec_coinalyze(say):
    raw = ROOT / "data" / "raw"
    files = sorted(raw.glob("coinalyze_*.json"))
    say(f"data/raw/coinalyze_*.json: {len(files)} files {[p.name for p in files]}")
    for p in files:
        fact(say, p.name, lambda p=p: coinalyze_file(p, say))
    fact(say, "ops/coinalyze_status.json", lambda: coinalyze_status(say))
    fact(say, "results/*_daily_refresh.json", lambda: refresh_records(say))
    fact(say, "data/rate_bucket.json", lambda: rate_bucket(say))
    log429 = ROOT / "ops" / "logs" / "coinalyze_429.log"
    if log429.exists():
        for line in tail_lines(log429, 3):
            say(f"coinalyze_429.log: {line}")


def coinalyze_file(p: Path, say) -> None:
    """Series, duplicates, bars, non-midnight bars, empty series, and who lags the newest bar (coinalyze verify 2)."""
    st = p.stat()
    head = f"{p.name} {mb(st.st_size)} mtime {iso(st.st_mtime)}"
    if st.st_size > PARSE_LIMIT:
        say(f"{head}: not parsed (over {PARSE_LIMIT >> 20} MB); {peek_big(p)}")
        return
    payload = load_json(p)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        say(f"{head}: no 'data' list (top level {type(payload).__name__})")
        return
    smap = payload.get("symbols") if isinstance(payload.get("symbols"), dict) else {}
    token = {v: k for k, v in smap.items()}
    series = [(s.get("symbol"), s.get("history") or []) for s in data if isinstance(s, dict)]
    counts = Counter(sym for sym, _ in series)
    bars = [b for _, h in series for b in h if isinstance(b, dict)]
    non_mid = sum(1 for b in bars if isinstance(b.get("t"), (int, float)) and b["t"] % DAY)
    empty = [token.get(sym, sym) for sym, h in series if not h]
    unsorted = sum(1 for _, h in series if any(a.get("t", 0) > b.get("t", 0) for a, b in zip(h, h[1:])))
    say(f"{head}: series {len(series)} unique {len(counts)} dupes {[k for k, v in counts.items() if v > 1][:5]} "
        f"symbols_map {len(smap)} bars {len(bars)} non_midnight {non_mid} empty {len(empty)} {empty[:4]} "
        f"unsorted {unsorted}")
    lasts = {sym: h[-1].get("t") for sym, h in series if h and isinstance(h[-1], dict)}
    lasts = {k: v for k, v in lasts.items() if isinstance(v, (int, float))}
    if not lasts:
        return
    newest = max(lasts.values())
    behind = sorted((t, token.get(sym, sym)) for sym, t in lasts.items() if t < newest)
    gaps = {}
    for sym, h in series:
        ts = [b.get("t") for b in h if isinstance(b, dict) and isinstance(b.get("t"), (int, float)) and not b["t"] % DAY]
        missing = sum(int((b - a) // DAY) - 1 for a, b in zip(ts, ts[1:]) if b - a > DAY)
        if missing:
            gaps[token.get(sym, sym)] = missing
    gate = {tok: bar_stamp(lasts[smap[tok]]) if smap.get(tok) in lasts else
            ("no bars" if tok in smap else "not in the symbols map") for tok in ("BTC", "ETH")}
    say(f"  newest last bar {bar_stamp(newest)}; gate {gate}; behind it {len(behind)} "
        f"{[f'{tok} {bar_stamp(t)}' for t, tok in behind[:5]]}; interior day gaps {len(gaps)} series "
        f"{dict(sorted(gaps.items(), key=lambda kv: -kv[1])[:4])}")


def coinalyze_status(say) -> None:
    status = ROOT / "ops" / "coinalyze_status.json"
    if status.exists():
        s = load_json(status)
        rae = s.get("retry_after_epoch")
        wait = f" ({int(rae - time.time())}s from now)" if isinstance(rae, (int, float)) else ""
        say(f"ops/coinalyze_status.json: status {s.get('status')} ts {s.get('ts')} behind {compact(s.get('behind'))} "
            f"retry_after {iso(rae) if rae else rae}{wait}")
        eps = s.get("endpoints") if isinstance(s.get("endpoints"), dict) else {}
        say("  endpoints: " + ("; ".join(
            f"{ep.replace('-history', '')} {e.get('last_day')} live {e.get('live')} dead {e.get('dead')} of "
            f"{e.get('series')}" for ep, e in eps.items() if isinstance(e, dict)) or "none"))
    else:
        say("ops/coinalyze_status.json: missing (only the new refresh_coinalyze.py writes it)")


def refresh_records(say) -> None:
    """What the scheduler's refresh asked the vendor for: its 300-character tails keep the '(N symbols)' lines."""
    recs = sorted((ROOT / "results").glob("*_daily_refresh.json"))
    tally = Counter()
    for p in recs:
        try:
            tally.update((m.group(1), int(m.group(4))) for m in REQUESTED.finditer(read_text(p, 1 << 20)))
        except OSError:
            continue
    say(f"'(N symbols)' requests in {len(recs)} results/*_daily_refresh.json tails: "
        + (", ".join(f"{ep} {n} symbols x{c}" for (ep, n), c in sorted(tally.items())) or "none"))
    for p in recs[-3:]:
        r = load_json(p)
        res = (r.get("result") or {}) if isinstance(r, dict) else {}
        tail = str(res.get("tail") or "")
        req = [f"{m.group(1)} {day(m.group(2))}..{day(m.group(3))} ({m.group(4)} symbols)" for m in REQUESTED.finditer(tail)]
        summary = [ln for ln in tail.splitlines() if ln.startswith("SUMMARY")]
        stops = sum(1 for ln in tail.splitlines() if "stopped" in ln)
        say(f"{p.name}: ran_at {r.get('ran_at')} exit {res.get('exit')} ok {res.get('ok')} requested {req or 'none in tail'} "
            f"stopped lines {stops}" + (f"; {snip(summary[-1], 120)}" if summary else ""))


def rate_bucket(say) -> None:
    bucket = ROOT / "data" / "rate_bucket.json"
    if bucket.exists():
        s, now, parts = load_json(bucket), time.time(), []
        for k, v in sorted(s.items()) if isinstance(s, dict) else []:
            if isinstance(v, list):  # old keys hold stamps; the new coinalyze key holds [stamp, cost, tier]
                recent = []
                for e in v:
                    if isinstance(e, (int, float)):
                        t, cost = e, 1
                    elif isinstance(e, list) and e:
                        t, cost = e[0], e[1] if len(e) > 1 and isinstance(e[1], (int, float)) else 1
                    else:
                        continue
                    if isinstance(t, (int, float)) and now - t < 60:
                        recent.append(cost)
                parts.append(f"{k} {len(recent)} calls/{sum(recent)} units in the last 60s")
            elif isinstance(v, dict):
                left = {a: round(b - now) if isinstance(b, (int, float)) else b for a, b in v.items()}
                parts.append(f"{k} {compact(left)} (seconds from now)")
        say(f"data/rate_bucket.json mtime {iso(bucket.stat().st_mtime)}: {'; '.join(parts) or 'empty'}")
    else:
        say("data/rate_bucket.json: missing")


# ---------------------------------------------------------------- who else uses the Coinalyze key (coinalyze 4)
VENDOR_PROC = re.compile(r"coinalyze|build_universe|rs_daemon|refresh_|recover\.py|python[0-9.]* /tmp/|/tmp/\S+\.py", re.I)
SCAN_SKIP = {".git", "__pycache__", "node_modules", "site-packages", ".cache", ".local"}


def registered_pids() -> set:
    out = set()
    for p in (ROOT / "ops" / "pids").glob("*.pid"):
        try:
            out.add(int(first_line(p)))
        except ValueError:
            continue
    return out


def file_contains(path: str, needle: bytes, limit: int) -> bool:
    with open(path, "rb") as fh:
        carry, read = b"", 0
        while read < limit:
            block = fh.read(1 << 20)
            if not block:
                return False
            if needle in carry + block:
                return True
            carry, read = block[-len(needle):], read + len(block)
    return False


def scan_for(needle: bytes, roots: list, days: int, seconds: float, skip: set) -> tuple:
    """Regular files changed in the last `days` that contain needle: (hits, scanned, stopped early). Stays on each
    root's filesystem, follows no symlink, opens no fifo or socket, and stops at the time budget."""
    hits, scanned, cutoff, t0 = [], 0, time.time() - days * DAY, time.time()
    for root in roots:
        try:
            dev = os.lstat(root).st_dev
        except OSError:
            continue
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            dirnames[:] = sorted(d for d in dirnames if d not in SCAN_SKIP
                                 and os.path.join(dirpath, d) not in skip and _same_dev(os.path.join(dirpath, d), dev))
            for name in sorted(filenames):
                if time.time() - t0 > seconds:
                    return hits, scanned, True
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_mtime < cutoff or st.st_size > 32 * 1024 * 1024:
                    continue
                scanned += 1
                try:
                    if file_contains(full, needle, st.st_size):
                        hits.append(full)
                except OSError:
                    continue
    return hits, scanned, False


def _same_dev(path: str, dev: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return st.st_dev == dev and not stat.S_ISLNK(st.st_mode)


def sec_consumers(say):
    if not (PROC / "net").exists():
        say("no /proc here: process and connection checks skipped")
    else:
        mine, daemons = {os.getpid(), os.getppid()}, registered_pids()
        rows = []
        for pid in pids():
            cmd = proc_cmd(pid)
            if pid in mine or not cmd:
                continue
            vendor = bool(VENDOR_PROC.search(cmd))
            if vendor or ("python" in cmd and pid not in daemons):
                ppid, start = proc_start(pid)
                rows.append((not vendor, pid, f"pid {pid} ppid {ppid} started {iso(start) if start else '?'} {cmd}"))
        rows.sort()  # the ones naming the vendor, a refresh, recover or /tmp first; other python after
        say(f"processes naming coinalyze/refresh_/recover/rs_daemon//tmp ({sum(not r[0] for r in rows)}), "
            f"other python not in ops/pids ({sum(r[0] for r in rows)}):")
        for row in rows[:8]:
            say(f"  {row[2]}")
        conns, unmapped = connections_443()
        say(f"established TCP to port 443: {sum(len(v) for v in conns.values())} remote addresses in {len(conns)} "
            f"processes, {unmapped} sockets of other users (no DNS lookup; Cloudflare addresses are shared, a lead only)")
        for pid, ips in sorted(conns.items())[:4]:
            say(f"  pid {pid} {snip(proc_cmd(pid), 90, end=False)} -> {sorted(ips)[:4]}")
    try:
        others = [f for f in git(ROOT, "ls-files", "--others", "--", "*.py").splitlines() if "__pycache__" not in f]
        vendor = [f for f in others if file_contains(str(ROOT / f), b"coinalyze.net", 8 << 20)]
        say(f"untracked .py files in the repo: {len(others)}; naming coinalyze.net {vendor or 'none'}")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        say(f"untracked .py files: unavailable ({snip(exc, 120)})")
    say(f"scripts/rs_daemon.py: {describe(ROOT / 'scripts' / 'rs_daemon.py')}")
    roots = [str(DATA_ROOT), str(SCAN_TMP)]
    hits, scanned, stopped = scan_for(b"api.coinalyze.net", roots, 3, 40, {str(ROOT / "data")})
    try:  # committed, unchanged repo code (refresh_coinalyze.py, this script) is a known caller, not a lead
        known = set(git(ROOT, "ls-files").splitlines()) - set(git(ROOT, "ls-files", "-m").splitlines())
    except (RuntimeError, OSError, subprocess.SubprocessError):
        known = set()
    leads = sorted((lead_kind(h), h) for h in hits if rel(h) not in known)
    kinds = Counter(k for k, _ in leads)
    say(f"files naming api.coinalyze.net changed in the last 3 days: {len(leads)} ({kinds[0]} scripts, {kinds[1]} "
        f"other, {kinds[2]} logs) besides {len(hits) - len(leads)} committed unchanged repo files, of {scanned} "
        f"scanned{' (stopped at the 40s budget)' if stopped else ''}; under {roots}, not {rel(ROOT / 'data')}, .git, "
        f".local")
    for _, h in leads[:7]:  # scripts first: the agent's own transcripts and logs name the host too
        say(f"  {h}")


def lead_kind(path: str) -> int:
    """0 a script or an executable (what could be calling the vendor), 1 other files, 2 logs and record streams."""
    name = os.path.basename(path)
    if name.endswith((".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl")):
        return 0
    try:
        if os.stat(path).st_mode & 0o111:
            return 0
    except OSError:
        pass
    return 2 if name.endswith((".log", ".jsonl")) or ".log." in name else 1


# ---------------------------------------------------------------- panel (coinalyze 3, basis_iv_rv 4)
def blank(cell: str) -> bool:
    return cell.strip() in ("", "nan", "NaN")


def sec_panel(say):
    path = ROOT / "data" / "panel.csv"
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        rows = [r for r in csv.reader(fh) if r]
    if not rows:
        say(f"data/panel.csv: empty, {describe(path)}")
        return
    head, body = rows[0], rows[1:]
    if not body:
        say("data/panel.csv: header only")
        return
    end = body[-1][0][:10]
    try:
        age = f"{(today() - date.fromisoformat(end)).days}d"
    except ValueError:
        age = "?"
    say(f"data/panel.csv rows {len(body)} first {body[0][0][:10]} panel_end {end} age {age} columns {len(head) - 1} "
        f"mtime {iso(path.stat().st_mtime)}")
    by_last = defaultdict(list)
    for i, col in enumerate(head[1:], 1):
        last = next((r[0][:10] for r in reversed(body) if i < len(r) and not blank(r[i])), None)
        by_last[last].append(col)
    for last in sorted(by_last, key=lambda d: d or "", reverse=True):
        say(f"last non-blank {last}: {', '.join(by_last[last])}")
    dates = []
    for r in body:
        try:
            dates.append(date.fromisoformat(r[0][:10]))
        except ValueError:
            continue
    gaps = [(a, b) for a, b in zip(dates, dates[1:]) if (b - a).days > 1]
    say(f"calendar gaps {len(gaps)} ({sum((b - a).days - 1 for a, b in gaps)} missing days), latest "
        f"{[f'{a}..{b}' for a, b in gaps[-3:]]}; duplicate dates {len(dates) - len(set(dates))}")
    runs = []  # the last 14 rows, consecutive rows with the same blank columns joined
    for r in body[-14:]:
        blanks = tuple(head[i] for i in range(1, len(head)) if i >= len(r) or blank(r[i]))
        if runs and runs[-1][2] == blanks:
            runs[-1][1], runs[-1][3] = r[0][:10], runs[-1][3] + 1
        else:
            runs.append([r[0][:10], r[0][:10], blanks, 1])
    for first, last, blanks, n in runs:
        say(f"{first if n == 1 else f'{first}..{last} ({n} rows)'} blanks: {', '.join(blanks) or 'none'}")


# ---------------------------------------------------------------- laevitas raw (basis_iv_rv 1-2, 5)
def rows_of(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return payload["items"]
    return []


def row_day(row) -> str | None:
    if isinstance(row, dict) and isinstance(row.get("date"), (int, float)) and not isinstance(row.get("date"), bool):
        return day(row["date"])
    return None


def by_day(paths) -> dict:
    out = {}
    for p in paths:
        try:
            for r in rows_of(load_json(Path(p))):
                d = row_day(r)
                if d:
                    out[d] = r
        except (OSError, ValueError):
            continue
    return out


def fmt_num(v) -> str:
    return f"{v:.4g}" if isinstance(v, float) else str(v)


def atm_iv_overlap(raw: Path, say) -> None:
    """Whether the v1 gap file and the MCP-era atmiv files agree on the days both hold (basis_iv_rv 1): the same
    tenor keys and the same 7/30/90 values mean the splice is safe; a level or unit change shows here."""
    for asset in ("btc", "eth"):
        old = by_day(sorted(raw.glob(f"atmiv_{asset}_*.json")))
        new = by_day([raw / f"atm_iv_{asset}_gap.json"])
        both = sorted(set(old) & set(new))
        keys = (f"; keys atmiv {sorted(k for k in old[max(old)] if k != 'date')} "
                f"gap {sorted(k for k in new[max(new)] if k != 'date')}") if old and new else ""
        say(f"atm_iv {asset}: atmiv_{asset}_* last {max(old) if old else None}; atm_iv_{asset}_gap span "
            f"{(min(new), max(new)) if new else None}; overlap {len(both)} days{keys}")
        if both:
            say(f"  7/30/90 atmiv vs gap: " + "; ".join(
                f"{d[5:]} [{', '.join(fmt_num(old[d].get(k)) for k in ('7', '30', '90'))}] "
                f"[{', '.join(fmt_num(new[d].get(k)) for k in ('7', '30', '90'))}]" for d in both[-5:]))


def sec_laevitas(say):
    raw, cutoff, older = ROOT / "data" / "raw", (today() - timedelta(days=60)).isoformat(), {}
    atm_iv_overlap(raw, say)  # first: the files below can fill the section's budget
    for stem in LAEVITAS_STEMS:
        files = sorted(raw.glob(f"{stem}*.json"))
        if not files:
            say(f"{stem}: no data/raw/{stem}*.json")
            continue
        for p in files:
            st = p.stat()
            if st.st_size > PARSE_LIMIT:
                say(f"{p.name}: {mb(st.st_size)}, not parsed")
                continue
            try:
                payload = load_json(p)
            except (OSError, ValueError) as exc:
                say(f"{p.name}: unreadable ({type(exc).__name__}), mtime {iso(st.st_mtime)}")
                continue
            rows = rows_of(payload)
            days = [d for d in map(row_day, rows) if d]
            last = max(days) if days else None
            if last and last < cutoff:
                older.setdefault(stem, []).append(last)
                continue
            odd = sum(1 for r in rows if isinstance(r, dict) and "date" in r and row_day(r) is None)
            keys = sorted(k for k in rows[-1] if k != "date") if rows and isinstance(rows[-1], dict) else []
            shape = "list" if isinstance(payload, list) else f"{type(payload).__name__} (panel.load_basis needs a list)"
            say(f"{p.name}: {shape} rows {len(rows)} last {last} mtime {iso(st.st_mtime)} keys {keys}"
                + (f" non-numeric dates {odd}" if odd else ""))
    if older:
        say(f"files ending before {cutoff}, not shown (count, newest last day): "
            + ", ".join(f"{s} {len(v)} {max(v)}" for s, v in older.items()))


# ---------------------------------------------------------------- heat and the hosted dashboard (basis_iv_rv 3, 6)
def sec_heat(say):
    heat = ROOT / "reports" / "heat_data.json"

    def heat_data():
        h = load_json(heat)
        dates = (h.get("dates") or []) if isinstance(h, dict) else []
        say(f"reports/heat_data.json last {dates[-1] if dates else None} n {len(dates)} {describe(heat)}")
    if heat.exists():
        fact(say, f"reports/heat_data.json ({describe(heat)})", heat_data)
    else:
        say("reports/heat_data.json: missing")
    for p in ("data/raw/basis_btc_d.json", "data/raw/basis_eth_d.json"):
        say(f"{p}: {describe(ROOT / p)}")
    ledger = ROOT / "research" / "ledger.csv"
    if ledger.exists():
        for line in tail_lines(ledger, 3):
            say(f"research/ledger.csv: {snip(line, 200, end=False)}")
    else:
        say("research/ledger.csv: missing")
    try:
        st = git(ROOT, "status", "--porcelain", "--", "reports/heat_data.json").strip()
        say(f"git status reports/heat_data.json: {st or 'clean'}")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        say(f"git status reports/heat_data.json: unavailable ({snip(exc, 100)})")


def last_value_date(series: dict, key: str):
    vals, dates = series.get(key) or [], series.get("date") or []
    for i in range(min(len(vals), len(dates)) - 1, -1, -1):
        if vals[i] is not None:
            return dates[i]
    return None


def sec_dashboard(say):
    dash = ROOT / "dashboard"
    path = dash / "data.json"
    d = load_json(path)
    s = d.get("series") or {}
    dates = s.get("date") or []
    meta = d.get("meta") or {}
    say(f"dashboard/data.json {mb(path.stat().st_size)} mtime {iso(path.stat().st_mtime)}: series {len(s)} dates "
        f"{len(dates)} last {dates[-1] if dates else None} panel_end {d.get('panel_end')} "
        f"generated_at {d.get('generated_at')}")
    as_of = meta.get("as_of") if isinstance(meta.get("as_of"), dict) else {}
    # every key, packed: one JSON line was cut at 300 characters before 'macro' (macro_health 1 needs it)
    line = "meta.as_of (UTC):"
    for k, v in sorted(as_of.items()):
        v = v[5:16] if isinstance(v, str) and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", v) else compact(v)
        if len(line) + len(k) + len(v) + 2 > 280:
            say(line)
            line = "  as_of cont.:"
        line += f" {k} {v}"
    say(line)
    for row in d.get("data_health") or []:
        say(f"data_health {row.get('series')}: last {row.get('last')} rows {row.get('rows')} status {row.get('status')}"
            + (f" note {snip(row.get('note'), 80)}" if row.get("note") else ""))
    keys = ("atm_iv_btc", "basis_btc", "oiw_funding_btc", "rv_btc", "heat", "forecast_btc_10d", "rr_btc")
    say(f"last non-null: {compact({k: last_value_date(s, k) for k in keys})}")
    regime = d.get("regime") if isinstance(d.get("regime"), dict) else {}
    # the values, not the prose: its note cut the line before score and zone (basis_iv_rv missed: null score, 'middle')
    prose = sorted(k for k, v in regime.items() if isinstance(v, str) and len(v) > 40)
    values = {k: v for k, v in regime.items() if k not in prose}
    say(f"regime {snip(compact(values), 220, end=False)} (text fields left out: {prose})")
    factors = [(f.get("name"), f.get("value")) for f in d.get("factors") or [] if isinstance(f, dict)]
    say(f"factors {snip(compact(factors), 220, end=False)}")
    say(f"macro series {sorted(k for k in s if k.startswith('macro_'))}")
    if (dash / ".git").exists():
        try:
            say(f"dashboard git status data.json: {git(dash, 'status', '--porcelain', '--', 'data.json').strip() or 'clean'}")
            for line in git(dash, "log", "--format=%h %ci %an %s", "-4").splitlines():
                say(f"dashboard log {line}")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            say(f"dashboard git: unavailable ({snip(exc, 100)})")


# ---------------------------------------------------------------- recover and the scheduled jobs
START = "== recover --refresh start"
RUN_WITH = re.compile(r"^recover (refresh|all|check|background) \S+ with (.*)$")


def recover_runs(log: Path) -> tuple:
    """(runs, background starts, the last run's lines). A run is a start line (background), its 'recover <mode> ...
    with <python>' line and its SUMMARY; a 'recover <mode>' line with no start before it is a run of its own."""
    runs, starts, current, segment = deque(maxlen=8), 0, None, deque(maxlen=400)
    for i, line in enumerate(stream(log), 1):
        m = RUN_WITH.match(line)
        if line.startswith(START) or (m and (current is None or current["with"])):
            if current:
                runs.append(current)
            current = {"at": i, "start": line[len(START):].strip() if line.startswith(START) else "(no start line)",
                       "with": "", "summary": ""}
            starts += line.startswith(START)
            segment.clear()
        if m and current is not None:
            current["with"] = f"{m.group(1)} with {m.group(2)}"
        if line.startswith("SUMMARY") and current is not None:
            current["summary"] = line[len("SUMMARY "):]
        segment.append(line)
    if current:
        runs.append(current)
    return list(runs), starts, list(segment)


def sec_recover(say):
    log = ROOT / "ops" / "logs" / "recover.log"
    if log.exists():
        runs, starts, segment = recover_runs(log)
        say(f"ops/logs/recover.log {describe(log)}: {starts} background starts; the last {len(runs)} runs:")
        for r in runs:
            say(f"{r['at']}: start {r['start']} | {r['with'] or 'no interpreter line'} | "
                f"{r['summary'] or 'no SUMMARY (still running or crashed)'}")
        # every FAIL and the coinalyze step (its SUMMARY says what is behind); the other OK steps by name only, so
        # the first steps of a long run are not the ones cut
        steps = [ln for ln in segment if ln.startswith(("OK  ", "FAIL"))]
        shown = [ln for ln in steps if ln.startswith("FAIL") or ln.split()[1:2] == ["coinalyze"]]
        oks = [ln.split()[1] for ln in steps if ln not in shown and len(ln.split()) > 1]
        say(f"last run in the log: {len(steps)} steps, {sum(ln.startswith('FAIL') for ln in steps)} FAIL; "
            f"other OK steps: {', '.join(oks) or 'none'}")
        for line in shown[:9]:
            say(f"  {line}")
    else:
        say("ops/logs/recover.log: missing")
    for p in sorted((ROOT / "results").glob("*_recover.json"))[-2:]:
        try:
            r = load_json(p)
            failed = [s.get("step") for s in r.get("steps") or [] if not s.get("ok")]
            say(f"{p.name}: mode {r.get('mode')} interpreter {r.get('interpreter')} jobs_python {r.get('jobs_python')} "
                f"tier {r.get('jobs_python_tier')} panel_end {r.get('panel_end')} written {r.get('written_utc')} "
                f"failed {failed or 'none'} launch_env {compact(r.get('launch_env'))}")
        except (OSError, ValueError) as exc:
            say(f"{p.name}: unreadable ({type(exc).__name__})")
    try:
        st = git(ROOT, "status", "--porcelain", "--", "results/*_recover.json").strip()
        say(f"git status results/*_recover.json: {' | '.join(st.splitlines()) or 'clean'}")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        say(f"git status results/*_recover.json: unavailable ({snip(exc, 100)})")
    marker = ROOT / "ops" / "catchup_last"
    say(f"ops/catchup_last: {first_line(marker)!r}, {describe(marker)}" if marker.exists() else "ops/catchup_last: missing")
    hlog = ROOT / "ops" / "health.log"
    if hlog.exists():  # who started the 12-08 14:12 and 12-10 runs (interpreter 1a): a catch-up or a supervisor restart
        n, last = grep_tail(hlog, r"Z catch_up ", 4)
        say(f"ops/health.log catch_up lines (one per attempt): {n}")
        for line in last:
            say(f"  {line}")
        # ensure_supervisor writes a line every hour; only one that found a daemon dead, started one, saw the box
        # restart or failed is news (since 2026-12-17 the line names the dead first: 'checked 14, dead [], started [],')
        n, last = grep_tail(hlog, r"Z ensure_supervisor (?!supervise: checked \d+, (dead \[\], )?started \[\], "
                                  r"skipped disabled \[[^\]]*\]\s*$)", 3)
        say(f"ops/health.log ensure_supervisor lines that started a daemon or failed: {n}")
        for line in last:
            say(f"  {line}")


SCHED_RUN = re.compile(r"^(\d{4}-\d{2}-\d{2})T\S+ scheduler: cycle \d+ ok in [\d.]+s .*?\"ran\": \[([^\]]*)\]")


def scheduler_runs(days: tuple) -> dict:
    """{date: Counter(job -> runs)} from ops/logs/scheduler.log for the given dates."""
    out = {d: Counter() for d in days}
    log = ROOT / "ops" / "logs" / "scheduler.log"
    if not log.exists():
        return out
    for line in stream(log):
        m = SCHED_RUN.match(line)
        if m and m.group(1) in out:
            out[m.group(1)].update(re.findall(r'"(\w+)"', m.group(2)))
    return out


def job_line(d: str, job: str, r) -> str:
    """One scheduler record. laevitas_snapshot.py writes its own result under the record's name, so a file there
    can be that result rather than the scheduler's record; it is named as such, not read as a run."""
    res = r.get("result") if isinstance(r, dict) else None
    if not isinstance(res, dict):
        if not isinstance(r, dict):
            return f"{d} {job}: not a scheduler record (a JSON {type(r).__name__})"
        return (f"{d} {job}: not a scheduler record (keys {sorted(r)[:8]}; "
                f"provenance {'yes' if 'provenance' in r else 'no'})")
    extra = f" attempts {r['attempts']}" if "attempts" in r else ""
    extra += " final" if r.get("final") else ""
    extra += f" skipped {res['skipped']}" if res.get("skipped") else ""
    return (f"{d} {job}: ran_at {str(r.get('ran_at'))[11:16]} exit {res.get('exit')} ok {res.get('ok')}{extra} "
            f"tail {snip(res.get('tail'), 160)}")


def sec_jobs(say):
    days = ((today() - timedelta(days=1)).isoformat(), today().isoformat())
    for d in days:
        missing = []
        for job in JOBS:
            p = ROOT / "results" / f"{d}_{job}.json"
            if not p.exists():
                missing.append(job)
                continue
            try:
                say(job_line(d, job, load_json(p)))
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                say(f"{d} {job}: unreadable ({type(exc).__name__})")
        if missing:
            say(f"{d} no record: {', '.join(missing)}")
    for d, runs in scheduler_runs(days).items():
        say(f"scheduler.log runs {d}: " + (", ".join(f"{k} {v}" for k, v in sorted(runs.items())) or "none"))


def sec_ls_board(say):
    results = ROOT / "results"
    for p in sorted(results.glob("*_ls_board.unstamped.json"))[-4:]:
        text = read_text(p)
        try:
            d = json.loads(text)
        except ValueError:
            d = {}
        say(f"{p.name}: unstamped_reason {snip(d.get('unstamped_reason'), 160, end=False)!r} as_of {d.get('as_of')} "
            f"NaN in file {text.count('NaN')}")
    stamped = sorted(p for p in results.glob("*_ls_board.json"))
    say(f"stamped results/*_ls_board.json: {len(stamped)}, newest {stamped[-1].name if stamped else None}")
    key = ROOT / "dashboard" / "keys" / "ls_board.json"
    if key.exists():
        text = read_text(key)
        try:
            as_of = json.loads(text).get("as_of")
        except (ValueError, AttributeError):
            as_of = "unreadable"
        say(f"dashboard/keys/ls_board.json: as_of {as_of} NaN in file {text.count('NaN')} {describe(key)}")
    else:
        say("dashboard/keys/ls_board.json: missing")
    xs = ROOT / "data" / "panel_xs"
    if xs.is_dir():
        venues = Counter(n.split("_", 1)[0] for n in os.listdir(xs) if n.endswith(".csv"))
        say(f"data/panel_xs files by venue prefix: {dict(sorted(venues.items()))}")
        sol = xs / "binance_SOLUSDT.csv"
        if sol.exists():
            say(f"binance_SOLUSDT.csv last 14 dates: {[ln.split(',', 1)[0][:10] for ln in tail_lines(sol, 14)]}")


# ---------------------------------------------------------------- data_guard and CAKEUSDT (macro_health 5)
def csv_facts(path: Path) -> str:
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        reader = csv.reader(fh)
        head = next(reader, [])
        rows = [r for r in reader if r]
    nonnull = {c: sum(1 for r in rows if i < len(r) and not blank(r[i])) for i, c in enumerate(head)}
    span = (rows[0][0][:10], rows[-1][0][:10]) if rows else None
    return f"columns {head} rows {len(rows)} span {span} non-null {compact(nonnull)}"


def listing(folder: Path) -> dict:
    """{name: (bytes, int mtime)} of the regular files in folder, as data_guard.scan sees them: no dot files, no
    *.tmp (the daemons still on the old code write <file>.csv.tmp beside the file), and a name renamed away between
    the listing and the stat is not there. panel_append rewrites every binance file all day, so that race is real."""
    out = {}
    for name in os.listdir(folder):
        if name.startswith(".") or name.endswith(".tmp"):
            continue
        try:
            st = os.lstat(folder / name)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out[name] = (st.st_size, int(st.st_mtime))
    return out


def sec_data_guard(say):
    man = ROOT / "ops" / "manifests"
    entries = {}
    if man.is_dir():
        names = sorted(os.listdir(man))
        current = [n for n in names if n.endswith(".json") and ".prev" not in n]
        say(f"ops/manifests: {current}, {sum('.prev' in n for n in names)} .prev copies, others "
            f"{[n for n in names if n not in current and '.prev' not in n]}")
        for n in current:
            try:
                m = load_json(man / n)
                say(f"  {n}: dir {m.get('dir')} taken_at {m.get('taken_at')} files {m.get('files')} "
                    f"note {snip(m.get('note'), 90, end=False)!r}")
                if n == "data__panel_xs.json":
                    entries = m.get("entries") or {}
            except (OSError, ValueError) as exc:
                say(f"  {n}: unreadable ({type(exc).__name__})")
    else:
        say("ops/manifests: missing")
    xs = ROOT / "data" / "panel_xs"
    cake = xs / CAKE
    say(f"manifest entry {CAKE}: {compact(entries.get(CAKE))}")
    if cake.exists():
        st = cake.stat()
        say(f"now {CAKE}: bytes {st.st_size} mtime {int(st.st_mtime)} ({iso(st.st_mtime)}) sha256 {sha256(cake)}")
        fact(say, f"now {CAKE}", lambda: say(f"now {CAKE}: {csv_facts(cake)}"))
    else:
        say(f"now {CAKE}: missing")
    if entries and xs.is_dir():
        now = listing(xs)
        removed = sorted(set(entries) - set(now))
        added = sorted(set(now) - set(entries))
        shrunk = sorted(n for n in set(now) & set(entries) if now[n][0] < entries[n].get("bytes", 0))
        touched = sorted(n for n in set(now) & set(entries)
                         if now[n][0] <= entries[n].get("bytes", 0) and now[n][1] != entries[n].get("mtime"))
        say(f"data/panel_xs vs its manifest (size and mtime only): removed {len(removed)} {removed[:3]} added "
            f"{len(added)} shrunk {len(shrunk)} {shrunk[:3]} not grown but mtime changed {len(touched)} {touched[:3]}")
    universe = ROOT / "data" / "universe.csv"

    def universe_rows():
        with open(universe, newline="", encoding="utf-8", errors="replace") as fh:
            hits = [r for r in csv.DictReader(fh) if any("CAKEUSDT" in str(v) for v in r.values())]
        say(f"data/universe.csv CAKEUSDT rows {len(hits)}: {snip(compact(hits[:2]), 220, end=False)}")
    if universe.exists():
        fact(say, "data/universe.csv", universe_rows)
    else:
        say("data/universe.csv: missing")
    for name in ("high_low_progress.json", "high_low_deferred.json"):
        p = ROOT / "ops" / name
        try:
            d = load_json(p)
            say(f"ops/{name}: {CAKE} {'listed' if CAKE in d else 'not listed'} ({len(d)} entries)")
        except (OSError, ValueError, TypeError) as exc:
            say(f"ops/{name}: {'missing' if not p.exists() else type(exc).__name__}")
    prevs = sorted(glob.glob(str(ROOT / "data" / "panel_xs.prev-*" / CAKE)))
    say(f"data/panel_xs.prev-*/{CAKE}: {len(prevs)} "
        + str([f"{rel(Path(p).parent)} {os.path.getsize(p)}B" for p in prevs[-3:]]))
    changes = man / "changes.jsonl"
    if changes.exists():
        for line in tail_lines(changes, 10):
            say(f"changes.jsonl: {line}")
    for log in ("high_low", "listed_pull", "panel_append"):
        p = ROOT / "ops" / "logs" / f"{log}.log"
        if not p.exists():
            say(f"ops/logs/{log}.log: missing")
            continue
        n, last = grep_tail(p, r"CAKEUSDT", 2)
        say(f"ops/logs/{log}.log CAKEUSDT lines {n}" + "".join(f" | {ln}" for ln in last))
        if log != "high_low":
            n, last = grep_tail(p, r"not a file under data/panel_xs|TypeError|Traceback", 2)
            say(f"ops/logs/{log}.log 'not a file under'/TypeError/Traceback lines {n}" + "".join(f" | {ln}" for ln in last))


# ---------------------------------------------------------------- health posts and the audit lines (macro_health 3-5)
def sec_health(say):
    last = ROOT / "ops" / "health_last.json"
    if last.exists():
        try:
            d = load_json(last)
            keys = len(d["keys"]) if isinstance(d.get("keys"), list) else "-"
            say(f"ops/health_last.json: ts {iso(d.get('ts'))} keys {keys} text {snip(d.get('text'), 180, end=False)!r}")
        except (OSError, ValueError, AttributeError) as exc:
            say(f"ops/health_last.json: unreadable ({type(exc).__name__})")
    else:
        say("ops/health_last.json: missing")
    log = ROOT / "ops" / "logs" / "scheduler.log"
    if log.exists():
        n, tail = grep_tail(log, r"cycle error", 3)
        say(f"scheduler.log 'cycle error' lines: {n}")
        for line in tail:
            say(f"  {line}")
    files = sorted((ROOT / "results").glob("*T*_health.json"))[-10:]
    runs = []
    for p in files:
        try:
            res = load_json(p).get("result") or {}
        except (OSError, ValueError, AttributeError):
            runs.append((p.name, None, [], False))
            continue
        post = res.get("post")
        if isinstance(post, dict):  # posted, and what it was (new/cleared/daily), or why not, or how it failed
            why = [snip(post[k], 100, end=False) for k in ("kind", "reason", "error") if post.get(k)]
            flag = f"{post.get('posted')}" + (f" ({'; '.join(why)})" if why else "")
        else:
            flag = "no post (no problems)" if post is None else str(post)
        runs.append((p.name, flag, [str(x) for x in res.get("problems") or []], "stall_error" in res))
    if runs:
        say(f"newest {runs[-1][0]} problems ({len(runs[-1][2])}):")
        for x in runs[-1][2][:10]:
            say(f"  {snip(x, 220, end=False)}")
    say(f"last {len(runs)} hourly health records, newest first; +/- = problem lines that differ from the hour before:")
    for i in range(len(runs) - 1, -1, -1):
        name, flag, probs, stall = runs[i]
        say(f"{name[:13]} posted {flag} problems {len(probs)}{' stall_error' if stall else ''}")
        if i > 0:
            before = runs[i - 1][2]
            for x in [x for x in probs if x not in before][:2]:
                say(f"  + {snip(x, 160, end=False)}")
            for x in [x for x in before if x not in probs][:2]:
                say(f"  - {snip(x, 160, end=False)}")


def sec_audit(say):
    ops = ROOT / "ops"
    dc = ops / "done_checks"
    say(f"ops/done_checks: {sorted(os.listdir(dc)) if dc.is_dir() else 'missing'}")
    dis = ops / "disabled"
    flags = sorted(os.listdir(dis)) if dis.is_dir() else []
    say(f"ops/disabled: {flags or 'none'}")
    for name in flags[:5]:
        try:
            f = load_json(dis / name)
            say(f"  {name}: at {f.get('at')} reason {snip(f.get('reason'), 140, end=False)!r}")
        except (OSError, ValueError, AttributeError):
            say(f"  {name}: unreadable flag")
    dlog = ops / "daemons.log"
    if dlog.exists():
        n, last = grep_tail(dlog, r"\b(DISABLE|ENABLE)\b", 5)
        say(f"ops/daemons.log DISABLE/ENABLE lines: {n}")
        for line in last:
            say(f"  {line}")
    try:
        claims = load_from_root("scripts/claim.py", "claim").status(claims_dir=str(ops / "claims"))
        say(f"claims: {len(claims)}")
        for c in claims[:5]:
            say(f"  claim {c.get('item')} by {c.get('owner')} age {c.get('age_hours')}h expired {c.get('expired')}")
    except Exception as exc:  # noqa: BLE001 - a broken claim module is a fact to report, not a reason to stop
        say(f"claims: unavailable ({type(exc).__name__}: {snip(exc, 120)})")
    try:
        found = load_from_root("scripts/done_check.py", "done_check").audit()
        say(f"done_check audit: {len(found)} violations")
        for line in found[:12]:
            say(f"  {line}")
    except Exception as exc:  # noqa: BLE001
        say(f"done_check audit: unavailable ({type(exc).__name__}: {snip(exc, 120)})")


# ---------------------------------------------------------------- daemons, without procmgr (its status writes)
def sec_daemons(say):
    ops = ROOT / "ops"
    reg = None
    try:
        reg = load_json(ops / "daemons.json")
    except (OSError, ValueError):
        pass
    if not isinstance(reg, dict) or not reg:
        # procmgr reads the default copy then (the 2026-11-29 full disk left daemons.json empty), so list that one
        try:
            default = load_json(ops / "daemons.default.json")
        except (OSError, ValueError):
            default = None
        say(f"ops/daemons.json: {'empty' if reg == {} else 'unreadable or missing'}; procmgr falls back to "
            f"ops/daemons.default.json ({describe(ops / 'daemons.default.json')}), listed below")
        reg = default if isinstance(default, dict) else {}
    try:
        head = git(ROOT, "rev-parse", "--short", "HEAD").strip()
    except (RuntimeError, OSError, subprocess.SubprocessError):
        head = "?"
    disabled = set(os.listdir(ops / "disabled")) if (ops / "disabled").is_dir() else set()
    say(f"registry {len(reg)} daemons; HEAD {head}; disabled {sorted(disabled) or 'none'}")
    now, holders = time.time(), lock_holders()
    for name in sorted(reg):
        try:
            pid = int(first_line(ops / "pids" / f"{name}.pid"))
        except ValueError:
            pid = None
        up = alive(pid)
        try:  # procmgr counts a daemon as running when its pid is alive or its lock is held (run_loop takes it)
            locker = holders.get((ops / "locks" / f"{name}.lock").stat().st_ino)
        except OSError:
            locker = None
        note = ""
        if not up and locker:
            note = f" (pidfile says {pid}, not alive; pid {locker} holds ops/locks/{name}.lock)"
            pid, up = locker, alive(locker)
        try:
            hb = load_json(ops / f"{name}_heartbeat")
            hb_age = int(now - hb.get("ts_epoch", 0))
        except (OSError, ValueError, AttributeError):
            hb, hb_age = {}, None
        ver = first_line(ops / "pids" / f"{name}.version") or "?"
        # STALE: code changed between the two, procmgr status's stale_code; the box's commits of results do not count
        stale = up and head != "?" and beside("code_since").stale(ROOT, ver, head)
        _, start = proc_start(pid) if up else (None, None)
        # a pending list can hold hundreds of names: its length, so the line keeps its last fields
        extra = {k: len(hb[k]) if isinstance(hb[k], (list, dict)) else hb[k]
                 for k in ("remaining", "pending", "todo") if k in hb}
        say(f"{name}: pid {pid} {'alive' if up else 'dead'}{note} up {int(now - start) if start else '?'}s "
            f"hb {f'{hb_age}s' if hb_age is not None else 'none'} "
            f"{hb.get('phase')} cycles {hb.get('cycles')} version {ver}{' STALE' if stale else ''}"
            f"{' DISABLED' if name in disabled else ''} exe {proc_exe(pid) if up else '-'}"
            f"{' ' + compact(extra) if extra else ''} err {snip(hb.get('last_error') or '-', 70, end=False)}")
        if up and name in ("scheduler", "supervisor", "panel_append"):
            env = proc_env(pid, PATH_VARS)
            say(f"  {name} env: " + " ".join(f"{k}={env.get(k, 'unset')}" for k in PATH_VARS))
    for lock in sorted((ops / "locks").glob("*.lock")) if (ops / "locks").is_dir() else []:
        if lock.stem in reg:
            continue
        try:
            holder = holders.get(lock.stat().st_ino)
        except OSError:
            holder = None
        written = first_line(lock)
        if holder:
            state = f"held by pid {holder} {snip(proc_cmd(holder), 100, end=False)}"
        elif (PROC / "locks").exists():
            state = "free"
        else:  # no /proc/locks: the pid a holder wrote into the file, if any
            state = f"pid in file {written or '-'} {'alive' if written.isdigit() and alive(int(written)) else 'not alive'}"
        say(f"ops/locks/{lock.name}: {state}")
    slog = ops / "logs" / "supervisor.log"
    if slog.exists():
        n, last = grep_tail(slog, r'"started": \[[^\]]*panel_append', 1)
        say(f"supervisor.log cycles that started panel_append: {n}" + (f"; last {last[0]}" if last else ""))
    plog = ops / "logs" / "panel_append.log"
    if plog.exists():
        for line in tail_lines(plog, 10):
            say(f"panel_append.log: {line}")
    else:
        say("ops/logs/panel_append.log: missing")


# ---------------------------------------------------------------- the box itself: did it restart, and why might it have
# procmgr's lines in ops/daemons.log since 2026-12-17, and daemon_base's SIGNAL
LIFECYCLE = r"^\S+ (START|STOP|DEAD|BOOT|SUPERVISE|PIDFILE|MEM|SIGNAL) "
IMAGE_PROVENANCE = Path(os.environ.get("HERMES_IMAGE_PROVENANCE") or "/etc/hermes/image-provenance.json")
HERMES_TAILS = ("default-plugins.log", "container-boot.log")  # their last 5 lines
HERMES_STAMPED = ("agent.log", "errors.log")  # their lines from the 10 minutes before this boot came up
STAMP = re.compile(r"^\[?(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")
BEFORE_UP = 600


def boxfacts():
    """procmgr's reader too, so the report and ops/boot.json read the platform and the image the same way."""
    return beside("boxfacts")


def hermes_logs() -> Path:
    """Hermes's own logs folder: $HERMES_HOME/logs, HERMES_HOME being /opt/data on the box (the image's stage2 hook
    defaults it there), the folder this report knows as DATA_ROOT. HERMES_LOGS_DIR overrides it."""
    return Path(os.environ.get("HERMES_LOGS_DIR") or DATA_ROOT / "logs")


def stamp_epoch(line: str):
    """Epoch seconds of a line that starts with an ISO-like date and time ('2026-12-17 08:26:20,123 ...' or
    '[2026-12-17T08:26:20Z] ...'), read as UTC; None for any other line. Hermes's log format is not documented here."""
    m = STAMP.match(line)
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def stamped_between(path: Path, t0: float, t1: float, cap: int, window: int = 1 << 18) -> tuple:
    """(count, the last cap lines, skipped) of a log's lines stamped from t0 to t1, with the unstamped lines that follow
    one of them (a traceback). Logs are appended in time order, so both ends of the window are found by bisecting byte
    offsets, and it is read back from its end: the lines just before t1 are the ones that say what happened, so a busy
    log must not push them out. At most window bytes are read (and up to 16 KB past t1, to find the line that ends it).
    skipped is 0 when the whole window was read, else about how many bytes of its start were not, and count covers only
    the part read. A log of any size costs a few small reads."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)

        def first_stamp(off):
            fh.seek(off)
            if off:
                fh.readline()  # a partial line
            for _ in range(200):
                line = fh.readline()
                if not line:
                    return None
                t = stamp_epoch(line.decode("utf-8", errors="replace"))
                if t is not None:
                    return t
            return None

        def bisect(past, lo):
            """(lo, hi), at most 4 KB apart, with the first line stamped past the bound after lo and by the line that
            holds hi."""
            hi = size
            while hi - lo > 4096:
                mid = (lo + hi) // 2
                t = first_stamp(mid)
                if t is None or past(t):
                    hi = mid
                else:
                    lo = mid
            return lo, hi
        start, _ = bisect(lambda t: t >= t0, 0)
        _, end = bisect(lambda t: t > t1, start)
        begin = max(start, end - window)
        fh.seek(begin)
        if begin:
            fh.readline()
        read_from = fh.tell()
        chunk = fh.read(max(0, min(size, end + (1 << 14)) - read_from)).decode("utf-8", errors="replace")
        skipped = 0
        if begin > start:  # start is up to 4 KB before the window's first line: find that line, to say what was missed
            fh.seek(start)
            if start:
                fh.readline()
            for _ in range(200):
                off, line = fh.tell(), fh.readline()
                t = stamp_epoch(line.decode("utf-8", errors="replace")) if line else None
                if not line or (t is not None and t >= t0):
                    skipped = max(0, read_from - off) if line and t <= t1 else 0
                    break
    count, keep, inside = 0, deque(maxlen=cap), False
    for line in chunk.splitlines():
        t = stamp_epoch(line)
        if t is not None:
            if t > t1:
                break
            inside = t >= t0
        if inside and line.strip():
            count += 1
            keep.append(line)
    return count, list(keep), skipped


def wrap(line: str, width: int = 280) -> list:
    """A line too long for one report line, in pieces cut at a space where there is one, the later ones indented: a
    BOOT line runs to about 600 characters."""
    out = []
    while len(line) > width:
        cut = line.rfind(" ", width // 2, width)
        cut = cut if cut > 0 else width
        out.append(line[:cut])
        line = "    " + line[cut:].lstrip()
    return out + [line]


def cgroup_bytes(name: str) -> str:
    value = first_line(CGROUP / name)
    if not value:
        return f"{name} unavailable"
    return f"{name} {mb(int(value)) if value.isdigit() else value}"


def sec_box(say):
    """The daemons die together when the whole box restarts (2026-12-16 19:40: all 13, fresh low pids). This is what
    the box says about that: uptime and boot, PID 1, the platform (Fly's variables, by name only, and net6pn, a hash of
    the private address) and the image, memory and the OOM counters (the VM's /proc/vmstat as well as the cgroup's,
    which a VM's root cgroup may lack), ops/boot.json with the cause of the last restart and the last pass's memory
    snapshot, the lifecycle lines, Hermes's own logs around this boot's start, and the largest processes. Each source
    that cannot be read says 'unavailable'."""
    try:
        up = float(read_text(PROC / "uptime", 4096).split()[0])
        uptime = f"{int(up)}s ({timedelta(seconds=int(up))})"
    except (OSError, ValueError, IndexError):
        uptime = "unavailable"
    btime = boot_time()
    boot_id = first_line(PROC / "sys" / "kernel" / "random" / "boot_id") or "unavailable"
    say(f"uptime {uptime}; btime {iso(btime) if btime is not None else 'unavailable'}; boot_id {boot_id}")
    cmd, (_, start) = proc_cmd(1), proc_start(1)
    say(f"pid 1: started {iso(start) if start else 'unavailable'}; cmdline "
        f"{snip(cmd, 200, end=False) if cmd else 'unavailable'}")
    try:
        boot = load_json(ROOT / "ops" / "boot.json")
        boot = boot if isinstance(boot, dict) else {}
    except (OSError, ValueError):
        boot = None
    try:
        facts = boxfacts()
    except Exception as exc:  # noqa: BLE001
        facts = None
        say(f"platform and image: unavailable (scripts/boxfacts.py: {type(exc).__name__})")
    snap = {}
    if facts:
        plat, net, source = facts.platform(str(PROC))
        if not plat and boot and isinstance(boot.get("platform"), dict):  # what a supervise pass read, e.g. from the gateway
            plat, net, source = boot["platform"], boot.get("net6pn"), "ops/boot.json"
        names = " ".join(f"{k}={plat[k]}" for k in facts.PLATFORM_VARS if k in plat)
        say(f"platform ({source or 'unavailable'}): {names or 'no Fly variable set'}; net6pn {net or 'unavailable'}")
        img, keys = facts.image(str(IMAGE_PROVENANCE))
        fields = " ".join(f"{k}={v}" for k, v in img.items())
        say(f"image {IMAGE_PROVENANCE}: " + (fields or ("unavailable" if keys is None else "no known field")))
        other = [k for k in keys or [] if k not in img]
        if other:  # names only: the owner adds one to boxfacts.IMAGE_KEYS if it names the image
            say(f"image keys not kept (not in boxfacts.IMAGE_KEYS, or not a short value): {' '.join(other)}")
        snap = facts.memory(str(PROC))
    mem = {}
    try:
        for line in read_text(PROC / "meminfo", 1 << 16).splitlines():
            key, _, value = line.partition(":")
            if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                mem[key] = value.strip()
    except OSError:
        pass
    extra = "; ".join(f"{label} {snap[k]}" for label, k in (("psi memory full avg60", "psi_full_avg60"),
                                                            ("loadavg", "loadavg"), ("processes", "procs"))
                      if snap.get(k) is not None)
    say("meminfo: " + (" ".join(f"{k} {v}" for k, v in mem.items()) if mem else "unavailable")
        + (f"; {extra}" if extra else ""))
    try:
        events = " ".join(read_text(CGROUP / "memory.events", 4096).split()) or "empty"
    except OSError:
        events = "unavailable"
    oom = snap.get("oom_kill")
    say(f"cgroup {cgroup_bytes('memory.max')}, {cgroup_bytes('memory.peak')}, {cgroup_bytes('memory.current')}; "
        f"memory.events {events}; /proc/vmstat oom_kill {oom if oom is not None else 'unavailable'} (since boot)")
    p = ROOT / "ops" / "boot.json"
    if boot is None:
        say(f"ops/boot.json: unavailable ({'missing' if not p.exists() else 'unreadable'})")
    else:
        base = {k: v for k, v in boot.items() if k not in ("platform", "image", "last", "restart")}
        say(f"ops/boot.json: {compact(base)}")
        for key in ("restart", "last"):
            if isinstance(boot.get(key), dict):
                say(f"ops/boot.json {key}: {compact(boot[key])}")
    try:
        d = load_json(ROOT / "ops" / "supervise_last.json")
        say(f"ops/supervise_last.json: {d.get('ts')} by {d.get('by')}: {d.get('line')}")
    except (OSError, ValueError, AttributeError) as exc:
        say(f"ops/supervise_last.json: unavailable "
            f"({'missing' if not (ROOT / 'ops' / 'supervise_last.json').exists() else type(exc).__name__})")
    dlog = ROOT / "ops" / "daemons.log"
    if dlog.exists():
        n, last = grep_tail(dlog, LIFECYCLE, 10)
        say(f"ops/daemons.log lifecycle lines (START STOP DEAD BOOT SUPERVISE PIDFILE MEM SIGNAL): {n}"
            + (f", last {len(last)}:" if last else ""))
        for line in last:
            for part in wrap(f"  {line}"):
                say(part)
    else:
        say("ops/daemons.log: unavailable (missing)")
    sec_hermes_logs(say, boot)
    page, rss = os.sysconf("SC_PAGE_SIZE"), []
    for pid in pids():
        try:
            rss.append((int(read_text(PROC / str(pid) / "statm", 4096).split()[1]) * page, pid))
        except (OSError, ValueError, IndexError):
            continue
    if not rss:
        say("processes by RSS: unavailable")
        return
    rss.sort(reverse=True)
    say(f"top {min(8, len(rss))} of {len(rss)} processes by RSS:")
    for size, pid in rss[:8]:
        ppid, start = proc_start(pid)
        say(f"  pid {pid} ppid {ppid} rss {mb(size)} started {iso(start) if start else '?'} "
            f"{snip(proc_cmd(pid) or '?', 160, end=False)}")


def sec_hermes_logs(say, boot) -> None:
    """Hermes's logs (the gateway, its plugins and the container's boot), bounded: the folder's .log files (8 newest),
    the last 5 lines of default-plugins.log and container-boot.log, and the lines of agent.log and errors.log stamped
    in the 10 minutes before this boot came up, 6 each. Every line goes through the report's redaction."""
    logs = hermes_logs()
    try:
        files = sorted(((f.stat().st_mtime, f) for f in logs.glob("*.log") if f.is_file()), reverse=True)
    except OSError:
        files = []
    if not logs.is_dir():
        say(f"Hermes logs {logs}: unavailable (missing)")
        return
    say(f"Hermes logs {logs}: {len(files)} .log files" + (", newest first:" if files else ""))
    for _, f in files[:8]:
        say(f"  {f.name} {describe(f)}")
    for name in HERMES_TAILS:
        f = logs / name
        try:
            last = tail_lines(f, 5)
        except OSError:
            say(f"{name}: unavailable ({'missing' if not f.exists() else 'unreadable'})")
            continue
        say(f"{name} last {len(last)}:")
        for line in last:
            say(f"  {snip(line, 240, end=False)}")
    _, start = proc_start(1)
    up = start or boot_time()
    if up is None and boot and boot.get("up_since"):
        try:
            up = datetime.strptime(boot["up_since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except (TypeError, ValueError):
            up = None
    for name in HERMES_STAMPED:
        f = logs / name
        if up is None:
            say(f"{name}: lines before up_since unavailable (up_since unknown)")
            continue
        try:
            n, last, skipped = stamped_between(f, up - BEFORE_UP, up, 6)
        except OSError:
            say(f"{name}: unavailable ({'missing' if not f.exists() else 'unreadable'})")
            continue
        # a busy log is read back from up_since, 256 KB at most: the count then covers that part, and the line says so
        part = f" in the last 256 KB of them (the {-(-skipped // 1024)} KB before not read)" if skipped else ""
        say(f"{name} lines stamped {iso(up - BEFORE_UP)} to {iso(up)} (the 10 minutes before up_since, read as UTC): "
            f"{n}{part}" + (f", last {len(last)}:" if last else ""))
        for line in last:
            say(f"  {snip(line, 240, end=False)}")


# ---------------------------------------------------------------- installed Hermes jobs (N0 step 2 and the old prompts)
def jobs_in(text: str) -> list:
    try:
        d = json.loads(text)
    except ValueError:
        return []
    if isinstance(d, dict) and "jobs" in d:
        d = d["jobs"]
    if isinstance(d, dict):
        d = list(d.values())
    return [j for j in d if isinstance(j, dict)] if isinstance(d, list) else []


def mentions(text: str) -> list:
    low = text.lower()
    return [w for w in CRON_WORDS if w.lower() in low]


def norm(text: str) -> str:
    return " ".join(text.split())


def repo_prompt(text: str, prompts: dict) -> str:
    """Which committed ops/cron prompt the installed text starts like (the first 300 characters, whitespace folded)."""
    body = norm(text)
    return next((name for name, p in prompts.items() if p and p[:300] in body), "none")


def sec_cron(say):
    prompts = {}
    for p in sorted((ROOT / "ops" / "cron").glob("*.md")):
        try:
            prompts[p.name] = norm(read_text(p))
        except OSError:
            continue
    places = []
    for d in (DATA_ROOT / "cron", DATA_ROOT / ".hermes" / "cron", Path.home() / ".hermes" / "cron"):
        if d not in places:
            places.append(d)
    for d in places:
        if not d.is_dir():
            say(f"{d}: missing")
            continue
        files = []
        for dirpath, dirnames, filenames in os.walk(d):
            depth = len(Path(dirpath).relative_to(d).parts)
            dirnames[:] = [] if depth >= 3 else sorted(x for x in dirnames if not x.startswith("."))
            files += [Path(dirpath) / f for f in sorted(filenames)]
        # job definitions (json/yaml, near the top) before run outputs
        files.sort(key=lambda f: (f.suffix not in (".json", ".yaml", ".yml"), len(f.relative_to(d).parts), str(f)))
        say(f"{d}: {len(files)} files, {sum(len(f.relative_to(d).parts) > 1 for f in files)} of them in subdirectories")
        for f in files[:8]:
            try:
                st = f.lstat()
                text = read_text(f, 2 * 1024 * 1024) if stat.S_ISREG(st.st_mode) else ""
            except OSError:
                say(f"  {f.name}: unreadable")
                continue
            jobs = jobs_in(text)
            if not jobs:
                say(f"  {f.relative_to(d)} {st.st_size}B mtime {iso(st.st_mtime)}: starts like "
                    f"{repo_prompt(text, prompts)}; mentions {mentions(text) or 'none'}")
                continue
            say(f"  {f.relative_to(d)} {st.st_size}B mtime {iso(st.st_mtime)}: {len(jobs)} jobs")
            for j in jobs[:6]:
                name = j.get("name") or j.get("id") or j.get("title")
                when = j.get("schedule") or j.get("cron") or j.get("every") or j.get("interval")
                on = next((f"{k} {j[k]}" for k in ("enabled", "paused", "state", "status") if k in j), "")
                # whether the installed (perhaps old) prompt still fires, not only that it is installed
                on += "".join(f" {k} {snip(j[k], 25, end=False)}" for k in ("last_run_at", "last_status") if j.get(k))
                prompt = max((v for v in j.values() if isinstance(v, str)), key=len, default="")
                # 'starts like' first: a long mentions list must not push it past the 300-character cut
                say(f"    job {snip(name, 40, end=False)} schedule {snip(compact(when), 40, end=False)} {on}: starts "
                    f"like {repo_prompt(prompt, prompts)}; mentions {mentions(compact(j)) or 'none'}")
    try:
        p = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        lines = [ln for ln in p.stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
        scripts = sorted({w for ln in lines for w in re.findall(r"[\w./-]+\.(?:py|sh)", ln)})
        say(f"crontab -l: exit {p.returncode}, {len(lines)} entries, mentions {mentions(p.stdout) or 'none'}, "
            f"scripts {scripts[:8]}")
    except (OSError, subprocess.SubprocessError) as exc:
        say(f"crontab -l: unavailable ({type(exc).__name__})")


# ---------------------------------------------------------------- git (interpreter 1c/1d, macro_health 4)
def sec_git(say):
    if not (ROOT / ".git").exists():
        say(f"{ROOT} is not a git checkout")
        return
    branch = git(ROOT, "rev-parse", "--abbrev-ref", "HEAD").strip()
    say(f"branch {branch} HEAD {git(ROOT, 'log', '-1', '--format=%h %ci %s').strip()}")
    try:
        ahead = git(ROOT, "log", "--oneline", "origin/main..HEAD").splitlines()
        behind = git(ROOT, "rev-list", "--count", "HEAD..origin/main").strip()
        say(f"vs origin/main as of the last fetch (no fetch here): {len(ahead)} ahead, {behind} behind")
        for line in ahead[:6]:
            say(f"  ahead {line}")
    except RuntimeError as exc:
        say(f"origin/main: unavailable ({snip(exc, 120)})")
    status = git(ROOT, "status", "--porcelain").splitlines()
    untracked = sum(s.startswith("??") for s in status)
    say(f"status: {len(status) - untracked} tracked files changed, {untracked} untracked")
    for path in ("ops/python_path", "data/macro", "results/sweeps", "results/2026-11-17_l2_closed_family.json",
                 "ops/daemons.default.json", ".gitignore"):
        st = git(ROOT, "status", "--porcelain", "--", path).splitlines()
        say(f"status {path}: {' | '.join(st[:4]) or 'clean'}{f' (+{len(st) - 4})' if len(st) > 4 else ''}")
    tracked = git(ROOT, "ls-files", "--", "ops/python_path").strip()
    try:  # box commits of the file not yet on GitHub decide whether a merge that untracks it conflicts (1c/1d)
        unpushed = len(git(ROOT, "log", "--oneline", "origin/main..HEAD", "--", "ops/python_path").splitlines())
    except RuntimeError:
        unpushed = "?"
    say(f"ops/python_path tracked {'yes' if tracked else 'no'}, unpushed commits touching it {unpushed}; last commits: "
        + " | ".join(git(ROOT, "log", "--oneline", "-3", "--", "ops/python_path").splitlines()))
    stat_line = (git(ROOT, "diff", "--stat", "--", "results/sweeps/").strip().splitlines() or ["no diff"])[-1]
    say(f"git diff --stat results/sweeps/: {stat_line.strip()}")
    try:
        verify = load_from_root("regime_tester/results_io.py", "results_io").verify_result
    except Exception as exc:  # noqa: BLE001
        say(f"provenance: regime_tester.results_io not importable ({type(exc).__name__}: {snip(exc, 100)})")
        return
    def verdict(f):
        full = ROOT / f
        bad = verify(str(full), str(ROOT)) if full.exists() else ["does not exist"]
        say(f"verify {f}: {'OK' if not bad else 'FAIL ' + '; '.join(bad)}")
    for f in ("results/sweeps/counter.json", "results/sweeps/cross_section_cells.json",
              "results/2026-11-17_l2_closed_family.json"):
        # verify_result raises on a payload holding NaN (it hashes with allow_nan=False): one file, one line
        fact(say, f"verify {f}", lambda f=f: verdict(f))


# ---------------------------------------------------------------- disk
def dir_size(path: Path) -> int:
    total = 0
    for dirpath, _, files in os.walk(path, onerror=lambda e: None):
        for fn in files:
            try:
                total += os.lstat(os.path.join(dirpath, fn)).st_size
            except OSError:
                pass
    return total


def sec_disk(say):
    seen = set()
    for target in (DATA_ROOT, ROOT, SCAN_TMP):
        try:
            dev = os.stat(target).st_dev
        except OSError:
            say(f"{target}: missing")
            continue
        if dev in seen:
            continue
        seen.add(dev)
        du, vfs = shutil.disk_usage(target), os.statvfs(target)
        inodes = f"{100 * (vfs.f_files - vfs.f_ffree) / vfs.f_files:.0f}%" if vfs.f_files else "n/a"
        say(f"{target}: {100 * du.used / du.total:.0f}% used, {du.free / 1e9:.1f}G free of {du.total / 1e9:.1f}G; "
            f"inodes {inodes} used")
    data = ROOT / "data"
    if data.is_dir():
        sizes = sorted(((dir_size(c), c.name) for c in data.iterdir() if c.is_dir() and not c.is_symlink()), reverse=True)
        # every rate_budget call renames data/rate_bucket.json.tmp over the state file: a vanished name is not data
        loose = sum(size for size, _ in listing(data).values())
        say(f"data/: {len(sizes)} directories, {loose / 1e6:.0f}MB in loose files")
        for size, name in sizes[:10]:
            say(f"  data/{name} {size / 1e9:.2f}G")


# ---------------------------------------------------------------- runner
class SectionTimeout(BaseException):
    """A BaseException, so a section's own broad 'except Exception' cannot swallow its time limit."""


@contextmanager
def time_limit(seconds: int):
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def fire(signum, frame):
        raise SectionTimeout(f"timed out after {seconds}s")
    old = signal.signal(signal.SIGALRM, fire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


# name, function, line budget, seconds. The budgets plus one header each and the title line stay within MAX_LINES.
SECTIONS = [
    ("interpreters", sec_interpreters, 28, 240),
    ("keys", sec_keys, 8, 30),
    ("coinalyze", sec_coinalyze, 28, 120),
    ("consumers", sec_consumers, 24, 120),
    ("panel", sec_panel, 16, 60),
    ("laevitas", sec_laevitas, 29, 120),
    ("heat", sec_heat, 7, 60),
    ("dashboard", sec_dashboard, 20, 60),
    ("recover", sec_recover, 33, 60),
    ("jobs", sec_jobs, 17, 60),
    ("ls_board", sec_ls_board, 9, 60),
    ("data_guard", sec_data_guard, 28, 90),
    ("health", sec_health, 28, 60),
    ("audit", sec_audit, 22, 150),
    ("box", sec_box, 70, 60),
    ("daemons", sec_daemons, 35, 60),
    ("cron", sec_cron, 16, 60),
    ("git", sec_git, 18, 90),
    ("disk", sec_disk, 14, 180),
]


def run_section(name: str, fn, budget: int, seconds: float) -> list:
    """One section's lines within its line budget; a failure, a timeout or a spent report budget is its last line."""
    got, failed = [], None
    if seconds < 1:
        failed = f"section {name} failed: not run, the report's time budget is spent"
    else:
        try:
            with time_limit(int(seconds)):
                fn(got.append)
        except SectionTimeout as exc:
            failed = f"section {name} failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - one section's failure is reported and the next one runs
            failed = f"section {name} failed: {type(exc).__name__}: {exc}"
    budget -= 1 if failed else 0
    body = [clean(x) for x in got]
    if len(body) > budget:
        body = body[:max(budget - 1, 0)] + [f"({len(body) - budget + 1} more lines not shown; rerun with --only {name})"]
    if failed:
        body.append(clean(failed))
    return body or ["(nothing to report)"]


def report(names=None, sections=None, max_lines: int = MAX_LINES, budget: float = BUDGET):
    """The report line by line, each section as soon as it ends, so a caller killed part way still has what finished.
    The total stays within max_lines: once a section would cross it, its head is kept and nothing more runs."""
    global _SECRETS
    _SECRETS = load_secrets()
    todo = [s for s in (SECTIONS if sections is None else sections) if not names or s[0] in names]
    widen = 3 if names else 1  # one or two sections asked for by name may use more of the page
    deadline = time.monotonic() + budget
    yield clean(f"box_report {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} root={ROOT} data_root={DATA_ROOT} "
                f"python={sys.executable}")
    sent = 1
    for i, (name, fn, lines, seconds) in enumerate(todo):
        block = [f"== {name}"] + run_section(name, fn, min(lines * widen, max_lines),
                                             min(seconds, deadline - time.monotonic()))
        last = i == len(todo) - 1
        if sent + len(block) <= max_lines - (0 if last else 1):  # one line kept for the cap note, if one comes
            yield from block
            sent += len(block)
            continue
        room = max_lines - 1 - sent
        yield from block[:room]
        rest = [s[0] for s in todo[i + 1:]]
        yield clean(f"(output capped at {max_lines} lines; {len(block) - room} lines of {name} not shown"
                    + (f", sections not run: {' '.join(rest)}" if rest else "") + ")")
        return


def render(names=None, sections=None, max_lines: int = MAX_LINES, budget: float = BUDGET) -> list:
    return list(report(names, sections, max_lines, budget))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only box facts for the owner and Claude; writes nothing.")
    ap.add_argument("--only", default="", help="comma-separated section names (see --list)")
    ap.add_argument("--list", action="store_true", help="print the section names and exit")
    ap.add_argument("--budget", type=float, default=BUDGET, help="seconds for the whole report (default 600)")
    a = ap.parse_args(argv)
    known = [s[0] for s in SECTIONS]
    if a.list:
        print(" ".join(known))
        return 0
    names = [n.strip() for n in a.only.split(",") if n.strip()]
    unknown = [n for n in names if n not in known]
    if unknown:
        print(f"unknown section(s) {unknown}; sections: {' '.join(known)}")
        return 2
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    # inherited by every child: done_check's and results_io's own git calls, and the interpreter probes
    os.environ.update(GIT_OPTIONAL_LOCKS="0", PYTHONDONTWRITEBYTECODE="1")
    for line in report(names, budget=a.budget):
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

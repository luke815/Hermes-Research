"""Which command lines an inbox item may run, and how each one is run. Used by scripts/inbox_run.py only.

An inbox item in mode run (inbox/README.md) is a list of command lines that a script runs with no model in between, so
the list of what may run is short and fixed, and everything not on it is refused with the reason:
  1. sh scripts/py scripts/<name>.py [args]   a committed script: the file (and scripts/py) must be exactly HEAD's copy
  2. git status | log | diff | show           with the options listed below and nothing else
  3. cat, head, tail, grep, wc, ls            on files and folders inside the repository
  4. hermes --version | cron list [--all] | plugins list

No shell is involved: a line is split into words by shlex and the words go to the program as they are. So a pipe, a
redirect, ';', '&&', a substitution, a variable or a file wildcard would not do what it looks like, and the line is
refused instead. A path must stay inside the repository once symlinks are followed, and must not name .git, .env,
another hidden file or folder, or a file that looks like it holds a key.

Git can write files and start other programs through its options and its configuration, so it is not enough to allow
the four subcommands:
  - options before the subcommand (-c, -C, --git-dir, --exec-path, -p) are refused: -c alone can name a program to run;
  - after it only listed options pass, which leaves out --output (writes a file), --ext-diff and --textconv (run a
    program), --no-index (compares files outside the repository; so does naming an absolute path), -O<file>,
    --show-signature and %G in a format (both run gpg), and --submodule;
  - every git call gets --no-pager, --no-optional-locks, --no-ext-diff, --no-textconv and -c settings that switch off
    the pager, fsmonitor, hooks, external diff and gpg, over whatever the box's git configuration says. An alias cannot
    replace a built-in subcommand. A clean filter in the box's own configuration could still run: an inbox item cannot
    set one.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recover  # noqa: E402  its git(); stdlib only at import

SCRIPT_TIMEOUT = 3600  # seconds for one script: recover.py takes about 3 minutes, its pullers' own limits add up to more
READ_TIMEOUT = 120  # seconds for one git, cat, grep, ... or hermes line
RAW_LIMIT = 50 * 1024 * 1024  # bytes a command may print before it is stopped: the disk filled once (2026-11-29)
OPERATORS = "|&;<>()"
SUBSTITUTION = re.compile(r"`|\$[\w({]")
SCRIPT = re.compile(r"scripts/([A-Za-z0-9_]+)\.py")
HERMES = {("--version",), ("cron", "list"), ("cron", "list", "--all"), ("plugins", "list")}
HERMES_DIRS = ("/opt/hermes/.venv/bin", "/usr/local/bin", "/usr/bin")  # when PATH does not have it

# Scripts an item may not run although they are committed. procmgr.py start and register take any command after '--',
# which would be a way round this whole list, so it has its own rule (check_procmgr).
BARRED = {
    "inbox_run": "the inbox does not start itself",
    "inbox_gate": "the inbox does not start itself",
    "outbox_write": "only a mode ask item is answered through it",
    "claim": "it prints a claim's secret; claims belong to the run that takes them",
}
PROCMGR = {"status": (0, 1), "supervise": (0, 0), "start": (1, 1), "restart": (1, 1)}  # words after the subcommand

SECRETISH = re.compile(r"(?i)(?:^|[._-])(?:env|secrets?|credentials?|creds|passwd|passwords?|tokens?|api[_-]?keys?|auth|"
                       r"netrc|pgpass)(?:[._-]|$)|\.(?:pem|key|p12|pfx|jks|keystore|kdbx|gpg|asc|ppk|ovpn)$"
                       r"|^id_(?:rsa|dsa|ecdsa|ed25519)")
CODE_SUFFIXES = (".py", ".sh", ".md")  # scripts/env_token.py holds no token: tracked text, readable on GitHub anyway
VISIBLE = (".gitignore", ".gitattributes")

NUMBER = r"\d{1,6}"
DIFF_OPTIONS = ("--stat", "--numstat", "--shortstat", "--summary", "--name-only", "--name-status", "--no-color", "-p", "-u",
                "--patch", "-s", "--no-patch", "-w", "-b", "--ignore-all-space", "--ignore-space-change", "--minimal",
                "--patience", "--histogram", "--no-renames", "-M", "--raw",
                re.compile(rf"-U{NUMBER}|--unified={NUMBER}|--stat={NUMBER}(,{NUMBER}){{0,2}}|--diff-filter=[A-Za-z]+|"
                           rf"--abbrev={NUMBER}"))
LOG_OPTIONS = ("--oneline", "--graph", "--decorate", "--all", "--first-parent", "--merges", "--no-merges", "--reverse",
               "--follow", "--abbrev-commit", "--full-history", "-m",
               re.compile(rf"-{NUMBER}|-n{NUMBER}|--(max-count|skip)={NUMBER}|--date=[a-z0-9-]+|"
                          r"--(since|until|after|before|author|committer|grep)=.+|--(format|pretty)=.+", re.S))
GIT = {
    "status": ("--short", "-s", "--porcelain", "-b", "--branch", "--ignored", "--no-renames",
               re.compile(r"--porcelain=v[12]|(-u|--untracked-files=)(no|normal|all)")),
    "diff": DIFF_OPTIONS + ("--cached", "--staged"),
    "log": DIFF_OPTIONS + LOG_OPTIONS,
    "show": DIFF_OPTIONS + LOG_OPTIONS,
}
GIT_SETTINGS = ("core.pager=cat", "core.fsmonitor=false", "core.hooksPath=/dev/null", "diff.external=",
                "gpg.program=false", "gpg.ssh.program=false", "gpg.x509.program=false", "log.showSignature=false",
                "diff.submodule=short", "diff.ignoreSubmodules=dirty", "core.quotePath=true")
REVISION = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_./@^~{}+-]*(?::[A-Za-z0-9_./+ -]*)?")

READERS = {
    "cat": ("-n",),
    "head": (re.compile(rf"-{NUMBER}|-n{NUMBER}|--lines={NUMBER}"),),
    "tail": (re.compile(rf"-{NUMBER}|-n{NUMBER}|--lines={NUMBER}"),),
    "wc": (re.compile(r"-[lwc]+"),),
    "ls": (re.compile(r"-[lahtrS1d]+"),),
    "grep": (re.compile(rf"-[nicEFwvlLhHox]+|-[mABC]{NUMBER}"),),
}
TAKES_NUMBER = {"head": ("-n",), "tail": ("-n",), "grep": ("-m", "-A", "-B", "-C"), "log": ("-n",), "show": ("-n",)}


class Refused(ValueError):
    """The line is not run; the message says why."""


# ---------------------------------------------------------------- words
def split(line: str) -> list:
    """The words of a command line, as a shell would split them, refusing whatever only a shell could act on."""
    if not line.isprintable():
        raise Refused("it holds a control or invisible character")
    if SUBSTITUTION.search(line):
        raise Refused("it holds a substitution or a variable, and there is no shell to expand it")
    lexer = shlex.shlex(line, posix=True, punctuation_chars=OPERATORS)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError as exc:
        raise Refused(f"it cannot be split into words ({exc})") from None
    for w in words:
        if w and not w.strip(OPERATORS):
            raise Refused(f"it holds {w!r}: no pipe, redirect, chain or group, one command a line")
    if not words:
        raise Refused("it is empty")
    return words


# ---------------------------------------------------------------- paths
def check_names(parts) -> None:
    for part in parts:
        if part == "..":
            raise Refused("a path with .. leaves the repository or hides where it goes")
        if re.match(r"\.[A-Za-z_]", part) and part not in VISIBLE:
            raise Refused(f"{part} is a hidden file or folder (.git, .env and the like are never read)")
        if SECRETISH.search(part) and not part.endswith(CODE_SUFFIXES):
            raise Refused(f"{part} looks like a file that holds a key")


def safe_path(text: str) -> Path:
    """The path inside the repository, symlinks followed, or Refused."""
    root = recover.ROOT.resolve()
    if not text or text.startswith("~"):
        raise Refused(f"{text!r} is not a path inside the repository")
    given = PurePosixPath(text)
    if not given.is_absolute():
        check_names(given.parts)
    try:
        real = (root / text).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise Refused(f"{text!r} cannot be resolved ({type(exc).__name__})") from None
    if real != root and root not in real.parents:
        raise Refused(f"{text} is outside the repository")
    check_names(real.relative_to(root).parts)
    return real


def check_argument(word: str) -> None:
    """A script's argument: any part of it that could be a path must be a safe one. 'a=b', 'a:b' and 'a,b' are taken
    apart, so --out=/etc/x is seen. A URL is refused: data comes through the committed pullers, never a hand pull."""
    if "://" in word:
        raise Refused("a URL argument: data comes through the committed pullers only")
    for part in {word, *re.split(r"[=:,\s@]+", word)}:
        if not part:
            continue
        if "/" in part or part.startswith("~") or part == "..":
            safe_path(part)
        else:
            check_names([part] if not part.startswith("-") else [])


# ---------------------------------------------------------------- the four kinds
def check_options(name: str, words: list, allowed: tuple) -> list:
    """The words that are not options, each option checked against the list. '--' ends the options."""
    rest, it = [], iter(range(len(words)))
    for i in it:
        w = words[i]
        if w == "--":
            return rest + words[i:]
        if not w.startswith("-") or w == "-":
            rest.append(w)
        elif w in TAKES_NUMBER.get(name, ()):
            if i + 1 >= len(words) or not re.fullmatch(r"\+?" + NUMBER, words[i + 1]):
                raise Refused(f"{w} needs a number")
            next(it)
        elif not any(w == a if isinstance(a, str) else a.fullmatch(w) for a in allowed):
            raise Refused(f"option {w} is not on the list for {name}")
    return rest


def check_git(words: list) -> list:
    if not words or words[0] not in GIT:
        raise Refused(f"git {words[0] if words else ''}: only git status, log, diff and show, with no option before them")
    name, args = words[0], words[1:]
    for w in args:
        if re.match(r"--(format|pretty)=", w) and re.search(r"%[-+ ]?G", w):
            raise Refused("%G in a format runs gpg")
    rest = check_options(name, args, GIT[name])
    cut = rest.index("--") if "--" in rest else len(rest)
    for w in rest[:cut]:  # a revision, rev:path, or a path
        if not REVISION.fullmatch(w):
            raise Refused(f"{w!r} is not a plain revision or a path inside the repository")
        check_names(w.partition(":")[2].split("/") if ":" in w else w.split("/"))
    for w in rest[cut + 1:]:
        if w.startswith(":"):
            raise Refused(f"{w!r}: pathspec magic is not on the list")
        safe_path(w)
    settings = [x for s in GIT_SETTINGS for x in ("-c", s)]
    no_programs = [] if name == "status" else ["--no-ext-diff", "--no-textconv", "--no-color"]
    return ["git", "--no-pager", "--no-optional-locks", *settings, name, *no_programs, *args]


def check_reader(words: list) -> list:
    name, args = words[0], words[1:]
    if name == "grep" and "-e" in args:
        raise Refused("give grep its pattern without -e")
    files = check_options(name, args, READERS[name])
    if "--" in files:
        files.remove("--")  # the first one ends the options; a second one is a word like any other: grep's pattern, a file
    if name == "grep":
        files = files[1:]
    if not files and name != "ls":
        raise Refused(f"{name} needs a file inside the repository")
    for f in files:
        if re.search(r"[*?\[]", f):
            raise Refused(f"{f!r}: a wildcard is not expanded without a shell; name the file")
        if safe_path(f).is_dir() and name != "ls":
            raise Refused(f"{f} is a folder")
    return list(words)


def check_procmgr(args: list) -> None:
    """start and register take any command after '--'; only starting what ops/daemons.json already names is left."""
    op, rest = (args[0] if args else ""), args[1:]
    low, high = PROCMGR.get(op, (1, 0))
    if not low <= len(rest) <= high or any(not re.fullmatch(r"[A-Za-z0-9_]+", w) for w in rest):
        raise Refused("procmgr.py runs here only as status [name], supervise, start <name> or restart <name>")


def tracked_clean(path: str) -> None:
    """The file on disk is HEAD's copy, byte for byte. Compared by object id, not by git status, which an index flag
    (assume-unchanged) can silence."""
    full = recover.ROOT / path
    if full.is_symlink() or not full.is_file():
        raise Refused(f"{path} is not a file in this checkout")
    want = recover.git(recover.ROOT, "rev-parse", "--verify", "-q", f"HEAD:{path}")
    if want.returncode != 0:
        raise Refused(f"{path} is not committed on the box (a merged pull request reaches the box's checkout through "
                      "recover.py: put it on the line before)")
    have = recover.git(recover.ROOT, "hash-object", "--no-filters", "--", path)
    if have.returncode != 0 or have.stdout.strip() != want.stdout.strip():
        raise Refused(f"{path} differs from its committed copy on the box")


def check_script(words: list) -> list:
    if len(words) < 3 or words[1] != "scripts/py" or not SCRIPT.fullmatch(words[2]):
        raise Refused("sh runs only 'sh scripts/py scripts/<name>.py [args]'")
    name, args = SCRIPT.fullmatch(words[2]).group(1), words[3:]
    if name in BARRED:
        raise Refused(f"{words[2]}: {BARRED[name]}")
    if name == "procmgr":
        check_procmgr(args)
    for w in args:
        check_argument(w)
    for path in ("scripts/py", words[2]):
        tracked_clean(path)
    return list(words)


def check(line: str) -> tuple:
    """(kind, argv) of a line that may run, kind 'script' or 'read'; Refused otherwise. Checked right before the line
    runs, not once for the whole list: an earlier recover.py may have brought the script in."""
    words = split(line)
    name = words[0]
    if name == "sh":
        return "script", check_script(words)
    if name == "git":
        return "read", check_git(words[1:])
    if name in READERS:
        return "read", check_reader(words)
    if name == "hermes":
        if tuple(words[1:]) not in HERMES:
            raise Refused("hermes runs here only as --version, cron list [--all] or plugins list")
        found = shutil.which("hermes") or shutil.which("hermes", path=os.pathsep.join(HERMES_DIRS))
        return "hermes", [found or "hermes", *words[1:]]
    hint = " (write it as 'sh scripts/py scripts/<name>.py')" if name.startswith("python") else ""
    raise Refused(f"{name!r} is not on the list{hint}")


# ---------------------------------------------------------------- running
def plain_env() -> dict:
    """For git and the readers: where programs are, the language and nothing else, so no GIT_*, LESSOPEN or GREP_*
    variable of the gateway reaches them."""
    env = {"PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8",
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
    home = os.environ.get("HOME")
    return {**env, "HOME": home} if home else env


def stop_group(p: subprocess.Popen) -> None:
    """End the command and what it started in its own session; a daemon recover.py restarted has its own and lives."""
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            pass
        try:
            p.wait(timeout=wait)
            if sig == signal.SIGKILL:
                return
        except subprocess.TimeoutExpired:
            continue


def run(kind: str, argv: list, out: Path, begun=lambda pid, limit: None) -> dict:
    """Run one checked command, its output (stdout and stderr together) into the file `out`. Into a file, not a pipe:
    a daemon that recover.py starts could keep a pipe open and this would wait for it. Never raises. begun is told the
    command's process id, which is its process group's too, and its time limit; it must not raise."""
    limit, began, why = SCRIPT_TIMEOUT if kind == "script" else READ_TIMEOUT, time.monotonic(), ""
    try:
        with open(out, "wb") as fh:
            p = subprocess.Popen(argv, cwd=str(recover.ROOT), stdin=subprocess.DEVNULL, stdout=fh,
                                 stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
                                 env=plain_env() if kind == "read" else None)  # None: a script gets this run's own
            begun(p.pid, limit)
            while True:
                try:
                    code = p.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() - began > limit:
                        why = f"stopped after {limit} s"
                    elif out.stat().st_size > RAW_LIMIT:
                        why = f"stopped: it printed more than {RAW_LIMIT >> 20} MB"
                    if why:
                        stop_group(p)
                        code = None
                        break
    except OSError as exc:
        code, why = None, f"could not start: {exc.strerror or type(exc).__name__}"
    return {"exit": code, "why": why, "seconds": round(time.monotonic() - began, 1)}

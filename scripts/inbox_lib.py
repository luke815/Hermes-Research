"""The GitHub inbox: what inbox_run.py, inbox_gate.py and outbox_write.py share.

Why (2026-12-17): the owner copied every message between Claude and Hermes by hand. Now Claude opens a pull request
that adds inbox/<id>.md, the owner's merge is the approval, the box does it and puts outbox/<id>.md on main. The file
format is in inbox/README.md, the cron jobs in ops/cron/regime-inbox.md, the operator's view in ops/RUNBOOK.md.

What each part here is for:
- trust (landing): an item counts only as it is on origin/main, only if its file came there once, by a pull request
  merged on GitHub. The box pushes to main itself, so a file on main proves nothing; GitHub's signature on the merge
  commit does (scripts/github_signature.py), and refs/pull/<n>/head, which only GitHub writes, says that the merge
  brought that pull request.
- claims (ops/inbox_state/<id>/, box-local, gitignored): before an item starts, the claim goes to GitHub as outbox/<id>.md
  with 'status: running', then started.json is made in the folder, which succeeds once. So no item is started
  twice, also not by a box that lost its disk. An item whose claim cannot be pushed has not started and waits for the
  next pass. One that started and has no end is reported as interrupted and never run again.
- publishing (publish): the answer is a commit built on origin/main's tip in an index of its own, holding only outbox
  files, and pushed. The checkout's branch, index and files are not used, so a box with commits or edits of its own in
  progress neither blocks an answer nor is carried along with one. A push refused because main moved is built again on
  the new tip. It shares recover.py's lock, for at most NET_TIMEOUT seconds of network at a time.
- masking (mask, leaks): box_report.py's redaction, recover.py's, and a few token shapes more; then the finished text
  is searched for every known key once more, and is withheld if one is left.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_report  # noqa: E402  its redaction; importing it only defines
import github_signature  # noqa: E402
import recover  # noqa: E402  ROOT, git() with the token in the environment, the lock file
import repair_git  # noqa: E402  box_owned(): the files the box may write in this repository

ID = re.compile(r"\d{4}-\d{2}-\d{2}-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_ID = 80
MAX_FILE = 32 * 1024
MAX_COMMANDS = 20
MAX_DAYS = 30  # between created and expires: an old instruction must not wake up after a long outage (2026-12-08)
ASK_LIMIT = 2 * 3600  # seconds an ask may stay unanswered before it is reported as interrupted
PR_SUBJECT = re.compile(r"(?i)merge (?:pull request|pr) #(\d+)\b")
GITHUB = "noreply@github.com"
OUTBOX = "outbox"
# Seconds for one git command that talks to GitHub, and for all those of one hold of recover.lock together: recover.py and
# the scheduler wait 60 seconds for the inbox to let go (recover.INBOX_HOLD), so a GitHub that hangs must not keep the
# lock longer. A fetch too large for this is left to recover.py, which allows 300.
NET_TIMEOUT = 40
LONG_HOLD, PAUSE = 5, 1.5  # seconds: after a hold longer than the first, the lock is left free for the second (whoever
# waits for it looks once a second)


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(t: datetime | None = None) -> str:
    return (t or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def boot_id() -> str:
    """The kernel's id of this boot, '' where there is none (macOS). Every process of another boot is gone."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------- masking
TOKEN_SHAPES = tuple(re.compile(p) for p in (
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", r"\bAIza[A-Za-z0-9_-]{30,}", r"\bxox[a-z]-[A-Za-z0-9-]{10,}",
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*", r"\b(?:glpat-|hf_|npm_|nvapi-|xai-)[A-Za-z0-9_-]{16,}",
    r"\b\d{6,}:[A-Za-z0-9_-]{30,}"))
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.)")


def load_mask() -> str:
    """Read the values to mask. '' when they are known, else why not: then no output is published, since a key could
    not be recognised by its value."""
    box_report._SECRETS = box_report.load_secrets()
    try:
        with open(box_report.env_file(), encoding="utf-8", errors="replace") as fh:
            fh.read(1)
    except OSError as exc:
        return f"the keys file cannot be read ({type(exc).__name__}), so the output cannot be checked for keys"
    return ""


def mask(text: str) -> str:
    """Known key values first, over the whole text; then shapes, line by line, so a pattern cannot run on into the
    next line of a diff."""
    for value in box_report._SECRETS:
        text = text.replace(value, "***")
    text = PRIVATE_KEY.sub("*** private key ***", recover.redact(text))
    out = []
    for ln in text.split("\n"):
        ln = box_report.redact(ln)
        for shape in TOKEN_SHAPES:
            ln = shape.sub("***", ln)
        out.append(ln)
    return "\n".join(out)


def leaks(text: str) -> bool:
    """A known key value is still in the text. Never says which. Not asked of the page's header: its words are the id
    and this code's own, and an .env value that is a plain word ('telegram') would withhold every page."""
    known = [v for v in box_report._SECRETS if len(v) >= 8] + [v for v in recover.env_values().values() if len(v) >= 6]
    return any(v in text for v in known)


def printable(text: str) -> str:
    """Without colour codes and control characters, tabs and newlines kept."""
    text = ESCAPES.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(c if c in "\n\t" or c.isprintable() else "?" for c in text)


def short(text: str, n: int = 200) -> str:
    text = " ".join(mask(printable(str(text))).split())
    return text if len(text) <= n else text[:n - 3] + "..."


# ---------------------------------------------------------------- locks
def lock_path(name: str) -> Path:
    path = recover.ROOT / "ops" / "locks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def try_lock(path: Path):
    """The open, locked file, or None when another open file holds the lock."""
    import fcntl
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def wait_lock(path: Path, wait: float):
    until = time.monotonic() + wait
    while (fh := try_lock(path)) is None and time.monotonic() < until:
        time.sleep(0.5)
    return fh


_hold_ends = 0.0  # when the network time of this process's hold of recover.lock is used up; 0 without one
_rest_until = 0.0


@contextlib.contextmanager
def git_lock(wait: float):
    """recover.lock, so nothing is fetched or pushed here while a recover syncs, builds and pushes. Yields whether it
    was had. inbox_git.lock is taken first and let go last: recover.py and the scheduler read it to tell this hold of
    a few seconds from a recover at work, and wait it out instead of giving up on a daily refresh
    (recover.inbox_holds_lock). They give up after a minute, so one hold spends at most NET_TIMEOUT seconds on the
    network (net), and after a long one this process leaves the lock free for a moment before it takes it again."""
    global _hold_ends, _rest_until
    mark_path, path = lock_path(recover.INBOX_LOCK), lock_path("recover.lock")
    time.sleep(max(0.0, _rest_until - time.monotonic()))
    began = time.monotonic()
    until, mark, held = began + wait, None, None
    try:
        while True:
            mark = try_lock(mark_path)
            held = try_lock(path) if mark else None
            if held or time.monotonic() >= until:
                break
            if mark:
                mark.close()
            time.sleep(0.5)
        if held:
            began = time.monotonic()
            _hold_ends = began + NET_TIMEOUT
        yield held is not None
    finally:
        for fh in (held, mark):
            if fh is not None:
                fh.close()
        if held:
            _hold_ends = 0.0
            if time.monotonic() - began > LONG_HOLD:
                _rest_until = time.monotonic() + PAUSE


# ---------------------------------------------------------------- git
def git(*args: str, timeout: float = 120, extra_env: dict | None = None, **kw) -> subprocess.CompletedProcess:
    """recover.git on the research checkout. Replace refs are not followed (one could show another history), and a
    timeout is a failed command, not an exception."""
    try:
        return recover.git(recover.ROOT, *args, timeout=timeout, **kw,
                           extra_env={"GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0", **(extra_env or {})})
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["git", *args], 124, "", f"git {args[0]} timed out after {timeout:.0f}s")


def net(*args: str) -> subprocess.CompletedProcess:
    """A git command that talks to GitHub. Under git_lock it gets what is left of that hold's NET_TIMEOUT."""
    left = _hold_ends - time.monotonic() if _hold_ends else NET_TIMEOUT
    if left < 0.5:
        return subprocess.CompletedProcess(["git", *args], 124, "", f"git {args[0]} not tried: GitHub took too long before")
    return git(*args, auth=True, timeout=left)


def git_bytes(*args: str, data: bytes = b"") -> bytes:
    """A local git command fed on stdin, its raw output; RuntimeError when it fails."""
    p = subprocess.run(["git", *args], cwd=str(recover.ROOT), input=data, capture_output=True, timeout=120,
                       env=dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0"))
    if p.returncode != 0:
        raise RuntimeError(f"git {args[0]}: {short(p.stderr.decode(errors='replace')) or f'exit {p.returncode}'}")
    return p.stdout


TRACKING = "refs/remotes/origin/main"


def known_tip() -> str:
    """origin/main as this checkout last fetched it, or ''."""
    return git("rev-parse", "--verify", "-q", TRACKING).stdout.strip()


def remote_ref(ref: str) -> tuple:
    """(the commit GitHub has under exactly this ref, or '' when it has no such ref; '' or why GitHub could not be asked).

    git ls-remote lists every ref whose name ENDS in what it is asked for, in alphabetical order. A branch called
    x/refs/pull/21/head, which anyone who may push can make, is refs/heads/x/refs/pull/21/head: it is listed, and
    before the real refs/pull/21/head. So the name on each line is compared whole, never just the first line taken."""
    p = net("ls-remote", "origin", ref)
    if p.returncode != 0:
        return "", short(recover.tail(p.stderr) or f"git ls-remote exit {p.returncode}")
    for ln in p.stdout.splitlines():
        oid, _, name = ln.partition("\t")
        if name == ref:
            return oid, ""
    return "", ""


def github_tip() -> tuple:
    """(main's commit on GitHub, '') or ('', why). Asks for one line and takes no lock: most passes end here."""
    tip, down = remote_ref("refs/heads/main")
    return tip, down or ("" if tip else "GitHub named no main branch")


def fetch() -> str:
    """Fetch origin/main; '' or why it failed. The caller holds git_lock. Both refs are named in full: plain 'main' would
    be a tag of that name first."""
    p = net("fetch", "-q", "origin", f"+refs/heads/main:{TRACKING}")
    return "" if p.returncode == 0 else short(recover.tail(p.stderr) or f"git fetch exit {p.returncode}")


def blob(rev: str, path: str) -> bytes | None:
    try:
        return git_bytes("cat-file", "blob", f"{rev}:{path}")
    except RuntimeError:
        return None


# ---------------------------------------------------------------- trust
def history(tip: str) -> list:
    """[(commit, parents, committer e-mail, subject)] of everything main holds."""
    rows = []
    for ln in git_bytes("log", "--format=%H%x1f%P%x1f%ce%x1f%s", tip).decode(errors="replace").split("\n"):
        f = ln.split("\x1f", 3)
        if len(f) == 4:
            rows.append((f[0], f[1].split(), f[2], f[3]))
    return rows


def main_line(tip: str) -> tuple:
    """({commit: parents followed}, {commit: (pull request number, its head)}) of the history that was main itself.

    A pull request merged on GitHub is a commit with two parents, made and signed by GitHub, whose message names the
    pull request; its first parent is main before it, its second the branch. Only the first is followed, so the
    commits inside a pull request are not main's history. Every other commit's parents are all followed: when the box
    was behind it merged origin/main into its own commits, which puts main's older history on the second parent, and a
    first-parent walk alone would lose it (ec05497 hides the merge of pull request 19 that way)."""
    rows = history(tip)
    maybe = [(c, ps, PR_SUBJECT.match(s)) for c, ps, mail, s in rows
             if len(ps) == 2 and mail == GITHUB and PR_SUBJECT.match(s)]
    merged = {}
    if maybe:
        raw, at = git_bytes("cat-file", "--batch", data="".join(f"{c}\n" for c, _, _ in maybe).encode()), 0
        for c, ps, m in maybe:
            end = raw.index(b"\n", at)
            size = int(raw[at:end].split()[2])
            if github_signature.verify(raw[end + 1:end + 1 + size])[0]:
                merged[c] = (int(m.group(1)), ps[1])
            at = end + 1 + size + 1
    parents = {c: ps[:1] if c in merged else ps for c, ps, _, _ in rows}
    line, todo = {}, [tip]
    while todo:
        c = todo.pop()
        if c not in line and c in parents:
            line[c] = parents[c]
            todo += parents[c]
    return line, {c: n for c, n in merged.items() if c in line}


def why_not_a_merge(commit: str) -> str:
    """In words, how a file that did not come by a pull-request merge came to main."""
    parents, _, rest = git("show", "-s", "--format=%P%x1f%ce%x1f%s", commit).stdout.partition("\x1f")
    mail, _, subject = rest.strip().partition("\x1f")
    signed, how = github_signature.verify(git_bytes("cat-file", "commit", commit))
    head = f"it came to main in {commit[:10]}, which is not a pull request merged on GitHub: "
    if signed and len(parents.split()) < 2:
        return head + ("GitHub made that commit, but with one parent: a squash or rebase merge, or a file saved on the "
                       "website, which git cannot tell apart. Merge with 'Create a merge commit'")
    if signed:
        return head + f"GitHub made that merge, but its message names no pull request ({short(subject, 80)!r})"
    if mail == GITHUB:
        return head + f"it carries GitHub's name, but {how}"
    return head + "a direct push (" + how + ")"


def landing(line: tuple, tip: str, path: str) -> tuple:
    """({pr, head, merge}, '') when `path` at tip came to main once, by a merge made on GitHub, and is unchanged since;
    else ({}, why). A change is any commit of main_line whose copy is none of its parents'."""
    parents, merged = line
    commits = list(parents)
    got = git_bytes("cat-file", "--batch-check=%(objectname)", data="".join(f"{c}:{path}\n" for c in commits).encode())
    ids = {c: "" if ln.endswith(b"missing") else ln.decode() for c, ln in zip(commits, got.split(b"\n"))}
    landed = [c for c in commits if ids[c] and ids[c] not in [ids.get(p, "") for p in parents[c]]]
    if len(landed) != 1:
        shown = ", ".join(c[:10] for c in landed[:4])
        return {}, (f"its file changed after it first came to main ({shown}); an item is never changed or put back: "
                    "open a new one with a new id" if landed else "main's history does not show how it came there")
    if landed[0] not in merged:
        entry = tip  # down the first parents to the commit that put it on main, which is the one to explain
        while parents[entry] and ids.get(parents[entry][0]):
            entry = parents[entry][0]
        return {}, why_not_a_merge(entry)
    if ids[landed[0]] != ids[tip]:
        return {}, "its file is not the one the pull request brought"
    pr, head = merged[landed[0]]
    return {"pr": pr, "head": head, "merge": landed[0]}, ""


def pull_request_head(n: int) -> tuple:
    """(the last commit of pull request n, '') from refs/pull/<n>/head, '' for the commit when there is no such pull
    request, or ('', why) when GitHub could not be asked. GitHub keeps that ref and refuses any push to it, so it shows
    what the merge's message only claims: that n exists and that this merge brought it. (Merges 8 to 20 of this
    repository all match, 2026-12-17.)"""
    return remote_ref(f"refs/pull/{n}/head")


# ---------------------------------------------------------------- the inbox file
class BadItem(ValueError):
    """The file does not follow inbox/README.md; the message says where."""


def when(name: str, text: str) -> datetime:
    for form in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ"):
        with contextlib.suppress(ValueError):
            return datetime.strptime(text, form).replace(tzinfo=timezone.utc)
    raise BadItem(f"{name} must be a UTC time like 2026-12-17T16:00Z")


def parse(item_id: str, raw: bytes) -> dict:
    """The item's header and body. Strict: a header line that is missing, repeated or unknown is an error, so a typo
    in 'expires' cannot leave an item without an end."""
    if len(raw) > MAX_FILE:
        raise BadItem(f"it is over {MAX_FILE >> 10} KB")
    try:
        lines = raw.decode("utf-8").replace("\r\n", "\n").split("\n")
    except UnicodeDecodeError:
        raise BadItem("it is not UTF-8 text") from None
    if lines[0].strip() != "---" or "---" not in [ln.strip() for ln in lines[1:]]:
        raise BadItem("it must start with a header between two lines of ---")
    end = [ln.strip() for ln in lines[1:]].index("---") + 1
    head = {}
    for ln in lines[1:end]:
        name, sep, value = ln.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or name not in ("id", "mode", "created", "expires", "title") or name in head or not value:
            raise BadItem(f"header line {short(ln, 60)!r}: one each of id, mode, created, expires, title")
        head[name] = value
    missing = [n for n in ("id", "mode", "created", "expires", "title") if n not in head]
    if missing:
        raise BadItem(f"its header lacks {', '.join(missing)}")
    if head["id"] != item_id:
        raise BadItem(f"its id is {short(head['id'], 80)!r}, its file name says {item_id}")
    if head["mode"] not in ("run", "ask"):
        raise BadItem("mode must be run or ask")
    if len(head["title"]) > 120 or not head["title"].isprintable():
        raise BadItem("title must be at most 120 printable characters")
    created, expires = when("created", head["created"]), when("expires", head["expires"])
    if not timedelta(0) < expires - created <= timedelta(days=MAX_DAYS):  # no sum: past the year 9999 it raises
        raise BadItem(f"expires must be after created, by at most {MAX_DAYS} days")
    body = "\n".join(lines[end + 1:]).strip()
    item = {**head, "created_at": created.timestamp(), "expires_at": expires.timestamp(), "body": body, "commands": []}
    if head["mode"] == "run":
        item["commands"] = commands(body)
    elif not body:
        raise BadItem("mode ask needs a text under the header")
    return item


def commands(body: str) -> list:
    """The lines of the one ```run block; empty lines and # comments are left out."""
    blocks, inside = [], None
    for ln in body.split("\n"):
        if inside is None and re.fullmatch(r"```run\s*", ln):
            inside = []
        elif inside is not None and ln.strip() == "```":
            blocks.append(inside)
            inside = None
        elif inside is not None:
            inside.append(ln.strip())
    if inside is not None or len(blocks) != 1:
        raise BadItem("mode run needs exactly one closed block that starts with ```run")
    found = [ln for ln in blocks[0] if ln and not ln.startswith("#")]
    if not 1 <= len(found) <= MAX_COMMANDS or any(len(ln) > 1000 for ln in found):
        raise BadItem(f"the ```run block must hold 1 to {MAX_COMMANDS} command lines of at most 1000 characters")
    return found


# ---------------------------------------------------------------- claims
def state_dir() -> Path:
    return recover.ROOT / "ops" / "inbox_state"


def sync_dir(path: Path) -> None:
    """A new name in a folder survives a crash only once the folder itself is synced."""
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)
    sync_dir(path.parent)


def read_json(path: Path) -> dict:
    try:
        obj = json.loads(path.read_text())
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def taken(d: Path) -> bool:
    """The item was started, or ended without a start (refused, expired). Until then its folder means nothing: the claim
    could not be pushed, or the box went down before the start, and a later pass takes the item as if it were new."""
    return (d / "started.json").exists() or (d / "final.json").exists()


def claim(item_id: str, item: dict) -> Path | None:
    """The item's folder with claim.json in it, or None when it was taken before. Nothing may start on this alone: the
    caller pushes the claim (publish_claim), then calls begin. The caller holds inbox.lock."""
    d = state_dir() / item_id
    if taken(d):
        return None
    d.mkdir(parents=True, exist_ok=True)
    sync_dir(d.parent)
    write_text(d / "claim.json", json.dumps({"mode": "unknown", "title": "", "commands": [], **item, "id": item_id,
                                             "claimed": stamp()}, indent=1))
    return d


def begin(d: Path) -> None:
    """The item starts now. The file is made once (FileExistsError the second time) and is on the disk before this
    returns, so whatever happens afterwards the item is never started again from this disk."""
    with open(d / "started.json", "x", encoding="utf-8") as fh:
        json.dump({"started_at": time.time(), "boot": boot_id()}, fh)
        fh.flush()
        os.fsync(fh.fileno())
    sync_dir(d)


def folders() -> list:
    """Every item's folder, oldest id first, also of those not started yet."""
    root = state_dir()
    return sorted(d for d in root.iterdir() if d.is_dir() and ID.fullmatch(d.name)) if root.is_dir() else []


def claims(open_only: bool = True) -> list:
    """The folders of the items taken; only those with something left to do (an end to find, push or post)."""
    return [d for d in folders() if taken(d)
            and not (open_only and (d / "published").exists() and (d / "posted_end").exists())]


def claim_info(d: Path) -> dict:
    """claim.json and started.json together, with a value for whatever is missing."""
    return {"id": d.name, "mode": "unknown", "title": "", "commands": [], "claimed": "unknown", "started_at": 0,
            "boot": "", **read_json(d / "claim.json"), **read_json(d / "started.json")}


def final(d: Path) -> dict:
    return read_json(d / "final.json")


WITHHELD = "The text is withheld: a key was still in it after masking. It is in ops/inbox_state/ on the box."


def page(c: dict, status: str, facts: dict, body: str) -> str:
    """outbox/<id>.md: a header a script can read, then the title and the text, both masked here."""
    head = {"id": c["id"], "mode": c["mode"], "status": status, "claimed": c["claimed"], **facts}
    if c.get("merge"):
        head["approved"] = f"pull request {c['pr']}, merged on GitHub in {c['merge'][:10]}"
    text = mask(f"# {c.get('title') or c['id']}\n\n{body.strip()}\n")
    if leaks(text):
        text = f"# {c['id']}\n\n{WITHHELD}\n"
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in head.items()) + "---\n\n" + text


def finish(d: Path, status: str, facts: dict, body: str, note: str) -> None:
    """Record how the item ended: final.md (the outbox file), then final.json, whose presence is the end. `note` goes
    on the Telegram line."""
    text = page(claim_info(d), status, {"finished": stamp(), **facts}, body)
    if WITHHELD in text:
        note += "; the text was withheld, a key was in it"
    for name in ("published", "posted_end"):  # an answer that came after the item was reported as interrupted
        (d / name).unlink(missing_ok=True)
    write_text(d / "final.md", text)
    write_text(d / "final.json", json.dumps({"status": status, "note": short(note, 300), "at": time.time()}))


def outbox_path(item_id: str) -> str:
    return f"{OUTBOX}/{item_id}.md"


# ---------------------------------------------------------------- publishing
def build_commit(tip: str, files: dict, message: str) -> str:
    """A commit on top of tip that changes only `files`. Made in an index of its own: the checkout is not touched."""
    scratch = git("rev-parse", "--git-path", "inbox-publish.index").stdout.strip()
    scratch = scratch if os.path.isabs(scratch) else str(recover.ROOT / scratch)
    env = {"GIT_INDEX_FILE": scratch}

    def must(*args: str) -> str:
        p = git(*args, extra_env=env)
        if p.returncode != 0:
            raise RuntimeError(f"git {args[0]}: {short(recover.tail(p.stderr)) or f'exit {p.returncode}'}")
        return p.stdout.strip()

    for left in (scratch, scratch + ".lock"):  # of a run that was killed; one at a time, under git_lock
        Path(left).unlink(missing_ok=True)
    try:
        must("read-tree", tip)
        for path, text in sorted(files.items()):
            oid = git_bytes("hash-object", "-w", "--stdin", data=text.encode()).decode().strip()
            must("update-index", "--add", "--cacheinfo", f"100644,{oid},{path}")
        return must("commit-tree", must("write-tree"), "-p", tip, "-m", message)
    finally:
        Path(scratch).unlink(missing_ok=True)


# What a reason for not publishing starts with when the next file would fare no better in this pass
AWAY = "GitHub does not answer"
BUSY = "a recover is running"


def publish(files: dict, message: str, tries: int = 5) -> tuple:
    """Put `files` ({outbox path: text}) on GitHub's main. (ok, the commit or why not). The caller holds git_lock.

    After a refused push, main is fetched again: when it moved, the commit is built anew on the new tip and pushed;
    when it did not, the refusal has another cause and is reported. A push whose answer was lost shows as the files
    being there already."""
    patterns = repair_git.box_owned("research")
    for path in files:
        if not path.startswith(OUTBOX + "/") or not repair_git.owned(path, patterns):
            return False, f"{path} is not a file the inbox may write"
    refused, before = "", ""
    for attempt in range(tries):
        bad = fetch()
        if bad:
            return False, f"{AWAY}: {bad}"
        tip = known_tip()
        if all(blob(tip, p) == t.encode() for p, t in files.items()):
            follow()
            return True, tip[:10]
        if refused and tip == before:
            return False, f"push refused: {refused}"
        before = tip
        try:
            commit = build_commit(tip, files, message)
        except RuntimeError as exc:
            return False, short(exc)
        p = net("push", "-q", "origin", f"{commit}:refs/heads/main")
        if p.returncode == 0:
            follow()
            return True, commit[:10]
        refused = short(recover.tail(p.stderr) or f"git push exit {p.returncode}")
        time.sleep(min(attempt, 3))
    return False, f"main moved at each of {tries} tries; last: {refused}"


def follow() -> None:
    """Bring the box's own main up to origin/main when all it lacks is inbox and outbox files, so an answer does not
    leave the box 'behind' (the research job would run a whole recover for it) or have the next push.py refused. With
    anything else in between (a merged pull request with code) it is left to recover.py, which also restarts the
    daemons onto the code. Left alone too while another merge is open or the merge does not go through. An
    outbox/<id>.md written by hand here, or an inbox/<id>.md in the way, is put back first: it would stop this merge and
    every later one."""
    if git("symbolic-ref", "--short", "-q", "HEAD").stdout.strip() != "main" \
            or git("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        return
    recover.restore_outbox()
    names = git("diff", "--name-only", f"HEAD...{TRACKING}")
    paths = names.stdout.split("\n")[:-1]
    if names.returncode != 0 or not paths or any(not p.startswith(("inbox/", OUTBOX + "/")) for p in paths):
        return
    if git("merge", "-q", "--no-edit", TRACKING).returncode != 0 \
            and git("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        if not recover.settle_conflicts(recover.ROOT) or git("commit", "-q", "--no-edit").returncode != 0:
            git("merge", "--abort")


def push_final(d: Path) -> str:
    """Publish a finished item's final.md; '' or why it did not work. The caller holds git_lock."""
    end = final(d)
    ok, detail = publish({outbox_path(d.name): (d / "final.md").read_text(encoding="utf-8")},
                         f"inbox {d.name}: {end.get('status')}")
    if ok:
        write_text(d / "published", detail + "\n")
    return "" if ok else detail


# ---------------------------------------------------------------- the pass
def file_id(raw: bytes | None) -> str:
    """Git's name for this content, kept in the claim, so a change to the file of an item taken before is seen."""
    return git_bytes("hash-object", "--stdin", data=raw).decode().strip() if raw is not None else ""


def scan(tip: str) -> tuple:
    """(items not taken yet, as {id: blob bytes or None for something that is no plain file}, names that are no item,
    items taken before whose file is another one now, as {id: file_id}). Only files directly in inbox/ count:
    inbox/examples/ is never read, and README.md is not an item."""
    items, odd, changed = {}, [], {}
    listing = git_bytes("ls-tree", "-z", tip, "inbox/").decode(errors="replace")
    for rec in listing.split("\0"):
        meta, _, path = rec.partition("\t")
        name = path[len("inbox/"):]
        if not name or name == "README.md" or meta.split()[1] == "tree":
            continue
        item_id = name[:-3] if name.endswith(".md") else ""
        if not ID.fullmatch(item_id) or len(item_id) > MAX_ID:
            odd.append(name)
        elif not taken(state_dir() / item_id):
            items[item_id] = blob(tip, path) if meta.split()[0] in ("100644", "100755") else None
        elif claim_info(state_dir() / item_id).get("file") not in (None, "", meta.split()[2]):
            changed[item_id] = meta.split()[2]
    return items, odd, changed


def answered(tip: str, item_id: str) -> str:
    """'' when outbox/<id>.md was never on main; else its status now, or 'removed'. With the box's own record gone (a
    new disk, a new checkout), this is what keeps an item from running twice: nothing starts before its claim is there."""
    path = outbox_path(item_id)
    if not git("rev-list", "-1", "--full-history", tip, "--", path).stdout.strip():
        return ""
    m = re.search(r"(?m)^status: (\w+)", (blob(tip, path) or b"").decode(errors="replace"))
    return m.group(1) if m else "removed"


def judge(tip: str, item_id: str, raw: bytes | None, line: tuple) -> tuple:
    """(what to do, why, the item): 'ready', 'refused', 'expired', 'lost' (claimed on GitHub, no claim here), 'done',
    or 'wait' when GitHub could not be asked about the pull request. Nothing in a file that did not come by a pull
    request is read, let alone repeated in the answer."""
    before = answered(tip, item_id)
    # this box's own claim, pushed, and cut off before the start: claim.json says what it was. One made for a lost item
    # (close_unstarted) says 'unknown'
    mine = before == "running" and claim_info(state_dir() / item_id)["mode"] != "unknown"
    if before and not mine:
        return ("lost" if before == "running" else "done"), "", {}
    if raw is None:
        return "refused", "it is not a plain file", {}
    proof, why = landing(line, tip, f"inbox/{item_id}.md")
    if why:
        return "refused", why, {}
    head, down = pull_request_head(proof["pr"])
    if down:
        return "wait", down, {}
    if head != proof["head"]:
        return "refused", (f"merge {proof['merge'][:10]} says it is pull request {proof['pr']}, but that is not what it "
                           "brought"), {}
    try:
        item = {**parse(item_id, raw), **proof}
    except BadItem as exc:
        return "refused", str(exc), proof
    except Exception as exc:  # noqa: BLE001 - parse looks at the text alone, so it would fail the same way at every pass
        return "refused", f"it cannot be read ({type(exc).__name__}: {short(exc, 120)})", proof
    if item["created_at"] > now().timestamp() + 86400:  # it would not expire for as long; a time zone slip is under a day
        return "refused", f"created is in the future ({item['created']})", proof
    if now().timestamp() > item["expires_at"]:
        return "expired", f"it expired {item['expires']} and was not started", {**item, "commands": []}
    return "ready", "", item


def close_unstarted(item_id: str, status: str, why: str, item: dict) -> Path | None:
    """Claim an item and end it in one go: refused, expired, or found claimed on GitHub by a box state that is gone.
    Cut off in between, it is judged again by the next pass."""
    d = claim(item_id, item)
    if d is not None:
        finish(d, status, {}, f"{status.capitalize()}: {why}.", f"{status}: {why}")
    return d


LOST = ("GitHub says this item was started, and this box has no record of it (a new disk or checkout). It is not run "
        "again; open a new item to repeat it")


def start_page(d: Path) -> str:
    """outbox/<id>.md while the item runs: the claim, visible on GitHub."""
    c = claim_info(d)
    what = f"{len(c['commands'])} command(s)" if c["mode"] == "run" else "a question for the model"
    return page(c, "running", {}, f"Started: {what}. This file is replaced by the answer. If it stays like this, the "
                                  "item was cut off: the next inbox pass on the box reports that.")


def publish_claim(d: Path) -> str:
    ok, detail = publish({outbox_path(d.name): start_page(d)}, f"inbox {d.name}: started")
    return "" if ok else detail

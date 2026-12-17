"""One pass of the GitHub inbox: find what the owner merged, run it, put the answer on GitHub, say so in one line.

  sh scripts/py scripts/inbox_run.py             one pass (the cron job regime-inbox, every 3 minutes, no model)
  sh scripts/py scripts/inbox_run.py --status    the claims on this box, one line each; changes nothing

It prints 'POST <line>' for each line Telegram should get and nothing on an idle pass; ops/cron/scripts/regime_inbox.sh
passes those lines on. What an item is and what it may run: inbox/README.md, scripts/inbox_commands.py. The rules on
trust, claims and publishing: scripts/inbox_lib.py.

A pass, under ops/locks/inbox.lock so two never overlap:
1. ask GitHub for main's commit (one line, no lock). The same as last time and nothing open: done.
2. fetch if it moved.
3. settle what is open: an item whose worker is gone (the box restarted, the process was killed) is ended as
   interrupted, with what it had done so far; an answer not on GitHub yet is pushed. When only the worker was killed, its
   command has a session of its own and lives on: the item stays open until that ends or its time is up.
4. judge the new files. Refused and expired ones are answered at once. The first mode run item that may run is claimed,
   the claim is pushed, and a worker is started; the others wait for the next pass, so two never run at once. When the
   claim cannot be pushed nothing starts and the next pass takes the item again. A mode ask item is left for
   inbox_gate.py. An item that cannot be judged for an error is left for the next pass too, the others go on, and the
   pass ends with exit 1 and that error. One that has an outbox file this box knows nothing of is not run, which is said.
5. wait up to 40 seconds for the worker, then print the lines not posted yet. A job that needs longer gets a line for
   its start now and one for its end from a later pass.

The worker is detached because of how Hermes ends a cron script: at its timeout (cron.script_timeout_seconds, 3600 by
default in v1.0.6, less if the box's config says so) it kills the script and every descendant it can find by parent,
those in a session of their own included (cron/scheduler_script.py, agent/deadline.py). So the worker forks and its
first process exits: the kernel hands it to PID 1 and it is nobody's descendant. It holds ops/inbox_state/<id>/
worker.lock for as long as it lives, which is how a pass knows. A restart of the gateway restarts the box and ends it;
that is the interrupted case.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox_commands  # noqa: E402
import inbox_lib as lib  # noqa: E402
import recover  # noqa: E402

WAIT = 40  # seconds a pass waits for the worker it started
HEAD_KEEP, TAIL_KEEP = 120_000, 60_000  # bytes of one command's output that go into the answer
ALL_KEEP = 900_000  # characters of all outputs together; past it each command keeps LEAN
LEAN = 4_000
EDGE = 8_192  # dropped at the cut of a line too long to keep whole, where half a key could be left
DOWN_AFTER = 30 * 60  # seconds without GitHub before it is said
SAY_AGAIN = 6 * 3600
SELF = Path(__file__).resolve()


def post(line: str) -> None:
    print(f"POST {lib.short(line, 500)}", flush=True)


# ---------------------------------------------------------------- the worker
def kept_output(path: Path, room: int) -> str:
    """The masked text to show: all of it, or the first HEAD_KEEP and the last TAIL_KEEP bytes of a long output (the
    start says what ran, the end how it went), cut between lines. A key sits on one line, so a whole line is masked
    whole; where a single line is longer than the window, its cut edge is dropped after masking. Only the two windows
    are read: an output can be RAW_LIMIT long."""
    size = path.stat().st_size if path.exists() else 0
    if not size:
        return ""
    head, tail = (HEAD_KEEP, TAIL_KEEP) if room >= HEAD_KEEP + TAIL_KEEP else (LEAN // 2, LEAN // 2)
    with open(path, "rb") as fh:
        if size <= head + tail:
            return lib.mask(lib.printable(fh.read().decode("utf-8", errors="replace"))).strip("\n")
        first = fh.read(head).decode("utf-8", errors="replace")
        fh.seek(size - tail)
        last = fh.read().decode("utf-8", errors="replace")
    whole, newline, _ = first.rpartition("\n")
    first = lib.mask(lib.printable(whole)) if newline else lib.mask(lib.printable(first))[:-EDGE]
    if "PRIVATE KEY-----" in last.partition("-----BEGIN")[0]:  # the window starts inside a key block
        last = last.partition("PRIVATE KEY-----")[2]
    _, newline, whole = last.partition("\n")
    last = lib.mask(lib.printable(whole)) if newline else lib.mask(lib.printable(last))[EDGE:]
    return f"{first}\n[... left out here: the output was {size:,} bytes ...]\n{last}".strip("\n")


def fence(text: str) -> str:
    """A code fence longer than any run of backticks in the text."""
    return "`" * max(3, 1 + max((len(run) for run in re.findall("`+", text)), default=0))


def block(text: str) -> str:
    return f"{fence(text)}text\n{text.strip(chr(10))}\n{fence(text)}" if text.strip() else "(no output)"


def outcome(r: dict) -> str:
    if r["state"] == "refused":
        return f"refused, not run: {r['why']}"
    how = r["why"] or f"exit {r['exit']}"
    return f"{r['state']} ({how}, {r['seconds']} s)"


def report(d: Path, commands: list, results: list) -> str:
    """The body of the answer: each command line, how it ended and what it printed."""
    parts = [f"Each script may run {inbox_commands.SCRIPT_TIMEOUT // 60} minutes and each other command "
             f"{inbox_commands.READ_TIMEOUT // 60}. Of a long output the first {HEAD_KEEP:,} and the last {TAIL_KEEP:,} "
             "bytes are kept, and the gap is marked. Keys are replaced by ***. A command that fails does not stop "
             "the ones after it. No shell is involved."]
    for i, line in enumerate(commands):
        r = results[i] if i < len(results) else {"state": "not finished"}
        parts.append(f"## {i + 1}. {outcome(r) if i < len(results) else r['state']}\n\n{block(line)}")
        shown = d / f"{i + 1}.txt"
        if r["state"] in ("ok", "failed"):
            parts.append("Output:")
            parts.append(block(shown.read_text(encoding="utf-8") if shown.exists() else ""))
    return "\n\n".join(parts)


def counts(results: list) -> dict:
    return {k: sum(r["state"] == k for r in results) for k in ("ok", "failed", "refused")}


def said(results: list) -> str:
    return ", ".join(f"{n} {k}" for k, n in counts(results).items())


def work(item_id: str, lock_fd: int) -> int:
    """Run the item's commands one after the other and write the answer. Started by start() only."""
    os.set_inheritable(lock_fd, False)  # no command, and no daemon one restarts, may keep this lock alive
    if os.fork():
        os._exit(0)  # the parent start() waits for; the child now belongs to PID 1 and holds the lock
    d = lib.state_dir() / item_id
    c, results = lib.claim_info(d), []

    def save(current, **command) -> None:
        lib.write_text(d / "progress.json", json.dumps({"pid": os.getpid(), "results": results, "current": current,
                                                        **command}, indent=1))

    def begun(pid, limit) -> None:
        with contextlib.suppress(OSError):  # a full disk: the command goes on, only its process id is not known
            save(len(results), command=pid, until=time.time() + limit)

    try:
        blind, room = lib.load_mask(), ALL_KEEP
        for i, line in enumerate(c["commands"]):
            save(i)  # before the command: after a restart this is the one that may have been cut off
            raw = d / f"{i + 1}.raw"
            try:
                kind, argv = inbox_commands.check(line)
            except inbox_commands.Refused as exc:
                results.append({"state": "refused", "why": lib.short(exc, 300), "exit": None, "seconds": 0})
                continue
            r = inbox_commands.run(kind, argv, raw, begun)
            text = f"(withheld: {blind})" if blind else kept_output(raw, room)
            room -= len(text)
            lib.write_text(d / f"{i + 1}.txt", text + "\n")
            raw.unlink(missing_ok=True)
            results.append({"state": "ok" if r["exit"] == 0 else "failed", **r})
        save(None)
        n = counts(results)
        status = "done" if n["ok"] == len(results) else "failed" if not n["ok"] else "partly"
        lib.finish(d, status, {"commands": said(results)}, report(d, c["commands"], results),
                   f"{status}, {said(results)}")
    except Exception as exc:  # noqa: BLE001 - an item always ends with an answer
        lib.finish(d, "failed", {"commands": said(results)},
                   f"The worker stopped: {type(exc).__name__}: {lib.short(exc)}\n\n" + report(d, c["commands"], results),
                   f"failed, the worker stopped ({type(exc).__name__}) after {len(results)} of {len(c['commands'])}")
    with lib.git_lock(60) as had:
        if had:
            lib.push_final(d)  # if not, the next pass pushes it
    return 0


def start(item_id: str, item: dict) -> tuple:
    """Claim a mode run item, push the claim and start its worker: (its folder, '') or (None, why it did not start).
    The worker's lock is taken here, under the pass's own lock, and handed over open, so no pass sees an item that
    looks abandoned while its worker is being started."""
    d = lib.claim(item_id, item)
    with lib.git_lock(20) as had:
        bad = lib.publish_claim(d) if had else lib.BUSY
    if bad:
        return None, bad
    lock = lib.try_lock(d / "worker.lock")
    lib.begin(d)
    log = recover.ROOT / "ops" / "logs" / "inbox.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as out:
        out.write(f"== {lib.stamp()} {item_id}\n")
        out.flush()
        first = subprocess.Popen([sys.executable, str(SELF), "--work", item_id, "--lock-fd", str(lock.fileno())],
                                 cwd=str(recover.ROOT), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(lock.fileno(),))
        first.wait(timeout=60)
    lock.close()  # the worker has it now; if it never started, the next pass finds it free and says interrupted
    return d, ""


# ---------------------------------------------------------------- the pass
def command_alive(d: Path) -> bool:
    """The command a killed worker left behind (kill -9, out of memory) still runs, or something of its process group
    does, and its time is not up. Past that nothing is waited for: the number may be another process's by then, which is
    also why nothing is killed by it."""
    progress = lib.read_json(d / "progress.json")
    if not progress.get("command") or time.time() > progress.get("until", 0):
        return False
    try:
        os.killpg(progress["command"], 0)
    except OSError:
        return False
    return True


def gone(d: Path, c: dict) -> str:
    """Why an item that started and has no end will not get one, or '' while it still may."""
    if c["boot"] and c["boot"] != lib.boot_id():
        return "the box restarted"
    if c["mode"] == "ask":
        waited = time.time() - c["started_at"]
        return f"no answer in {lib.ASK_LIMIT // 3600} hours (is the model out of credit?)" if waited > lib.ASK_LIMIT else ""
    lock = lib.try_lock(d / "worker.lock")
    if lock is None:
        return ""
    lock.close()
    return "" if lib.final(d) or command_alive(d) else "its process is gone (killed, or the box restarted)"


def interrupt(d: Path, c: dict, why: str) -> None:
    if c["mode"] != "run":
        lib.finish(d, "interrupted", {}, f"Interrupted: {why}. The question was handed to the model and no answer was "
                   "written. It is not taken again by itself; open a new item with a new id.",
                   f"interrupted: {why}; not taken again")
        return
    progress = lib.read_json(d / "progress.json")
    results, current, total = progress.get("results") or [], progress.get("current"), len(c["commands"])
    if current is not None and current == len(results):
        cut = (f"Command {current + 1} had started and may have done part of its work. Check what it changed before "
               "repeating it.")
    else:
        cut = "Every command had ended." if results and len(results) == total else "No command was cut off."
    lib.finish(d, "interrupted", {"commands": f"{said(results)}, of {total}"},
               f"Interrupted: {why}. {cut} Nothing is run again by itself; open a new item with a new id.\n\n"
               + report(d, c["commands"], results),
               f"interrupted after {len(results)} of {total} commands: {why}; not run again")


def settle() -> None:
    """End what will not end by itself and push the answers that are not on GitHub yet, each under a hold of the lock of
    its own, so a recover that waits for it gets in between. When GitHub does not answer, the rest is left for the next
    pass instead of waiting for it once per answer."""
    unpushed = []
    for d in lib.claims():
        c = lib.claim_info(d)
        if not lib.final(d):
            why = gone(d, c)
            if not why:
                continue
            interrupt(d, c, why)
        if not (d / "published").exists():
            unpushed.append(d)
    for d in unpushed:
        with lib.git_lock(20) as had:
            bad = lib.push_final(d) if had else lib.BUSY
        if bad.startswith((lib.AWAY, lib.BUSY)):
            return


def notices(seen: dict) -> None:
    """The lines not posted yet. Marked after they are printed: cut off in between, a line comes twice, never not."""
    for d in lib.claims():
        c, end, where = lib.claim_info(d), lib.final(d), lib.outbox_path(d.name)
        if not end:
            if not (d / "posted_start").exists():
                what = f"{len(c['commands'])} command(s)" if c["mode"] == "run" else "a question for the model"
                post(f"inbox {d.name}: started, {what}; a line follows when it ends")
                lib.write_text(d / "posted_start", lib.stamp() + "\n")
            continue
        if (d / "posted_end").exists():
            continue
        pushed = (d / "published").exists()
        if not pushed and time.time() - end.get("at", 0) < 10 * 60:
            continue  # a recover or GitHub is in the way: a few more passes before saying so
        post(f"inbox {d.name}: {end.get('note')}; "
             + (f"answer in {where}" if pushed else f"the answer is not on GitHub yet, each pass tries again ({where})"))
        lib.write_text(d / "posted_end", lib.stamp() + "\n")
    for item_id, since in seen.get("waiting", {}).items():
        if time.time() - since > DOWN_AFTER and item_id not in seen.get("waiting_said", []):
            why = seen.get("held", {}).get(item_id)
            post(f"inbox {item_id}: " + (f"not started yet, its claim cannot be put on GitHub ({why}); each pass tries again"
                                         if why else "a question is waiting and the job regime-inbox-ask has not taken it"))
            seen.setdefault("waiting_said", []).append(item_id)


def take_new(tip: str, seen: dict) -> tuple:
    """Step 4. (the folder of the item whose worker was started, or None; the first error of an item that could not be
    judged, or '')."""
    items, odd, changed = lib.scan(tip)
    for name in odd:
        if name not in seen.setdefault("odd", []):
            post(f"inbox: {name!r} is not an item (its name must be <date>-<nn>-<words>.md, see inbox/README.md); ignored")
            seen["odd"].append(name)
    for item_id, now_is in changed.items():
        if seen.setdefault("changed", {}).get(item_id) != now_is:
            post(f"inbox {item_id}: its file was changed after the item was taken; the change is ignored, "
                 f"{lib.outbox_path(item_id)} answers the first version. Open a new item with a new id")
            seen["changed"][item_id] = now_is
    before, waiting, started, error = seen.get("waiting", {}), {}, None, ""
    seen["later"], seen["held"] = [], {}
    line = lib.main_line(tip) if items else None
    busy = any(lib.claim_info(d)["mode"] == "run" and not lib.final(d) for d in lib.claims())
    away = False  # GitHub or the lock failed one item: the others are left for the next pass, each would wait as long
    for item_id, raw in sorted(items.items()):
        try:
            verdict, why, item = ("wait", "", {}) if away else lib.judge(tip, item_id, raw, line)
            if verdict == "done":
                if item_id not in seen.setdefault("answered", []):
                    seen["answered"].append(item_id)
                    where = lib.outbox_path(item_id)
                    # a box that lost its state finds its own answers there, with a status or taken away since: not said
                    if seen.get("tip") or (lib.blob(tip, where) and lib.answered(tip, item_id) == "removed"):
                        post(f"inbox {item_id}: not run: {where} was on GitHub before this box took the item. Open a new "
                             "item with a new id")
                continue
            item = {**item, "file": lib.file_id(raw)}
            if verdict in ("refused", "expired"):
                lib.close_unstarted(item_id, verdict, why, item)
            elif verdict == "lost":
                lib.close_unstarted(item_id, "interrupted", lib.LOST, item)
            elif verdict == "ready" and item["mode"] == "ask":
                waiting[item_id] = before.get(item_id, time.time())
            elif verdict == "ready" and not busy and not started:
                started, bad = start(item_id, item)
                if bad:
                    waiting[item_id], seen["held"][item_id] = before.get(item_id, time.time()), bad
                    away = bad.startswith((lib.AWAY, lib.BUSY))
            else:  # 'wait', or 'ready' while another one runs
                seen["later"].append(item_id)
                if verdict == "wait":
                    away = True
                    if item_id in before:
                        waiting[item_id] = before[item_id]
        except Exception as exc:  # noqa: BLE001 - it must not keep the items after it, or the Telegram lines, from going
            error = error or f"inbox {item_id}: {type(exc).__name__}: {lib.short(exc)}"
            seen["later"].append(item_id)
    seen["waiting"] = waiting
    settle()  # pushes the refusals made above
    return started, error


def one_pass() -> str:
    """Steps 1 to 5; the error of an item that could not be judged, or ''."""
    seen_file = lib.state_dir() / "seen.json"
    lib.state_dir().mkdir(parents=True, exist_ok=True)
    seen = lib.read_json(seen_file)
    before = json.dumps(seen, sort_keys=True)
    tip, down = lib.github_tip()
    started, error = None, ""
    if down:
        seen.setdefault("down_since", time.time())
        if time.time() - seen["down_since"] > DOWN_AFTER and time.time() - seen.get("down_said", 0) > SAY_AGAIN:
            post(f"inbox: GitHub does not answer since {int((time.time() - seen['down_since']) // 60)} minutes ({down}); "
                 "nothing new is picked up")
            seen["down_said"] = time.time()
        settle()
    else:
        seen.pop("down_since", None)
        seen.pop("down_said", None)
        if tip == seen.get("tip") and not seen.get("later") and not seen.get("waiting") and not lib.claims():
            return ""
        if tip != lib.known_tip():
            with lib.git_lock(5) as had:
                bad = lib.fetch() if had else lib.BUSY
            tip = "" if bad else lib.known_tip()
        settle()
        if tip:
            started, error = take_new(tip, seen)
            seen["tip"] = tip
    until = time.monotonic() + WAIT
    while started and time.monotonic() < until and not ((started / "published").exists() or not worker_alive(started)):
        time.sleep(0.5)
    if started:
        settle()  # it ended without reaching GitHub, or died at once
    notices(seen)
    if json.dumps(seen, sort_keys=True) != before:
        lib.write_text(seen_file, json.dumps(seen, indent=1))
    return error


def worker_alive(d: Path) -> bool:
    lock = lib.try_lock(d / "worker.lock")
    if lock is not None:
        lock.close()
    return lock is None


def status() -> None:
    for d in lib.folders():
        c, end = lib.claim_info(d), lib.final(d)
        how = end.get("note") or ("not started yet" if not lib.taken(d) else "running" if not gone(d, c)
                                  else "cut off, not reported yet")
        print(lib.short(f"{d.name}: {c['mode']}, claimed {c['claimed']}, {how}, "
                        f"{'on GitHub' if (d / 'published').exists() else 'not on GitHub'}", 300))
    if not lib.folders():
        print("no inbox item was taken on this box yet")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--work", help=argparse.SUPPRESS)
    ap.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.work:
        return work(a.work, a.lock_fd)
    blind = lib.load_mask()
    if a.status:
        status()
        return 0
    lock = lib.try_lock(lib.lock_path("inbox.lock"))
    if lock is None:
        return 0  # the pass before this one, or the ask job's gate, is still at work
    try:
        if blind:
            print(f"note: {blind}", file=sys.stderr)
        error = one_pass()
        if error:
            print(error, flush=True)
            return 1
    except Exception as exc:  # noqa: BLE001 - one masked line instead of a traceback, which the wrapper would post
        print(f"{type(exc).__name__}: {lib.short(exc)}", flush=True)
        return 1
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

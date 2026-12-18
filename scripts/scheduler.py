"""Scheduler. Runs the deterministic jobs at fixed UTC times, no model involved.

Each job runs once per slot, under a lock, and writes a results file. A second
copy exits on the lock. The health check reads heartbeats and the hosted files
and posts to Telegram when the set of problems changes, plus one daily list.

Jobs, UTC:
  02:12  the next step of the LS2 study (ls2_run.py --stage auto; exit 75, the long history is not complete, counts as
         ran: that is a few seconds a night, and nothing is posted). One attempt a night, of up to 40 minutes: the gates on
         one night, the score on the next, then nothing. The hour's jobs run late on those two nights, the desk included
  04:12  Binance universe refresh: settled perps retired, new coin perps added (exit 3, a listing that failed or a
         guard that refused, writes nothing and is tried again like any failure)
  05:30  Coinalyze refresh (refresh_coinalyze.py --deadline 780); exit 75, work
         left, closes the slot: recover's catch-up retries it, not this loop
  05:37  laevitas refresh; exit 3, a guard refusing the vendor's daily rows, closes
         the slot as a failure: the same rows would come back
  05:45  universe re-rank (scripts/universe_rank.py)
  06:30  laevitas realtime snapshot
  06:40  derivatives key from the raw store
  06:45  heat_stats key from the panel (exit 3, panel stale, counts as ran)
  06:48  risk state and dial (scripts/score_r2.py)
  06:51  macro pull (exit 2, a source failed but its last file is recent, counts as ran; exit 3, a series is stale, is
         reported and not run again: the pull retries each series itself)
  every hour at :10  the long/short book at live prices on the page (ls_live.py --push: dashboard/keys/ls_live.json,
                     pushed alone as the dashboard's ls_live.json when it changed; exit 75, a recover holding the
                     lock, counts as ran: the recover puts the key in data.json)
  every hour at :15  hourly store backfill for the relative-strength board
  every hour at :25  refill of interior holes in data/panel_xs (time-boxed; idle once filled)
  every hour at :35  funding_rate on data/panel_xs rows without it (time-boxed; idle once current; exit 3, a guard
                     refusing a name's page, closes the slot as a failure, and every run exits 3 while the refusal
                     stands, a run that waits for panel_append included; the health check names each refused name)
  every hour at :45, but 05-07  the long daily store data/panel_xs_long (time-boxed; idle between weekly rounds; exit 3,
                     a listing or a name refused, closes the slot as a failure, on every run while the refusal stands,
                     and the health check names each, as for panel_xs_funding)
  every hour at :50  the paper desk (desk_run.py): the day's marks, and on a Tuesday the week's list (exit 75, something is
                     not on file yet, counts as ran; exits 2 and 3 close the slot as a failure, and the health check names
                     what stands)
  every hour at :05  health check
No two jobs share a minute: a daily job is not at an hourly job's minute in an hour it runs, so the loop runs each at
its own time and none waits for another that was due with it (the daily ones moved for that on 2026-12-18 by two minutes:
02:10, 04:10, 05:35 and 06:50 were the minutes of ls_live, panel_xs_funding and the desk).

A daily job may start from its minute until 120 minutes later, the same UTC
day, so one long job ahead of it does not cost it the day. A slot gets at most
3 attempts (or the job's own number), at least 5 minutes apart. A script that
is missing, exits outside its ok_codes or times out is recorded as a failure
and reported by the health check until a clean run replaces it; a daily window that closes without a
clean run gets a final record saying so, which counts as a failure unless the
job has no record of an earlier day: a job merged in the afternoon has not
missed its morning. book_composite.py is not in the repo, so the book-marks job
is off until it is.

Usage: python3 scripts/scheduler.py
"""

import glob
import json
import os
import re
import sys
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from regime_tester.counter import status_text  # noqa: E402
RESULTS = os.path.join(ROOT, "results")
PY = "/opt/hermes/.venv/bin/python3"
ENV = dict(os.environ, PYTHONPATH="/opt/data/.local/lib/python3.14/site-packages")
COUNTER = os.path.join(ROOT, "results", "sweeps", "counter.json")
STATUS = os.path.join(ROOT, "ops", "sweep_status")

# ok_codes: exits that count as a clean run (default [0]). done_codes: exits that close the slot for the day
# although the run is not clean. args: appended to the script, run under the same PY and ENV. standing: a JSON file the
# script keeps of what a done code is about, {name: {"why", "since"}}; the health check posts each name on its own.
# notices: such a file of names a clean run leaves for the owner to decide on, posted likewise whatever the exit was.
# not_hours: the UTC hours an hourly job leaves out. attempts: the most tries a slot gets, when not MAX_ATTEMPTS.
# page: the key of the LS2 study, whose failed gates, refused store and waiting score the health check posts whatever the
# exit was.
JOBS = [
    # LS2 (research/outside/LS2_PREREG.md). 02:12, after ls_live's :10: panel_append is through with the day before, the
    # desk had its 00:50 and 01:50 runs to freeze a Tuesday's list before the one loop is taken for up to 40 minutes, no
    # pull runs, and the 04:12 window and the 05:30 pulls come after it. One attempt: a run that timed out three times
    # would hold the loop for two hours, and the next night does as well
    {"name": "ls2_study", "at": "02:12", "script": "scripts/ls2_run.py", "args": ["--stage", "auto"], "timeout": 2400,
     "ok_codes": [0, 75], "attempts": 1, "page": "dashboard/keys/ls2.json"},
    # after panel_append's day (done about 00:45), so yesterday's zero-volume bars are there to confirm a settled name
    {"name": "universe_refresh", "at": "04:12", "script": "scripts/universe_refresh.py",
     "notices": "ops/universe_relisted.json"},
    {"name": "daily_refresh", "at": "05:30", "script": "scripts/refresh_coinalyze.py",
     "args": ["--deadline", "780"], "timeout": 900, "done_codes": [75]},
    # exit 3: a guard refused the vendor's daily basis, funding or vol rows (backlog N10); the same rows come back, so
    # the slot closes on it, still reported as a failure, as recover records it without a retry
    {"name": "laevitas_refresh", "at": "05:37", "script": "scripts/laevitas_refresh.py", "done_codes": [3]},
    {"name": "rerank", "at": "05:45", "script": "scripts/universe_rank.py"},
    {"name": "laevitas_snapshot", "at": "06:30", "script": "scripts/laevitas_snapshot.py", "timeout": 2400},
    {"name": "derivatives_key", "at": "06:40", "script": "scripts/build_derivatives_key.py"},
    {"name": "heat_stats", "at": "06:45", "script": "scripts/build_heat_stats.py", "ok_codes": [0, 3]},
    {"name": "risk_state", "at": "06:48", "script": "scripts/score_r2.py"},
    {"name": "macro_pull", "at": "06:51", "script": "scripts/macro_pull.py", "timeout": 600, "ok_codes": [0, 2],
     "done_codes": [3]},
    # the open week's baskets at live prices, on the page within the hour (2026-12-17). Hourly: one GitHub Pages build
    # an hour at most (Pages allows about 10), seconds of reads plus at most 40 s of network under the lock, so the one
    # loop is not held up; the Telegram alerts cover the minutes between. 75: a recover held the lock (it carries the
    # key in data.json); 2, a push that failed, is retried in the hour like any failure. Ahead of the backfill: a slot
    # the loop reaches late runs before that 15-minute job
    {"name": "ls_live", "at": ":10", "script": "scripts/ls_live.py", "args": ["--push"], "timeout": 300,
     "ok_codes": [0, 75]},
    {"name": "intraday_backfill", "at": ":15", "script": "scripts/backfill_intraday.py", "timeout": 900},
    # the 2026-11-29..12-08 hole in data/panel_xs (backlog N0e): a few hours of runs, then a read of the files an hour
    {"name": "refill_panel_xs", "at": ":25", "script": "scripts/refill_panel_xs.py", "args": ["--max-seconds", "420"],
     "timeout": 900, "ok_codes": [0, 75]},  # 420 s of new holes, then room for the last call's waits
    # funding_rate on the live data/panel_xs rows, which no committed writer extended after the 2026-11-20 A1 swap:
    # most liquid names first, idle once each file reaches yesterday. Exit 3 is a guard refusing a name's page: the
    # hour's slot closes on it, still a failure in the health check until a clean run. The script exits 3 on every run
    # while a refusal stands, the 00:35 wait for panel_append included: failed_jobs reads the job's last record, and
    # a clean wait would post the refusal as cleared at 01:05 and as new again at 02:05
    {"name": "panel_xs_funding", "at": ":35", "script": "scripts/panel_xs_funding.py", "args": ["--max-seconds", "420"],
     "timeout": 900, "ok_codes": [0, 75], "done_codes": [3], "standing": "ops/panel_xs_funding_refused.json"},
    # every USDT perp from its first day, for studies (2026-12-17): its own call allowances, last of the hour, and not
    # while the 05:30 to 07:00 pulls run. 420 s, then room for the chunk of files in flight. Exit 3 as above: on every
    # run while a name stands refused, so a round that goes on past it, or is idle, does not read as 'cleared'
    {"name": "panel_xs_long", "at": ":45", "script": "scripts/panel_xs_long.py", "args": ["--max-seconds", "420"],
     "timeout": 900, "ok_codes": [0, 75], "done_codes": [3], "not_hours": (5, 6, 7),
     "standing": "ops/panel_xs_long_refused.json"},
    # the paper desk: after the hour's data jobs, so it reads what they stored. An hour it loses to a long job ahead costs
    # nothing, as the next one books the same days; a Tuesday has 24 of them for the list. Exits 2 and 3 stand until a
    # person has acted, so they close the slot: two more tries in the hour would say the same
    {"name": "desk", "at": ":50", "script": "scripts/desk_run.py", "timeout": 900, "ok_codes": [0, 75],
     "done_codes": [2, 3], "standing": "ops/desk_refused.json"},
    {"name": "health", "at": ":05", "script": None},
]
WINDOW_MIN = 120  # a daily job may start from its minute until this many minutes later, same UTC day
MAX_ATTEMPTS = 3
RETRY_GAP_MIN = 5
LOOK_BACK_H = 24  # hours back the health check looks for an hourly job's last record


def hourly(job):
    return job["at"].startswith(":")


def stamp(now):
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def slot_key(job, now):
    if hourly(job):
        return now.strftime("%Y-%m-%dT%H")
    return now.strftime("%Y-%m-%d")


def window(job):
    """A daily job's start window in minutes after midnight UTC: [its minute, its minute + window), cut at midnight."""
    hour, minute = job["at"].split(":")
    start = int(hour) * 60 + int(minute)
    return start, min(start + job.get("window", WINDOW_MIN), 24 * 60)


def due(job, now):
    """Due at its minute, and still due later if that minute was missed.

    An hourly job stays due to the end of its hour. A daily job stays due for
    its window, so a scheduler that was down at 05:37, or a 40-minute snapshot
    ahead of it in the same cycle, pushes the job later instead of to tomorrow.
    The old same-hour rule left 06:45-06:51 jobs one attempt and dropped them
    without a record once an earlier job ran past 07:00. already_ran stops a
    second fire.
    """
    if hourly(job):
        return now.hour not in job.get("not_hours", ()) and now.strftime("%M") >= job["at"][1:]
    start, end = window(job)
    return start <= now.hour * 60 + now.minute < end


def window_passed(job, now):
    return not hourly(job) and now.hour * 60 + now.minute >= window(job)[1]


def record_path(job, now):
    """The results file for this slot.

    An hourly job fires once an hour, so its record is named by the hour.
    One file per day would make the 01:15 run count as the 02:15 run, and the
    board the live flag reads would then sit an hour behind until tomorrow.
    """
    if hourly(job):
        return os.path.join(RESULTS, f"{now.strftime('%Y-%m-%dT%H')}_{job['name']}.json")
    return os.path.join(RESULTS, f"{now.strftime('%Y-%m-%d')}_{job['name']}.json")


def read_record(job, now):
    """This slot's record, or None when it is missing, unreadable or belongs to another slot."""
    rec = load(record_path(job, now))
    if not isinstance(rec, dict) or rec.get("slot") != slot_key(job, now):
        return None
    return rec


def clean(job, result):
    """A run that counts as done: an exit in the job's ok_codes, or the skip while recover runs the same puller
    (ok with no exit). A health record is ok with exit 0."""
    return result.get("ok") is True and result.get("exit") in (*job.get("ok_codes", (0,)), None)


def already_ran(job, now):
    """True once this slot is settled: a clean run, a done code, the attempt cap, or a closed window.

    A script that exits outside its ok_codes, times out or is missing still
    writes a record, and treating that record as done would block the slot on
    one transient failure. Retrying it every minute instead re-ran a failing
    macro_pull 9 times an hour, each with its downloads and a dashboard write,
    and a throttled refresh against the same key. So a slot gets MAX_ATTEMPTS
    tries, and a done code (the refresh's 75, work left for recover's
    catch-up) closes it at once. An hourly job's record is read from its own
    hour, so a clean run at 01:15 does not close 02:15.
    """
    rec = read_record(job, now)
    if rec is None:
        return False
    result = rec.get("result", {})
    return (clean(job, result) or result.get("exit") in job.get("done_codes", ())
            or rec.get("attempts", 1) >= job.get("attempts", MAX_ATTEMPTS) or bool(rec.get("final")))


def too_soon(job, now):
    """True within RETRY_GAP_MIN of this slot's last attempt, so a failing job is not re-fired every minute."""
    rec = read_record(job, now)
    if rec is None:
        return False
    try:
        last = datetime.fromisoformat((rec.get("last_attempt") or rec["ran_at"]).replace("Z", "+00:00"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return now - last < timedelta(minutes=RETRY_GAP_MIN)


def write_json(path, payload):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:  # closed, flushed and synced before the rename: a full disk raises here, not later
        json.dump(payload, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# Files this process could not write (a full disk), by path. load() reads them back from here, so a record that never
# reached the disk still counts its attempt and closes its slot, and the health state still says what the channel was
# told. Without it every failed record write re-ran the job, and re-sent the post, the next minute.
UNWRITTEN = {}


def save(path, payload):
    """write_json, keeping the payload in UNWRITTEN while the disk refuses it. The OSError is raised."""
    try:
        write_json(path, payload)
    except OSError:
        UNWRITTEN[path] = payload
        raise
    UNWRITTEN.pop(path, None)


def load(path):
    """What save() last failed to write at path, else the JSON file there; None when missing or unreadable."""
    if path in UNWRITTEN:
        return UNWRITTEN[path]
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def flush_unwritten():
    """Write what a full disk refused, once there is room, so the files catch up with what this process acted on."""
    for path, payload in list(UNWRITTEN.items()):
        try:
            save(path, payload)
        except OSError:
            continue


def record(job, now, result):
    """Write this slot's record. attempts counts every try in the slot, so already_ran can cap them."""
    prev = read_record(job, now)
    payload = {"job": job["name"], "slot": slot_key(job, now), "ran_at": stamp(now),
               "attempts": (prev.get("attempts", 1) if prev else 0) + 1, "last_attempt": stamp(now),
               "result": result}
    save(record_path(job, now), payload)


def close_window(job, now):
    """Give a daily slot whose window passed without a clean run its final record, once. True when written.

    Without it a job pushed past its window, or never started, left no record,
    and the health check, which reads records, never mentioned it. A file at
    the record's path that is not this slot's record is left alone:
    laevitas_snapshot.py writes its own result under the same name, and a run
    of it outside the scheduler is not ours to replace with 'not run'.

    A job without a record of any earlier day was not here when its window was
    open, so its first closed window is recorded as skipped, not as a failure.
    """
    rec = read_record(job, now)
    if rec is None and os.path.exists(record_path(job, now)):
        return False
    if rec is not None and (rec.get("final") or clean(job, rec.get("result", {}))):
        return False
    start, end = window(job)
    span = f"{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}"
    if rec is None:
        rec = {"job": job["name"], "slot": slot_key(job, now), "ran_at": None, "attempts": 0, "last_attempt": None,
               "result": {"exit": None, "ok": False, "tail": f"not run: window {span} closed without an attempt"}}
        if not glob.glob(os.path.join(RESULTS, f"????-??-??_{job['name']}.json")):
            rec["result"].update(ok=True, skipped="first day")
    tries = rec.get("attempts", 1)
    rec = {**rec, "final": f"window {span} closed " + (f"after {tries} attempt(s) without a clean run" if tries
                                                       else "without an attempt"),
           "closed_at": stamp(now)}
    save(record_path(job, now), rec)
    return True


PULLERS = ("scripts/refresh_coinalyze.py", "scripts/laevitas_refresh.py", "scripts/macro_pull.py")


def recover_running():
    """True while scripts/recover.py holds ops/locks/recover.lock: it runs the same pullers, and two at once double
    the vendor calls and hit the rate limit. The GitHub inbox holds the same lock for the seconds of a fetch or a push,
    with ops/locks/inbox_git.lock around it: that is waited out (a minute at most), since a slot skipped for it would be
    closed as if a recover had pulled."""
    import fcntl
    locks = os.path.join(ROOT, "ops", "locks")

    def taken(name):
        path = os.path.join(locks, name)
        if not os.path.exists(path):
            return False
        with open(path, "a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
        return False

    until = time.monotonic() + 60
    while taken("recover.lock"):
        if not taken("inbox_git.lock"):
            return taken("recover.lock")  # looked at again: the inbox may have let go of both in between
        if time.monotonic() >= until:
            return True
        time.sleep(1)
    return False


# The line in which a script says itself why it stopped. A failure is shown by it: the last characters of the output can be
# the middle of a long reason, or a summary that came after it
REASON = re.compile(r"^(?:REFUSED|DESK-[A-Z]+|FAIL \S+ does not verify:) .*", re.M)


def run_script(script, timeout=600, args=(), ok_codes=(0,)):
    if not os.path.exists(os.path.join(ROOT, script)):
        return {"exit": None, "ok": False, "tail": f"missing script {script}"}
    if script in PULLERS and recover_running():
        # ok with no exit closes the slot (clean): recover runs the same puller, and a second copy after it
        # finishes would only add vendor calls right after its run
        return {"exit": None, "ok": True, "skipped": "recover",
                "tail": "skipped: scripts/recover.py is running the same pullers"}
    try:
        proc = subprocess.run([PY, script, *args], cwd=ROOT, env=ENV, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return {"exit": None, "ok": False, "tail": f"timeout after {timeout}s: {partial[-200:]}"}
    said = {"exit": proc.returncode, "ok": proc.returncode in ok_codes, "tail": (proc.stdout + proc.stderr)[-300:]}
    reason = None if said["ok"] else REASON.search(proc.stdout)
    return {**said, "reason": reason[0][:300]} if reason else said


STANDING_SHOWN = 10  # refused names with a line of their own; past it one more line counts the rest


def name_lines(job, field, word):
    """[line] for the names in the JSON file job[field] names, {name: {"why", "since"}}, the oldest first."""
    names = load(os.path.join(ROOT, job[field])) if job.get(field) else None
    rows = sorted((str(v.get("since")), name, str(v.get("why"))) for name, v in names.items()
                  if isinstance(v, dict)) if isinstance(names, dict) else []
    return [f"{job['name']}: {name} {word} since {since}: {why[:120]}" for since, name, why in rows]


def standing_lines(job):
    """One line per name in the job's standing file, the oldest first, so a name refused later is a new line after them.

    One key for the whole job hid a second refusal while the first stood, and the post never said which name."""
    lines = name_lines(job, "standing", "refused")
    if len(lines) > STANDING_SHOWN:
        more = f"{job['name']}: more names refused: {len(lines) - STANDING_SHOWN}, see {job['standing']}"
        lines = lines[:STANDING_SHOWN] + [more]
    return lines


def owner_notices():
    """One line per name a clean run left for the owner to decide on. All of them: they are sorted by a date that says
    nothing about when the name came up, so a cut could hide the new one."""
    return [line for job in JOBS for line in name_lines(job, "notices", "relisted")]


def study_lines(job, result):
    """What stands in the way of the LS2 study, from the key it writes, in one line: gates that failed, or a long store
    that is complete and that its check refuses. The exit code alone would not say the second (75, as on every night before),
    and would change with the first whenever the store is being rebuilt. And a score that waits although the gates passed:
    the store was fit for them the night before, and the key does not say that it no longer is. Nothing else is a problem."""
    page = load(os.path.join(ROOT, job["page"])) if job.get("page") else None
    page = page if isinstance(page, dict) else {}
    what = {"gates_failed": "gates failed", "data": "store refused"}.get(page.get("stage"))
    bad = [f"{one.get('name')}: {one.get('detail')}" for one in page.get("gates") or []
           if isinstance(one, dict) and one.get("ok") is False]
    if page.get("stage") == "gates_passed" and result.get("exit") == 75 and "another run holds" not in str(result.get("tail")):
        what, bad = "score waits", [str(result["tail"]).rpartition(": waiting: ")[2].strip()]
    return [f"{job['name']}: {what}: {'; '.join(bad)[:200]}"] if what and bad else []


def last_hourly(job, now):
    """An hourly job's record of the previous hour, or of the last hour before it that has one.

    An hour without a record is one the job left out (not_hours) or that a long job ahead of it took, not a clean run:
    read as one, a failure that went on was posted as cleared and, hours later, as new."""
    records = (read_record(job, now - timedelta(hours=back)) for back in range(1, LOOK_BACK_H + 1))
    return next((rec for rec in records if rec is not None), None)


def failed_jobs(now):
    """Jobs whose latest settled slot did not finish cleanly, one line each, or one per name of standing_lines when
    the run closed on a done code; any other failure of that job has its own line beside them.

    A daily job is read from its latest record (today's, else yesterday's
    before today's first attempt) and stays reported until a clean run
    replaces it, so a failure is one standing line instead of one that
    appeared at 07:05 and was gone at 08:05. An hourly job is read from the
    previous hour: at :05 the current hour's :15 record does not exist yet, so
    reading it hid every intraday_backfill failure. An hour that had no slot is
    passed over (last_hourly). Each line starts with the job name, which
    problem_key turns into '<job>: failed'. What stands in the LS2 study's own
    key is a line besides (study_lines), and its exit 1 for it no second one.
    """
    out = []
    for job in JOBS:
        if job["script"] is None:
            continue
        if hourly(job):
            rec = last_hourly(job, now)
        else:
            rec = read_record(job, now) or read_record(job, now - timedelta(days=1))
        if rec is None:
            continue
        result = rec.get("result", {})
        stuck = study_lines(job, result)
        out.extend(stuck)
        if clean(job, result) or (stuck and result.get("exit") == 1 and "SUMMARY ls2" in str(result.get("tail"))):
            continue
        standing = standing_lines(job)
        if not standing or result.get("exit") not in job.get("done_codes", ()):
            how = rec.get("final") or f"{rec.get('attempts', 1)} attempt(s)"
            why = str(result.get("reason") or "")[:200] or str(result.get("tail", ""))[-120:]
            out.append(f"{job['name']}: exit {result.get('exit')}, {how}: {why}")
        out.extend(standing)
    return out


def sweep_status():
    """Mirror the shared counter into the status line, so both cite one file.

    The sweep appends its name count and hourly rate to the same line. Replacing
    the whole line drops both, and the rate the clause reads then disappears
    between sweep cycles. Keep the suffix the sweep wrote.
    """
    if not os.path.exists(COUNTER):
        return {"wrote": False}
    payload = json.load(open(COUNTER))
    base = status_text(payload)
    suffix = ""
    if os.path.exists(STATUS):
        current = open(STATUS).read().strip()
        cuts = [current.find(marker) for marker in (", names ", ", cells per hour ")]
        cuts = [at for at in cuts if at != -1]
        if cuts:
            suffix = current[min(cuts):]
    line = base + suffix + "\n"
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATUS)
    return {"wrote": True, "line": line.strip()}


GUARDED_DIRS = ("data/panel_xs", "data/panel_xs_laevitas")
UNIVERSE = os.path.join(ROOT, "data", "universe.csv")


def universe_problems(path=None):
    """One line when data/universe.csv lists an (exchange, symbol) pair more than once, naming up to five.

    build_universe_csv.py writes one row per span row and checks nothing, and readers that go row by row would count
    or fetch such a name twice. They now take each name once; this line says the file itself needs a look.
    """
    import csv
    from collections import Counter
    try:
        with open(path or UNIVERSE, newline="") as handle:
            counts = Counter((row.get("exchange") or "", row.get("symbol") or "") for row in csv.DictReader(handle))
    except OSError:
        return []
    repeated = [(pair, n) for pair, n in counts.items() if n > 1]
    if not repeated:
        return []
    named = ", ".join(f"{exchange} {symbol} x{n}" for (exchange, symbol), n in repeated[:5])
    more = f" and {len(repeated) - 5} more" if len(repeated) > 5 else ""
    return [f"data/universe.csv lists {len(repeated)} (exchange, symbol) pair(s) more than once: {named}{more}"]


def guard_problems():
    """Done items without a passing done_check, data that vanished, a universe name listed twice, claims abused, a
    drifted skill."""
    out = []
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import done_check
        out.extend(done_check.audit())
    except Exception as exc:  # noqa: BLE001
        out.append(f"done_check audit failed: {exc}")
    try:
        import data_guard
        for rel in GUARDED_DIRS:
            if os.path.isdir(os.path.join(ROOT, rel)):
                out.extend(data_guard.check(rel))
        out.extend("data loss recorded: " + line for line in data_guard.recent_losses())
    except Exception as exc:  # noqa: BLE001
        out.append(f"data_guard check failed: {exc}")
    try:
        out.extend(universe_problems())
    except Exception as exc:  # noqa: BLE001
        out.append(f"universe duplicate check failed: {exc}")
    try:
        import claim
        out.extend(f"claim {c['item']} by {c['owner']} expired {c['age_hours']}h ago without release"
                   + (" (corrupt file)" if c.get("corrupt") else "") for c in claim.status() if c.get("expired"))
        out.extend("claim abuse: " + line for line in claim.recent_events())
    except Exception as exc:  # noqa: BLE001
        out.append(f"claim status failed: {exc}")
    try:
        import hashlib
        skill = os.path.join(ROOT, "skills", "diligence", "SKILL.md")
        pin = open(os.path.join(ROOT, "skills", "diligence", "SHA256")).read().split()[0]
        committed = hashlib.sha256(open(skill, "rb").read()).hexdigest()
        if committed != pin:
            out.append("skills/diligence/SKILL.md differs from its pinned SHA256")
        installed = os.path.join(os.environ.get("HERMES_SKILLS_DIR", os.path.expanduser("~/.hermes/skills")),
                                 "research", "diligence", "SKILL.md")
        if not os.path.exists(installed):
            out.append("diligence skill is not installed for this user; run skills/diligence/install.sh")
        elif hashlib.sha256(open(installed, "rb").read()).hexdigest() != committed:
            out.append("installed diligence skill differs from skills/diligence/SKILL.md; re-run install.sh")
    except OSError:
        out.append("skills/diligence/SHA256 or SKILL.md is missing")
    try:
        dlog = os.path.join(ROOT, "ops", "daemons.log")
        cutoff = time.time() - 24 * 3600
        for line in open(dlog):
            stamp = line[:20].strip()
            try:
                when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if when >= cutoff and line[20:].startswith(("ENABLE", "DISABLE")):
                out.append("daemon flag changed: " + line.strip())
    except OSError:
        pass
    return out


def health(now):
    """Read heartbeats, the hosted file and the diligence guards. Return the problems, or nothing."""
    problems = []
    problems.extend(guard_problems())
    heartbeats = {
        "supervisor": (os.path.join(ROOT, "ops", "supervisor_heartbeat"), 300),
        "live": (os.path.join(ROOT, "ops", "live_heartbeat"), 900),
    }
    problems.extend(failed_jobs(now))
    problems.extend(owner_notices())
    for name, (path, limit) in heartbeats.items():
        try:
            data = json.loads(open(path).read())
            age = int(time.time()) - int(data.get("ts_epoch", 0))
            if age > limit:
                problems.append(f"{name} heartbeat {age}s old")
        except (OSError, json.JSONDecodeError, TypeError):
            problems.append(f"{name} heartbeat unreadable")
    try:
        url = "https://raw.githubusercontent.com/luke815/Hermes-Dashboard-1/live/live.json?t=" + str(int(time.time()))
        with urllib.request.urlopen(url, timeout=30) as resp:
            live = json.loads(resp.read())
        as_of = datetime.fromisoformat(live["as_of"].replace("Z", "+00:00"))
        lag = (now - as_of).total_seconds()
        if lag > 900:
            problems.append(f"hosted live.json {int(lag / 60)} min behind")
    except (OSError, KeyError, json.JSONDecodeError, ValueError) as exc:
        problems.append(f"hosted live.json unreadable: {exc}")
    return {"problems": problems}


# The parts of a problem line that change from hour to hour while the problem stays the same. Counts in the audit
# and data_guard lines are kept, so '1 files shrank' becoming '3 files shrank' is a new problem.
VOLATILE = (
    (re.compile(r"^data loss recorded: \S+ "), "data loss recorded: "),
    (re.compile(r"heartbeat \d+s old"), "heartbeat stale"),
    (re.compile(r"\d+ min behind"), "behind"),
    (re.compile(r"expired [\d.]+h ago"), "expired"),
    (re.compile(r"^hosted live\.json unreadable: .*", re.S), "hosted live.json unreadable"),
)
DAILY_AT = "07:05"  # the first health run at or after this minute posts the standing list, once a UTC day
MAX_POST = 4000  # Telegram refuses a message over 4096 characters


def problem_key(line):
    """The stable part of a problem line: what decides whether it is new, standing or cleared."""
    for job in JOBS:
        if job["script"] is not None and line.startswith(job["name"] + ": "):
            named = re.match(r"(\S+|more names) (refused|relisted)(?= since |: )", line[len(job["name"]) + 2:])
            kept = named and job.get("standing" if named[2] == "refused" else "notices")
            if job.get("page") and not kept:
                named = kept = re.match(r"(gates failed|store refused|score waits)(?=: )", line[len(job["name"]) + 2:])
            return f"{job['name']}: {named[0] if kept else 'failed'}"
    for pattern, repl in VOLATILE:
        line = pattern.sub(repl, line)
    return line


def post_on_change(problems, now):
    """Post when the set of problems changes, and the standing list once a day.

    Comparing the full joined text made any heartbeat age, live.json lag or
    claim age a change, and unchanged text went out again every 6 hours, so
    the same standing list reached the channel several times a day and
    trained the reader to skip it. Lines are compared by problem_key instead.
    A new key posts at once ('health new: <new lines> (+N standing)'), a key
    that went away posts 'health cleared: <key>', and otherwise the standing
    list goes out once a day at the first run at or after 07:05 UTC. A list
    already posted in full as new within 24h is not repeated by the reminder.
    ops/health_last.json holds what the channel was last told and is rewritten
    only once the channel was told, so a post that failed is retried next hour.
    post() raising is recorded in the result, never raised: the slot closes.
    """
    lines = {}
    for line in problems:
        lines.setdefault(problem_key(line), line)
    keys = list(lines)
    path = os.path.join(ROOT, "ops", "health_last.json")
    state = load(path)
    if not isinstance(state, dict):
        state = {}
    known = state.get("keys") if isinstance(state.get("keys"), list) else []  # the old digest file has none
    new = [k for k in keys if k not in known]
    gone = [k for k in known if k not in lines]
    today, ts = now.strftime("%Y-%m-%d"), now.timestamp()
    parts, kinds = [], []
    if new:
        rest = len(keys) - len(new)
        parts.append("health new: " + "; ".join(lines[k] for k in new) + (f" (+{rest} standing)" if rest else ""))
        kinds.append("new")
    if gone:
        parts.append("health cleared: " + "; ".join(gone) + (f" ({len(keys)} standing)" if keys and not new else ""))
        kinds.append("cleared")
    full_now = bool(new) and len(new) == len(keys)  # this post carries the whole list
    told_in_full = (state.get("full_keys") == sorted(keys) and ts - float(state.get("full_ts") or 0) < 24 * 3600)
    daily_due = bool(keys) and state.get("daily_date") != today and now.strftime("%H:%M") >= DAILY_AT
    if daily_due and not told_in_full and not full_now:
        parts.append(f"health daily: {len(keys)} standing: " + "; ".join(lines.values()))
        kinds.append("daily")
    update = {"keys": sorted(keys)}
    if daily_due:
        update["daily_date"] = today
    if full_now:
        update.update(full_keys=sorted(keys), full_ts=ts)
    if not parts:
        result = {"posted": False, "reason": "unchanged" if keys else "no problems"}
        if daily_due:
            result["reason"] = "standing list posted in full within 24h"
    else:
        text = "\n".join(parts)
        if len(text) > MAX_POST:
            text = text[:MAX_POST - 4] + " ..."
        try:
            result = dict(post(text))
        except Exception as exc:  # noqa: BLE001
            result = {"posted": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        result["kind"] = "+".join(kinds)
        if not result.get("posted"):
            return result
        update.update(ts=ts, text=text[:2000])
    if all(state.get(k) == v for k, v in update.items()):
        return result
    new_state = {**{k: v for k, v in state.items() if k != "digest"}, **update}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(path, new_state)
    except OSError as exc:
        UNWRITTEN[path] = new_state  # save() keeps it too; makedirs failing does not reach save()
        result["state_error"] = str(exc)[:200]
    return result


def post(text):
    env = dict(line.split("=", 1) for line in open("/opt/data/.env") if "=" in line)
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip().strip('"')
    if not token:
        return {"posted": False, "reason": "no token"}
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": "-1004361758177", "text": text}).encode()
    try:
        with urllib.request.urlopen(url, data=data, timeout=30) as resp:
            return {"posted": resp.status == 200}
    except Exception as exc:  # noqa: BLE001
        # the URL carries the token and callers record the message, so it leaves here without it
        raise RuntimeError(f"{type(exc).__name__}: {str(exc).replace(token, '<token>')}") from None


def run_due(now):
    """One pass over JOBS at minute `now`: close the daily windows that passed, run what is due.

    A record that cannot be written raises here, as before, so the cycle error
    is logged; UNWRITTEN keeps it, so the next minute neither re-runs the job
    nor posts again.
    """
    flush_unwritten()
    ran, closed = [], []
    for job in JOBS:
        if job["script"] is not None and window_passed(job, now):
            if close_window(job, now):
                closed.append(job["name"])
            continue
        if not due(job, now) or already_ran(job, now) or too_soon(job, now):
            continue
        if job["name"] == "health":
            result = health(now)
            # The health check is a report, not a script: it has run cleanly whenever it
            # returned. Without ok/exit, already_ran() treated every health slot as failed
            # and re-fired it every minute (2026-11-19: the same post 20 times an hour).
            result["ok"], result["exit"] = True, 0
            # Called with an empty list too: that is how a cleared problem is posted. Whatever it raises (a
            # hand-edited state file) is recorded, so the slot closes instead of re-running the audit every minute.
            try:
                result["post"] = post_on_change(result["problems"], now)
            except Exception as exc:  # noqa: BLE001
                result["post"] = {"posted": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
            # The stall line is the health check's record that it ran. The
            # hourly job reads the results file and does not run the script, so
            # the line is written here, where the slot actually fires.
            try:
                import hourly_health
                result["stall"] = hourly_health.stall_check()[:60]
            except Exception as exc:  # noqa: BLE001
                result["stall_error"] = str(exc)
        else:
            result = run_script(job["script"], job.get("timeout", 600), job.get("args", ()),
                                job.get("ok_codes", (0,)))
        record(job, now, result)
        ran.append(job["name"])
    out = {"ran": ran, "minute": now.strftime("%H:%M")}
    if closed:
        out["closed"] = closed
    return out


def cycle(ctx):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    sweep_status()
    return run_due(now)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from daemon_base import run_loop
    run_loop("scheduler", interval_sec=60, cycle=cycle, align=False)

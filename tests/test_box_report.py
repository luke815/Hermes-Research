"""scripts/box_report.py: the one read-only command the box agent runs and posts (2026-12-10).

It must exit 0 and print every section; keep going past a section that fails; never print a key, not even part of
one; change nothing in the tree it reads (no file, no bytecode cache, no git index refresh); and keep every line
within 300 characters and the whole report within 480 lines (400 before the box section, 2026-12-17; 440 before it
read the boot record and Hermes's logs).
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "box_report.py"
SECRETS = {
    "COINALYZE_API_KEY": "czFAKE0123456789abcdef",
    "LAEVITAS_API_KEY": "lvFAKE9876543210fedcba",
    "GITHUB_TOKEN": "ghp_FAKEtoken1234567890ABCDEFGH",
    "TELEGRAM_BOT_TOKEN": "123456789:AAFAKEtelegramTOKEN_abcdefghij",
}
CONFIG_SECRET = "cfgFAKEsecret_5551234"
# secrets the .env and config.yaml hold in shapes a plain 'name: value' reading misses: a key pasted on a line of its
# own, an inline comment after a value, a flow mapping and a flag's argument in an MCP server's args
STRAY_KEY = "STRAYpastedKEY0123456789abcdef"
INLINE_KEY = "orFAKEinline98765"
FLOW_KEY, ARG_KEY = "lvHDRsecret_88888", "lvFLOWsecret_77777"
DAY = 86400
# A Fly Machine's environment: the platform variables the box section prints by name, the private address it prints
# only as a hash (net6pn), and an API token it must never read
FLY_ENV = {"FLY_APP_NAME": "hermes-luke", "FLY_MACHINE_ID": "83d1e6df706928", "FLY_REGION": "fra",
           "FLY_MACHINE_VERSION": "01JFAKEVERSION0000000000001", "FLY_PRIVATE_IP": "fdaa:0:1:a7b:1::2",
           "FLY_API_TOKEN": "FlyV1 fm2_FAKEflyTOKEN0123456789abcdef"}


def load():
    spec = importlib.util.spec_from_file_location("box_report_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def put_json(path: Path, obj) -> None:
    write(path, json.dumps(obj))


def snapshot(base: Path) -> dict:
    """Every path under base with its type, size and mtime: any write, new file or cache shows up as a difference."""
    out = {".": os.lstat(base).st_mtime_ns}
    for dirpath, dirnames, filenames in os.walk(base):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            out[os.path.relpath(full, base)] = (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns)
    return out


def build_tree(base: Path) -> dict:
    """A small box: /opt/data with .env and config.yaml, the repo under workspace/, a Hermes cron store, a /tmp."""
    data_root = base / "opt_data"
    root = data_root / "workspace" / "regime-tester"
    home, tmp = base / "home", base / "tmp"
    for d in (home, tmp):
        d.mkdir(parents=True)
    now = int(time.time())
    today = now - now % DAY
    d1, d2, d3 = today - DAY, today - 2 * DAY, today - 3 * DAY
    iso_today = datetime.fromtimestamp(today, timezone.utc).date().isoformat()

    write(data_root / ".env", "".join(f"{k}={v}\n" for k, v in SECRETS.items()) + "HERMES_HOME=/opt/data\n"
          + f"{STRAY_KEY}==\nOPENROUTER_API_KEY={INLINE_KEY} # from the vendor portal\n")
    write(data_root / "config.yaml", f"mcp:\n  coinalyze:\n    coinalyze_api_key: {CONFIG_SECRET}\n  laevitas:\n    url: x\n"
          f'  laevitas_mcp: {{command: npx, args: ["--api-key", "{ARG_KEY}"], headers: {{apikey: "{FLOW_KEY}"}}}}\n')

    # Coinalyze: SOL behind the newest bar, BTC twice in funding, ETH funding empty, one non-midnight bar
    symbols = {"BTC": "BTCUSDT_PERP.A", "ETH": "ETHUSDT_PERP.A", "SOL": "SOLUSDT_PERP.A"}
    put_json(root / "data" / "raw" / "coinalyze_ohlcv-history.json", {"symbols": symbols, "data": [
        {"symbol": "BTCUSDT_PERP.A", "history": [{"t": t, "c": 1.0} for t in (d3, d2, d1)]},
        {"symbol": "ETHUSDT_PERP.A", "history": [{"t": t, "c": 1.0} for t in (d3, d1)]},
        {"symbol": "SOLUSDT_PERP.A", "history": [{"t": t, "c": 1.0} for t in (d3, d2)]}]})
    put_json(root / "data" / "raw" / "coinalyze_funding-rate-history.json", {"symbols": symbols, "data": [
        {"symbol": "BTCUSDT_PERP.A", "history": [{"t": d3, "c": 0.01}, {"t": d2 + 3600, "c": 0.01}]},
        {"symbol": "BTCUSDT_PERP.A", "history": [{"t": d3, "c": 0.01}]},
        {"symbol": "ETHUSDT_PERP.A", "history": []}]})

    # panel: basis blank on the last three rows
    rows = ["date,btc_price,btc_funding,basis_btc"]
    for i in range(16, 0, -1):
        dt = datetime.fromtimestamp(today - i * DAY, timezone.utc).date().isoformat()
        rows.append(f"{dt},100.0,0.01,{'' if i <= 3 else '5.0'}")
    write(root / "data" / "panel.csv", "\n".join(rows) + "\n")

    # Laevitas: a basis file, and the atm_iv stems that overlap on two days
    put_json(root / "data" / "raw" / "basis_btc_g.json", [{"date": (d3 - DAY) * 1000, "deribit": 5.0, "okx": 6.0}])
    put_json(root / "data" / "raw" / "atmiv_btc_2.json",
             [{"date": t * 1000, "7": 40.0, "30": 42.0, "90": 45.0} for t in (d3 - DAY, d3, d2)])
    put_json(root / "data" / "raw" / "atm_iv_btc_gap.json",
             [{"date": t * 1000, "7": 41.0, "30": 43.0, "90": 46.0, "180": 47.0} for t in (d3, d2, d1)])
    # rate_budget's state: the old per-name stamps, and the new cost-weighted Coinalyze window and cooldown (C2)
    put_json(root / "data" / "rate_bucket.json", {"shared": [now - 10, now - 100], "coinalyze_w": [[now - 5, 18]],
                                                   "cooldown": {"coinalyze": now + 50}})
    put_json(root / "ops" / "coinalyze_status.json", {"ts": "2026-12-10T05:49:00Z", "ts_epoch": now, "status": "behind",
             "behind": {"funding-rate-history": "2026-12-07"}, "retry_after_epoch": now + 61,
             "endpoints": {"funding-rate-history": {"last_day": "2026-12-07", "live": 20, "dead": 0, "series": 20}}})
    write(root / "data" / "raw" / "coinalyze_long-short-ratio-history.json", '{"symbols": {"BTC": ')  # truncated
    put_json(root / "reports" / "heat_data.json", {"dates": ["2026-11-27", "2026-11-28"]})
    write(root / "dashboard" / "data.json", '{"series": {"date": ["2026-12-06", "2026-')  # truncated, like 2026-11-29

    # data_guard: the manifest remembers a bigger CAKEUSDT than the file now holds
    cake = root / "data" / "panel_xs" / "binance_CAKEUSDT.csv"
    write(cake, "date,close,high,low\n2026-12-01,2.0,,\n2026-12-02,2.1,2.2,2.0\n")
    put_json(root / "ops" / "manifests" / "data__panel_xs.json", {
        "dir": "data/panel_xs", "taken_at": "2026-12-01T00:00:00Z", "files": 1, "note": "N0: first",
        "entries": {"binance_CAKEUSDT.csv": {"bytes": 999, "mtime": 1, "sha256": "ab" * 32}}})
    write(root / "ops" / "manifests" / "changes.jsonl",
          json.dumps({"op": "record_write", "rel": "data/panel_xs", "token": SECRETS["GITHUB_TOKEN"]}) + "\n")
    write(root / "data" / "universe.csv", "symbol,exchange,delisted\nCAKEUSDT,binance,0\nSOLUSDT,binance,0\n")
    write(root / "ops" / "logs" / "high_low.log", f"{iso_today}T01:00:00Z high_low: binance_CAKEUSDT.csv filled 0\n")

    # recover, jobs, health, daemons: a key leaks into a log line, a tail and a cron prompt; none may reach the output
    write(root / "ops" / "logs" / "recover.log", "\n".join([
        f"== recover --refresh start {iso_today}T05:30:00Z by daily-refresh",
        f"recover refresh {iso_today}T05:30:01Z with /opt/hermes/.venv/bin/python3",
        f"FAIL coinalyze         exit 75: GET https://api.coinalyze.net/v1/x?api_key={SECRETS['COINALYZE_API_KEY']}",
        f"OK   laevitas         key {SECRETS['LAEVITAS_API_KEY']} used",
        "SUMMARY recover refresh: panel_end=2026-12-07 fresh=False pushed=True failed=['coinalyze']"]) + "\n")
    write(root / "ops" / "health.log", "".join(  # hourly routine lines, one restart, one catch-up
        f"{iso_today}T0{h}:05:01Z ensure_supervisor supervise: checked 14, started [], skipped disabled []\n"
        for h in range(6)) + f"{iso_today}T06:05:02Z ensure_supervisor supervise: checked 14, started ['scheduler'], "
        f"skipped disabled []\n{iso_today}T06:05:03Z catch_up (age 3d) started recover --refresh in the background\n"
        # since 2026-12-17 the line names the dead first; a routine one is still not news
        f"{iso_today}T06:40:01Z ensure_supervisor supervise: checked 14, dead [], started [], "
        f"skipped disabled ['sweep_xs']\n")
    write(root / "ops" / "daemons.log", f"{iso_today}T06:00:00Z DISABLE sweep_xs: N1 retired, off for good\n"
          f"{iso_today}T06:39:58Z BOOT boot_id=b-2 btime={iso_today}T06:39:00Z up_since={iso_today}T06:39:00Z "
          f"uptime=58s previous=b-1 previous_last_seen={iso_today}T06:35:00Z by=cron-supervise\n"
          f"{iso_today}T06:39:59Z START scheduler pid=612 version=abc1234 by=cron-supervise\n"
          f"{iso_today}T06:41:00Z PIDFILE liq_history 612 -> 604 by=recover.py\n")
    put_json(root / "ops" / "boot.json", {"boot_id": "b-2", "up_since": f"{iso_today}T06:39:00Z"})
    # Hermes's own logs (the box's /opt/data/logs): the minutes before the 06:39 boot hold a key and the gateway's end
    logs = data_root / "logs"
    write(logs / "agent.log", f"{iso_today} 06:20:00,001 INFO gateway: tick\n"
          f"{iso_today} 06:31:10,500 INFO gateway: telegram poll ok token={SECRETS['TELEGRAM_BOT_TOKEN']}\n"
          f"{iso_today} 06:38:40,000 WARNING gateway: received SIGTERM, shutting down\n"
          f"{iso_today} 06:39:30,000 INFO gateway: started\n")
    write(logs / "errors.log", f"{iso_today} 06:38:41,000 ERROR plugin x: MemoryError\nTraceback (most recent call last):\n"
          f"  File \"x.py\", line 1\n{iso_today} 07:00:00,000 ERROR later\n")
    write(logs / "container-boot.log", "".join(f"boot step {i}\n" for i in range(8)))
    put_json(base / "etc_hermes" / "image-provenance.json", {"deployment_kind": "image", "image": "nousresearch/hermes-agent",
             "manager": "docker", "revision": "0123456789abcdef0123", "schema": 1, "version": "1.0.6",
             "notes": "x" * 500, "build_secret": SECRETS["GITHUB_TOKEN"]})
    put_json(root / "results" / f"{iso_today}_daily_refresh.json", {"job": "daily_refresh", "slot": iso_today,
             "ran_at": f"{iso_today}T05:30:00Z", "result": {"exit": 0, "ok": True, "tail": (
                 f"funding-rate-history: {d2} -> {d1} (20 symbols)\nstopped: 429 with key {SECRETS['COINALYZE_API_KEY']}")}})
    put_json(root / "results" / f"{iso_today}_macro_pull.json", {"ran_at": f"{iso_today}T06:59:00Z", "attempts": 3,
             "result": {"exit": 1, "ok": False, "tail": "macro_pull: no manifest; run data_guard.py snapshot macro_pull first"}})
    # laevitas_snapshot.py writes its own stamped result under the scheduler record's name
    put_json(root / "results" / f"{iso_today}_laevitas_snapshot.json", {"rows": 12, "provenance": {"script": "x"}})
    for hour, problems in (("05", ["supervisor heartbeat 400s old", "N1: marked Done"]),
                           ("06", ["supervisor heartbeat 460s old", "N1: marked Done"])):
        post = {"posted": True, "kind": "new"} if hour == "05" else {"posted": False, "reason": "unchanged"}
        put_json(root / "results" / f"{iso_today}T{hour}_health.json",
                 {"result": {"problems": problems, "post": post, "ok": True, "exit": 0}})
    write(root / "ops" / "logs" / "scheduler.log", "".join(
        f'{iso_today}T06:5{m}:00Z scheduler: cycle {m} ok in 3.0s {{"ran": ["macro_pull"], "minute": "06:5{m}"}}\n'
        for m in (1, 2)) + f"{iso_today}T07:05:00Z scheduler: cycle error OSError: telegram\n")
    put_json(root / "ops" / "daemons.json", {"scheduler": {"cmd": ["python3", "scripts/scheduler.py"]}})
    write(root / "ops" / "pids" / "scheduler.pid", "999999\n")
    put_json(root / "ops" / "scheduler_heartbeat", {"ts_epoch": now - 30, "phase": "idle", "cycles": 7})
    write(root / "ops" / "logs" / "panel_append.log", f"panel_append: token={SECRETS['TELEGRAM_BOT_TOKEN']}\n"
          f"panel_append: bare {STRAY_KEY} {INLINE_KEY} {ARG_KEY} {FLOW_KEY}\n")
    write(root / "ops" / "python_path", sys.executable + "\n")
    write(root / "ops" / "cron" / "regime-hourly.md", "cd /opt/data/workspace/regime-tester. Then run exactly this.\n")
    put_json(data_root / "cron" / "jobs.json", {"jobs": [{"id": "a1", "name": "regime-hourly", "schedule": "5 * * * *",
              "enabled": True, "prompt": f"$(cat ops/python_path) scripts/hourly_health.py, then rebuild_dashboard.py "
                                         f"COINALYZE_API_KEY={SECRETS['COINALYZE_API_KEY']}"}]})

    # the audit and provenance sections load the repo's own modules from ROOT: they must not leave bytecode behind
    for relpath in ("scripts/claim.py", "scripts/done_check.py", "regime_tester/__init__.py",
                    "regime_tester/results_io.py"):
        (root / relpath).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / relpath, root / relpath)
    write(root / "research" / "backlog.md", "- N1. Stop the sweep. Done 2026-11-26: done_check not run.\n")
    put_json(root / "results" / "sweeps" / "counter.json", {"cells": 1})

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
    subprocess.run(git + ["init", "-q"], cwd=root, check=True)
    subprocess.run(git + ["add", "-A"], cwd=root, check=True)
    subprocess.run(git + ["commit", "-q", "-m", "fixture"], cwd=root, check=True)
    write(root / "scripts" / "hand_pull.py", f"URL = 'https://api.coinalyze.net/v1'\nKEY = '{SECRETS['COINALYZE_API_KEY']}'\n")
    write(tmp / "pull_20261208.py", "import urllib.request\nurllib.request.urlopen('https://api.coinalyze.net/v1/x')\n")
    os.utime(cake, (now - 100, now - 100))
    return {"data_root": data_root, "root": root, "home": home, "tmp": tmp}


class ReportOnAFakeBox(unittest.TestCase):
    """One run of the script, as the box agent runs it, over a fake tree; every test reads that run."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.paths = build_tree(cls.base)
        time.sleep(0.05)  # a write by the report would land on a later mtime than the fixture's
        cls.before = snapshot(cls.base)
        # No PYTHONDONTWRITEBYTECODE: the box agent does not set it, so the report itself must keep the repo modules it
        # loads (claim.py, done_check.py, results_io.py) from being compiled to bytecode. Every cache goes to a
        # prefix outside the tree, where the interpreter's own startup modules may land (macOS's system python
        # would otherwise put them under the fake HOME) and nothing from the fake box may.
        cls.pycache = tempfile.TemporaryDirectory()
        env = {k: v for k, v in os.environ.items()
               if k not in ("HERMES_PY", "HERMES_ENV", "PYTHONDONTWRITEBYTECODE") and k not in SECRETS}
        env.update(HERMES_ROOT=str(cls.paths["root"]), HERMES_DATA_ROOT=str(cls.paths["data_root"]),
                   HERMES_SCAN_TMP=str(cls.paths["tmp"]), HERMES_VENV=str(cls.base / "no_venv"),
                   HOME=str(cls.paths["home"]), HERMES_REPORT_PYTHONS=sys.executable,
                   PYTHONPYCACHEPREFIX=cls.pycache.name,
                   HERMES_IMAGE_PROVENANCE=str(cls.base / "etc_hermes" / "image-provenance.json"), **FLY_ENV)
        cls.proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(cls.base), env=env, capture_output=True,
                                  text=True, timeout=600)
        cls.after = snapshot(cls.base)
        cls.out = cls.proc.stdout
        cls.lines = cls.out.splitlines()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()
        cls.pycache.cleanup()

    def section(self, name):
        start = self.lines.index(f"== {name}")
        end = next((i for i in range(start + 1, len(self.lines)) if self.lines[i].startswith("== ")), len(self.lines))
        return "\n".join(self.lines[start + 1:end])

    def test_exits_zero_and_prints_every_section(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr[-2000:])
        for name, *_ in load().SECTIONS:
            self.assertIn(f"== {name}", self.lines)

    def test_no_key_or_token_reaches_the_output(self):
        text = self.proc.stdout + self.proc.stderr
        for value in list(SECRETS.values()) + [CONFIG_SECRET, STRAY_KEY, INLINE_KEY, FLOW_KEY, ARG_KEY,
                                               FLY_ENV["FLY_API_TOKEN"], FLY_ENV["FLY_PRIVATE_IP"]]:
            self.assertNotIn(value, text)
            self.assertNotIn(value[:12], text)  # not even a cut-off part of one
        self.assertIn("COINALYZE_API_KEY in", self.section("keys"))
        self.assertIn("present", self.section("keys"))
        self.assertIn("coinalyze_api_key", self.section("keys"))  # the config name is shown, its value is not
        self.assertIn("OPENROUTER_API_KEY", self.section("keys"))
        self.assertIn("1 lines that are not NAME=value (not shown)", self.section("keys"))
        self.assertIn("panel_append: bare *** *** *** ***", self.section("daemons"))  # the line itself is still shown

    def test_nothing_in_the_tree_changed(self):
        added = sorted(set(self.after) - set(self.before))
        removed = sorted(set(self.before) - set(self.after))
        changed = sorted(k for k in set(self.before) & set(self.after) if self.before[k] != self.after[k])
        self.assertEqual((added, removed, changed), ([], [], []))
        compiled = [str(p) for p in Path(self.pycache.name).rglob("*.pyc") if self.base.name in p.parts]
        self.assertEqual(compiled, [])  # no module of the fake box was compiled, wherever the cache would go

    def test_line_and_total_caps(self):
        self.assertLessEqual(len(self.lines), 480)
        self.assertEqual([ln for ln in self.lines if len(ln) > 300], [])

    def test_a_failing_section_does_not_stop_the_next(self):
        self.assertIn("section dashboard failed: JSONDecodeError", self.section("dashboard"))  # truncated data.json
        self.assertIn("by daily-refresh", self.section("recover"))
        self.assertIn("reports/heat_data.json last 2026-11-28 n 2", self.section("heat"))

    def test_a_corrupt_file_is_one_line_and_the_section_goes_on(self):
        cz = self.section("coinalyze")
        self.assertIn("coinalyze_long-short-ratio-history.json: unreadable (JSONDecodeError", cz)
        self.assertIn("coinalyze_ohlcv-history.json 0.0MB", cz)  # sorted after the corrupt one, still reported

    def test_coinalyze_composition_and_lag(self):
        cz = self.section("coinalyze")
        self.assertIn("dupes ['BTCUSDT_PERP.A']", cz)
        self.assertIn("non_midnight 1", cz)
        self.assertIn("empty 1 ['ETH']", cz)
        self.assertIn("SOL", cz)  # behind the newest ohlcv bar
        self.assertIn("interior day gaps 1 series {'ETH': 1}", cz)
        self.assertIn("gate {'BTC': '", cz)
        self.assertIn("'ETH': 'no bars'}", cz)  # ETH funding is empty: the panel gate input is missing
        self.assertIn("(20 symbols)", cz)
        self.assertIn('ops/coinalyze_status.json: status behind ts 2026-12-10T05:49:00Z behind {"funding-rate-history":'
                      '"2026-12-07"}', cz)
        self.assertIn("endpoints: funding-rate 2026-12-07 live 20 dead 0 of 20", cz)
        self.assertRegex(cz, r"rate_bucket.json mtime \S+: coinalyze_w 1 calls/18 units in the last 60s; "
                             r'cooldown \{"coinalyze":\d+\} \(seconds from now\); shared 1 calls/1 units')

    def test_recover_runs_one_line_each(self):
        rec = self.section("recover")
        self.assertRegex(rec, r"1: start \S+ by daily-refresh \| refresh with /opt/hermes/.venv/bin/python3 \| "
                              r"recover refresh: panel_end=2026-12-07")
        self.assertIn("last run in the log: 2 steps, 1 FAIL; other OK steps: laevitas", rec)
        self.assertIn("FAIL coinalyze", rec)
        self.assertIn("catch_up lines (one per attempt): 1", rec)
        self.assertIn("catch_up (age 3d) started recover", rec)
        self.assertIn("ensure_supervisor lines that started a daemon or failed: 1", rec)
        self.assertIn("started ['scheduler']", rec)
        self.assertNotIn("started [],", rec)  # the hourly routine line is not news, in either shape

    def test_panel_trailing_blanks_and_last_dates(self):
        panel = self.section("panel")
        self.assertIn("blanks: basis_btc", panel)
        self.assertRegex(panel, r"last non-blank \d{4}-\d{2}-\d{2}: btc_price, btc_funding")

    def test_atm_iv_overlap_and_cake_manifest(self):
        lv = self.section("laevitas")
        self.assertRegex(lv, r"overlap 2 days; keys atmiv \['30', '7', '90'\] gap \['180', '30', '7', '90'\]")
        self.assertRegex(lv, r"7/30/90 atmiv vs gap: \d\d-\d\d \[40, 42, 45\] \[41, 43, 46\]; \d\d-\d\d \[40, 42, 45\]")
        dg = self.section("data_guard")
        self.assertIn('manifest entry binance_CAKEUSDT.csv: {"bytes":999', dg)
        self.assertIn("shrunk 1", dg)
        self.assertIn("rows 2 span ('2026-12-01', '2026-12-02')", dg)
        self.assertIn("CAKEUSDT rows 1", dg)

    def test_the_jobs_section_knows_every_daily_job_of_the_scheduler(self):
        with mock.patch.object(sys, "path", [str(REPO / "scripts"), *sys.path]):
            import scheduler
        self.assertEqual(list(load().JOBS), [j["name"] for j in scheduler.JOBS if not scheduler.hourly(j)])

    def test_jobs_health_audit_cron_consumers(self):
        jobs = self.section("jobs")
        self.assertIn("macro_pull 2", jobs)  # scheduler.log runs that day
        self.assertRegex(jobs, r"macro_pull: ran_at 06:59 exit 1 ok False attempts 3 tail macro_pull: no manifest")
        self.assertRegex(jobs, r"laevitas_snapshot: not a scheduler record \(keys \['provenance', 'rows'\]; "
                               r"provenance yes\)")
        self.assertRegex(jobs, r"\d{4}-\d\d-\d\d no record: ls2_study, universe_refresh, daily_refresh, laevitas_refresh, rerank, "
                               r"laevitas_snapshot, ")
        health = self.section("health")
        self.assertIn("posted True (new) problems 2", health)
        self.assertIn("posted False (unchanged) problems 2", health)
        self.assertIn("+ supervisor heartbeat 460s old", health)
        self.assertIn("'cycle error' lines: 1", health)
        self.assertIn("N1: marked Done in the backlog with no done_check record", self.section("audit"))
        self.assertIn("verify results/sweeps/counter.json: FAIL no provenance stamp", self.section("git"))
        cron = self.section("cron")
        self.assertIn("job regime-hourly", cron)
        self.assertIn("rebuild_dashboard", cron)
        consumers = self.section("consumers")
        self.assertIn("scripts/hand_pull.py", consumers)
        self.assertIn("pull_20261208.py", consumers)
        self.assertIn("besides 1 committed unchanged repo files", consumers)  # recover.log, committed in the fixture

    def test_box_section_reads_procmgr_records(self):
        box = self.section("box")
        self.assertIn("ops/daemons.log lifecycle lines (START STOP DEAD BOOT SUPERVISE PIDFILE MEM SIGNAL): 3, last 3:",
                      box)
        self.assertIn("BOOT boot_id=b-2", box)
        self.assertIn("START scheduler pid=612", box)
        self.assertIn("PIDFILE liq_history 612 -> 604 by=recover.py", box)  # a repair by start, stop or restart
        self.assertNotIn("DISABLE", box)
        self.assertIn('ops/boot.json: {"boot_id":"b-2"', box)
        self.assertIn("ops/supervise_last.json: unavailable (missing)", box)

    def test_box_section_names_the_platform_the_image_and_the_hermes_logs(self):
        box = self.section("box")
        self.assertIn("platform (env): FLY_APP_NAME=hermes-luke FLY_MACHINE_ID=83d1e6df706928 FLY_REGION=fra "
                      "FLY_MACHINE_VERSION=01JFAKEVERSION0000000000001; net6pn "
                      + hashlib.sha256(FLY_ENV["FLY_PRIVATE_IP"].encode()).hexdigest()[:8], box)
        self.assertNotIn("FLY_API_TOKEN", self.out)  # not even its name: it is never read
        # the whitelisted fields; a long value and an unknown key are left out, and the key names are listed
        self.assertIn("image-provenance.json: version=1.0.6 revision=0123456789abcdef0123 "
                      "image=nousresearch/hermes-agent schema=1 deployment_kind=image manager=docker\n", box)
        self.assertIn("image keys not kept (not in boxfacts.IMAGE_KEYS, or not a short value): build_secret notes", box)
        self.assertNotIn("x" * 50, box)
        self.assertIn("container-boot.log last 5:\n  boot step 3\n", box)
        self.assertIn("default-plugins.log: unavailable (missing)", box)
        self.assertIn("opt_data/logs: 3 .log files, newest first:", box)
        self.assertRegex(box, r"\n  agent.log \d+ bytes, mtime \S+\n")  # listed, with its size and mtime
        # up_since 06:39:00 from ops/boot.json (no /proc here): the 06:29-06:39 lines, redacted, and nothing after
        self.assertRegex(box, r"agent.log lines stamped \S+T06:29Z to \S+T06:39Z \(the 10 minutes before up_since, "
                              r"read as UTC\): 2, last 2:")
        self.assertIn("INFO gateway: telegram poll ok token=***", box)
        self.assertIn("received SIGTERM, shutting down", box)
        self.assertNotIn("gateway: tick", box)
        self.assertNotIn("gateway: started", box)
        self.assertIn("errors.log lines stamped", box)
        self.assertIn("ERROR plugin x: MemoryError", box)
        self.assertIn('  File "x.py", line 1', box)  # a traceback line follows its stamped line
        self.assertNotIn("ERROR later", box)

    def test_interpreter_probe_reports_pandas(self):
        interp = self.section("interpreters")
        if importlib.util.find_spec("pandas"):
            self.assertRegex(interp, r"fresh shell: no PYTHONPATH\] [\d.]+ venv (yes|no), user site .*?: pandas \d+\.\d+")
        else:
            self.assertIn("no pandas (ModuleNotFoundError", interp)
        # the fixture was just written, as a scripts/py rewrite would be
        self.assertRegex(interp, r"ops/python_path written \d+s ago \(scripts/py rewrites it when it fails; this may "
                                 r"be that rewrite\): '" + re.escape(sys.executable[:60]))
        self.assertRegex(interp, r"parent pid \d+")


class Runner(unittest.TestCase):
    def test_section_budgets_fit_the_page(self):
        mod = load()
        self.assertLessEqual(sum(budget for _, _, budget, _ in mod.SECTIONS) + len(mod.SECTIONS) + 1, mod.MAX_LINES)

    def setUp(self):
        self.mod = load()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        write(base / ".env", f"COINALYZE_API_KEY={SECRETS['COINALYZE_API_KEY']}\nGITHUB_TOKEN={SECRETS['GITHUB_TOKEN']}\n"
                             "HERMES_HOME=/opt/data\n")
        self.patch = mock.patch.object(self.mod, "DATA_ROOT", base)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_failure_is_reported_in_place_and_the_next_section_runs(self):
        def boom(say):
            say("first fact")
            raise RuntimeError("kaput")

        def after(say):
            say("after ran")
        lines = self.mod.render(sections=[("boom", boom, 5, 30), ("after", after, 5, 30)])
        self.assertEqual(lines[1:], ["== boom", "first fact", "section boom failed: RuntimeError: kaput",
                                     "== after", "after ran"])

    def test_a_section_cannot_swallow_its_time_limit(self):
        def slow(say):
            try:
                time.sleep(5)
            except Exception:  # noqa: BLE001 - what a careless section does
                say("swallowed")

        lines = self.mod.render(sections=[("slow", slow, 5, 1), ("next", lambda say: say("next ran"), 5, 30)])
        self.assertIn("section slow failed: timed out after 1s", lines)
        self.assertNotIn("swallowed", lines)
        self.assertEqual(lines[-1], "next ran")

    def test_the_report_budget_cuts_a_section_short_and_skips_the_rest(self):
        lines = self.mod.render(sections=[("slow", lambda say: time.sleep(5), 5, 30),
                                          ("next", lambda say: say("next ran"), 5, 30)], budget=1.5)
        self.assertIn("section slow failed: timed out after 1s", lines)  # its own 30s, cut to what the budget left
        self.assertEqual(lines[-2:], ["== next", "section next failed: not run, the report's time budget is spent"])

    def test_each_section_is_handed_over_before_the_next_runs(self):
        seen = []

        def second(say):
            say(f"the caller already had {len(seen)} lines")
        for line in self.mod.report(sections=[("first", lambda say: say("a"), 5, 30), ("second", second, 5, 30)]):
            seen.append(line)
        self.assertIn("the caller already had 3 lines", seen)  # title, == first, a

    def test_section_budget_line_cap_and_total_cap(self):
        def flood(say):
            for i in range(1000):
                say(f"{i} " + "x" * 1000)
        lines = self.mod.render(sections=[(f"s{i}", flood, 50, 30) for i in range(20)], max_lines=400)
        self.assertEqual(len(lines), 400)
        self.assertTrue(all(len(ln) <= 300 for ln in lines))
        self.assertEqual(lines[51], "(951 more lines not shown; rerun with --only s0)")  # title, header, 49
        self.assertTrue(lines[-1].startswith("(output capped at 400 lines; 10 lines of s7 not shown, "
                                             "sections not run: s8 s9"), lines[-1])

    def test_redaction(self):
        self.mod._SECRETS = self.mod.load_secrets()
        token, key = SECRETS["GITHUB_TOKEN"], SECRETS["COINALYZE_API_KEY"]
        import base64
        header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        for raw in (f"https://x-access-token:{token}@github.com/a/b.git", f"push {token} done", f"key {key}",
                    f"AUTHORIZATION: basic {header}", "api_key=s3cretvalue99", '{"apikey": "s3cretvalue99"}',
                    "Authorization: Bearer s3cretvalue99", "LAEVITAS_API_KEY=s3cretvalue99"):
            out = self.mod.clean(raw)
            for secret in (token, key, header, "s3cretvalue99"):
                self.assertNotIn(secret, out, raw)
        self.assertEqual(self.mod.clean("HOME=/opt/data"), "HOME=/opt/data")  # a path in .env is not a secret
        self.assertEqual(self.mod.clean("GITHUB_TOKEN in /opt/data/.env present"), "GITHUB_TOKEN in /opt/data/.env present")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads a mode-000 file")
    def test_an_unreadable_env_file_is_not_reported_as_missing_keys(self):
        env = Path(self.tmp.name) / ".env"
        env.chmod(0)
        try:
            lines = []
            self.mod.sec_keys(lines.append)
        finally:
            env.chmod(0o600)
        self.assertIn("cannot read it; key presence unknown", lines[0])
        self.assertIn("COINALYZE_API_KEY in", lines[1])
        self.assertIn(" unknown;", lines[1])
        self.assertNotIn("missing", " ".join(lines[1:5]))

    def test_cut_happens_after_redaction(self):
        self.mod._SECRETS = self.mod.load_secrets()
        key = SECRETS["COINALYZE_API_KEY"]
        out = self.mod.snip(f"stopped: 429 on {key} and then some more words", 40)
        self.assertNotIn(key[-10:], out)

    def test_a_file_too_big_to_parse_is_peeked_not_loaded(self):
        root = Path(self.tmp.name) / "repo"
        symbols = {t: f"{t}USDT_PERP.A" for t in ("BTC", "ETH", "CAKE")}
        put_json(root / "data" / "raw" / "coinalyze_ohlcv_1h.json", {"symbols": symbols, "data": [
            {"symbol": "BTCUSDT_PERP.A", "history": [{"t": 1793664000 + h * 3600, "c": 1.0} for h in range(400)]}]})
        lines = []
        with mock.patch.object(self.mod, "ROOT", root), mock.patch.object(self.mod, "PARSE_LIMIT", 1000):
            self.mod.sec_coinalyze(lines.append)
        big = next(ln for ln in lines if ln.startswith("coinalyze_ohlcv_1h.json"))
        self.assertIn("not parsed (over 0 MB)", big)
        self.assertIn("symbols map 3 ['BTC', 'CAKE', 'ETH']", big)
        self.assertIn("newest 't' in the last MB 2026-11-19T15:00Z", big)

    def test_dashboard_keeps_macro_as_of_and_the_regime_values(self):
        """meta.as_of has ~25 keys and 'macro' sorts late; the regime note is long prose. One JSON line each was cut
        at 300 characters before the facts the diagnosis asks for (as_of.macro, regime score and zone)."""
        root = Path(self.tmp.name) / "repo"
        as_of = {f"key_{i:02d}": "2026-11-26T05:41:06Z" for i in range(24)}
        as_of["macro"] = "2026-12-10T06:46:32Z"
        put_json(root / "dashboard" / "data.json", {
            "generated_at": "2026-12-10T06:46:28Z", "panel_end": "2026-12-07", "meta": {"as_of": as_of},
            "series": {"date": ["2026-12-06", "2026-12-07"], "heat": [0.1, None], "macro_dxy": [1.0, 2.0]},
            "regime": {"note": "Context, not a signal. " * 20, "score": None, "zone": "middle"},
            "data_health": [{"series": "Funding", "last": "2026-12-07", "rows": 9, "status": "ok", "note": ""}]})
        lines = []
        with mock.patch.object(self.mod, "ROOT", root):
            self.mod.sec_dashboard(lines.append)
        text = "\n".join(self.mod.clean(ln) for ln in lines)
        self.assertIn("macro 12-10T06:46", text)
        self.assertIn('regime {"score":null,"zone":"middle"} (text fields left out: [\'note\'])', text)
        self.assertIn('"heat":"2026-12-06"', text)  # the last non-null date, not the last date
        self.assertIn("macro series ['macro_dxy']", text)
        self.assertTrue(all(len(ln) <= 300 for ln in text.splitlines()))

    def test_the_fresh_shell_probe_drops_a_pythonuserbase_the_launcher_added(self):
        """Run as `sh scripts/py ...` (backlog N0b), this process carries PYTHONUSERBASE=/opt/data/.local and the
        launcher's mark. A fresh shell running $(cat ops/python_path) has neither, and whether the saved interpreter
        imports pandas there is the question of diagnosis 1a; probing it with the launcher's variable answered tier 2."""
        local = str(self.mod.DATA_ROOT / ".local")
        with mock.patch.dict(os.environ, {"PYTHONUSERBASE": local, "HERMES_USERBASE_ADDED": local, "PYTHONPATH": "/x"}):
            envs = self.mod.probe_envs()
        by_label = dict(envs)
        fresh = next(e for label, e in envs if "fresh shell" in label)
        self.assertNotIn("PYTHONUSERBASE", fresh)
        self.assertNotIn("PYTHONPATH", fresh)
        self.assertNotIn("HERMES_USERBASE_ADDED", fresh)
        self.assertEqual(by_label[f"PYTHONUSERBASE={local}"]["PYTHONUSERBASE"], local)
        self.assertEqual(by_label["env"]["PYTHONPATH"], "/x")
        with mock.patch.dict(os.environ, {"PYTHONUSERBASE": "/home/u/.local"}):  # the shell's own: a fresh shell has it
            os.environ.pop("HERMES_USERBASE_ADDED", None)
            fresh = next(e for label, e in self.mod.probe_envs() if "fresh shell" in label)
        self.assertEqual(fresh["PYTHONUSERBASE"], "/home/u/.local")

    def test_a_candidate_not_named_like_a_python_is_not_run(self):
        """ops/python_path was hand-written on 2026-12-09; a report that runs whatever it names is not read-only."""
        root = Path(self.tmp.name) / "repo"
        tool = Path(self.tmp.name) / "bin" / "touch_me"
        write(tool, '#!/bin/sh\ntouch "$(dirname "$0")/ran"\n')
        tool.chmod(0o755)
        write(root / "ops" / "python_path", f"{tool}\n")
        lines = []
        with mock.patch.object(self.mod, "ROOT", root), mock.patch.object(self.mod, "VENV", root / "no_venv"), \
                mock.patch.dict(os.environ, {"HERMES_REPORT_PYTHONS": "", "HERMES_PY": ""}):
            self.mod.sec_interpreters(lines.append)
        self.assertIn(f"{tool} (ops/python_path): not named like a python, not run", lines)
        self.assertFalse((tool.parent / "ran").exists())

    def test_env_and_config_secrets_in_any_shape_are_redacted(self):
        """A key with an inline comment, a key pasted on its own line, a flow mapping, a flag's argument on the same
        line or on the next list item: none may reach the output, and a pasted key is not listed as a 'name'."""
        base = Path(self.tmp.name)
        write(base / ".env", "COINALYZE_API_KEY=czKEY0123456789 # vendor portal\nabcdEFGH1234567890ijkl==\n"
                             "export LAEVITAS_API_KEY='lvKEY0123456789'\nGITHUB_TOKEN ghSPACE0123456789\n")
        write(base / "config.yaml", 'mcp_servers:\n  laevitas: {headers: {apikey: "lvFLOW0123456"}}\n'
                                    '  second: {command: npx, headers: {apikey: "lvHDR0123456"}}\n'
                                    "  other:\n    args:\n      - --token\n      - tkNEXTLINE012345\n"
                                    '    command: ["x", "--api-key=argEQ0123456", "--port", "8080"]\n'
                                    "model:\n  max_tokens: 128000\n  auth_mode: enabled\n")
        self.mod._SECRETS = self.mod.load_secrets()
        for secret in ("czKEY0123456789", "abcdEFGH1234567890ijkl", "lvKEY0123456789", "lvFLOW0123456",
                       "lvHDR0123456", "tkNEXTLINE012345", "argEQ0123456", "ghSPACE0123456789"):
            self.assertNotIn(secret, self.mod.clean(f"a log line with {secret} in it"), secret)
        self.assertEqual(self.mod.clean("port 8080 enabled true 128000"), "port 8080 enabled true 128000")  # not keys
        lines = []
        self.mod.sec_keys(lines.append)
        text = "\n".join(self.mod.clean(ln) for ln in lines)
        self.assertNotIn("abcdEFGH", text)
        self.assertIn("2 names; others none; 2 lines that are not NAME=value (not shown)", text)
        self.assertRegex(text, r"LAEVITAS_API_KEY in \S+ present")
        self.assertRegex(text, r"GITHUB_TOKEN in \S+ missing")  # 'NAME value' is no key, and the name stays readable

    def test_a_hermes_env_override_does_not_stop_the_box_keys_being_redacted(self):
        """HERMES_ENV is the repo's override name (recover.py reads it too); set to some other file, the keys in
        /opt/data/.env must still be redacted by value."""
        with mock.patch.dict(os.environ, {"HERMES_ENV": str(Path(self.tmp.name) / "elsewhere.env")}):
            self.mod._SECRETS = self.mod.load_secrets()
        self.assertNotIn(SECRETS["COINALYZE_API_KEY"], self.mod.clean(f"x {SECRETS['COINALYZE_API_KEY']} y"))

    def test_command_line_flags_and_auth_schemes_are_redacted(self):
        """Process command lines (consumers section) carry keys as '--api-key X', which name=value cannot see."""
        self.mod._SECRETS = []
        for raw, secret in (("node mcp-remote --api-key k3yValue99 --port 1", "k3yValue99"),
                            ('python x.py --token "t0kenValue99"', "t0kenValue99"),
                            ("curl -H 'Authorization: token abcVALUE99'", "abcVALUE99"),
                            ("key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV", "ABCDEFGHIJKLMNOPQRSTUV"),
                            # a Fly token: scheme and body split by a space, so name=value masks only 'FlyV1'; and the
                            # token is in the gateway's environment, not this one, so _SECRETS cannot hold it
                            ("token=FlyV1 fm2_FAKEflyBODY0123456789", "fm2_"),
                            ("FLY_API_TOKEN=FlyV1 fm2_lJPE+FAKE/abc==,fm2_SECOND+FAKE== next", "FAKE"),
                            ("curl -H 'Authorization: FlyV1 fm2_FAKEflyBODY0123456789'", "FAKEflyBODY"),
                            ("fly deploy --access-token fo1_FAKEaccess0123456789", "fo1_"),
                            ("FlyV1 tooshort", "tooshort")):
            self.assertNotIn(secret, self.mod.clean(raw), raw)
        self.assertEqual(self.mod.clean("FLY_API_TOKEN=FlyV1 fm2_lJPE+FAKE/abc==,fm2_SECOND+FAKE== next"),
                         "FLY_API_TOKEN=*** *** next")
        self.assertIn("--port 1", self.mod.clean("node mcp-remote --api-key k3yValue99 --port 1"))
        for keep in ("A1: backlog line does not carry the done_check token 967af67f0f",
                     "recover.py --background --by daily-refresh", "GITHUB_TOKEN in /opt/data/.env present"):
            self.assertEqual(self.mod.clean(keep), keep)

    def test_a_file_renamed_away_mid_listing_is_skipped_not_fatal(self):
        """panel_append rewrites every binance file all day; the daemons on the old code write <file>.csv.tmp and
        rename it. A name gone between the listing and the stat used to end the data_guard section there."""
        xs = Path(self.tmp.name) / "panel_xs"
        for name in ("binance_A.csv", "binance_B.csv", "binance_C.csv.tmp", ".binance_D.csv.1.2.tmp"):
            write(xs / name, "date,close\n")
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if str(path).endswith("binance_B.csv"):
                raise FileNotFoundError(path)
            return real(path, *args, **kwargs)
        with mock.patch.object(self.mod.os, "lstat", lstat):
            self.assertEqual(sorted(self.mod.listing(xs)), ["binance_A.csv"])

    def test_disk_survives_a_loose_file_renamed_away(self):
        root = Path(self.tmp.name) / "repo"
        write(root / "data" / "rate_bucket.json", "{}")
        write(root / "data" / "macro" / "DGS10.csv", "a\n")
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if str(path).endswith("rate_bucket.json"):
                raise FileNotFoundError(path)
            return real(path, *args, **kwargs)
        lines = []
        with mock.patch.object(self.mod, "ROOT", root), mock.patch.object(self.mod.os, "lstat", lstat):
            self.mod.sec_disk(lines.append)
        self.assertIn("  data/macro 0.00G", lines)

    def test_one_unverifiable_results_file_does_not_hide_the_others(self):
        """verify_result hashes the payload with allow_nan=False, so a NaN in one cited file raises; the other two
        verdicts must still print."""
        root = Path(self.tmp.name) / "repo"
        (root / "regime_tester").mkdir(parents=True)
        shutil.copy(REPO / "regime_tester" / "results_io.py", root / "regime_tester" / "results_io.py")
        write(root / "results" / "sweeps" / "counter.json",
              json.dumps({"cells": float("nan"), "provenance": {"script": "scripts/x.py", "commit": "abc"}}))
        put_json(root / "results" / "sweeps" / "cross_section_cells.json", {"cells": 1})
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
        subprocess.run(git + ["init", "-q"], cwd=root, check=True)
        subprocess.run(git + ["add", "-A"], cwd=root, check=True)
        subprocess.run(git + ["commit", "-q", "-m", "fixture"], cwd=root, check=True)
        lines = []
        with mock.patch.object(self.mod, "ROOT", root):
            self.mod.sec_git(lines.append)
        self.assertTrue(any(ln.startswith("verify results/sweeps/counter.json: unreadable (ValueError") for ln in lines),
                        lines)
        self.assertIn("verify results/sweeps/cross_section_cells.json: FAIL no provenance stamp: written by hand or by "
                      "an unstamped script", lines)
        self.assertIn("verify results/2026-11-17_l2_closed_family.json: FAIL does not exist", lines)

    def test_cli_list_and_unknown_section(self):
        with mock.patch("builtins.print") as printed:
            self.assertEqual(self.mod.main(["--list"]), 0)
            self.assertIn("interpreters", printed.call_args[0][0])
            self.assertEqual(self.mod.main(["--only", "nosuch"]), 2)


class ProcReaders(unittest.TestCase):
    """The Linux-only readers, against a fake /proc: processes, port-443 sockets, a daemon's exe and the four
    environment variables (and no other), and lock holders read from /proc/locks without touching the lock."""

    def setUp(self):
        self.mod = load()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, proc = base / "repo", base / "proc"
        self.me, self.other = os.getpid(), 4242  # the daemon must look alive to os.kill(pid, 0); the other need not
        write(proc / "stat", "cpu 1 2 3\nbtime 1796000000\n")
        for pid, cmd in ((self.other, [b"python3", b"/tmp/pull_20261208.py"]), (self.me, [b"python3", b"scripts/scheduler.py"])):
            (proc / str(pid) / "fd").mkdir(parents=True)
            (proc / str(pid) / "cmdline").write_bytes(b"\0".join(cmd) + b"\0")
            write(proc / str(pid) / "stat", f"{pid} (python3) " + " ".join(["S", "1"] + ["0"] * 17 + ["1000"] + ["0"] * 5))
            (proc / str(pid) / "environ").write_bytes(
                b"HOME=/opt/data\0PYTHONPATH=/opt/data/.local/lib/python3.14/site-packages\0"
                + f"COINALYZE_API_KEY={SECRETS['COINALYZE_API_KEY']}\0".encode())
            os.symlink("/opt/hermes/.venv/bin/python3", proc / str(pid) / "exe")
        os.symlink("socket:[555]", proc / str(self.other) / "fd" / "3")
        write(proc / "net" / "tcp", "  sl  local_address rem_address   st\n"
              "   0: 0100007F:A1B2 680C0B0A:01BB 01 00000000:00000000 00:00000000 00000000  1000  0 555 1\n"
              "   1: 0100007F:A1B3 680C0B0A:0050 01 00000000:00000000 00:00000000 00000000  1000  0 557 1\n")
        write(proc / "net" / "tcp6", "  sl  local_address rem_address   st\n"
              "   0: 00000000000000000000000001000000:A1B4 0000000000000000FFFF00006810A8C0:01BB 01 0:0 0:0 0 1000 0 556 1\n")
        lock = self.root / "ops" / "locks" / "recover.lock"
        write(lock, "")
        ino = lock.stat().st_ino
        write(proc / "locks", f"1: FLOCK  ADVISORY  WRITE {self.other} 08:01:{ino} 0 EOF\n"
                              f"1: -> FLOCK  ADVISORY  WRITE 999 08:01:{ino} 0 EOF\n")
        put_json(self.root / "ops" / "daemons.json", {"scheduler": {"cmd": ["python3", "scripts/scheduler.py"]}})
        write(self.root / "ops" / "pids" / "scheduler.pid", str(self.me))
        self.patches = [mock.patch.object(self.mod, "PROC", proc), mock.patch.object(self.mod, "ROOT", self.root),
                        mock.patch.object(self.mod, "DATA_ROOT", base / "data_root"),
                        mock.patch.object(self.mod, "SCAN_TMP", base / "scan_tmp")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_readers(self):
        self.assertEqual(self.mod.connections_443(), ({self.other: {"10.11.12.104"}}, 1))  # the tcp6 socket has no process
        self.assertEqual(self.mod.proc_env(self.me, ("HOME", "PYTHONPATH")),
                         {"HOME": "/opt/data", "PYTHONPATH": "/opt/data/.local/lib/python3.14/site-packages"})
        self.assertEqual(self.mod.proc_start(self.other), (1, 1796000000 + 1000 / os.sysconf("SC_CLK_TCK")))
        lock = self.root / "ops" / "locks" / "recover.lock"
        self.assertEqual(self.mod.lock_holders(), {lock.stat().st_ino: self.other})
        self.assertEqual(self.mod.hex_ip("0000000000000000FFFF00006810A8C0"), "192.168.16.104")

    def test_parent_shell_env_under_the_launcher(self):
        """Run through scripts/py, this process's PYTHONPATH and PYTHONUSERBASE are the launcher's; the agent's shell
        (the parent, since the launcher execs python) is read from /proc: the four path variables, never a key."""
        parent = self.mod.PROC / str(os.getppid())
        parent.mkdir(exist_ok=True)
        (parent / "cmdline").write_bytes(b"bash\0-c\0sh scripts/py scripts/box_report.py\0")
        (parent / "environ").write_bytes(b"HOME=/root\0PYTHONPATH=/opt/data/.local/lib/python3.14/site-packages\0"
                                         + f"GITHUB_TOKEN={SECRETS['GITHUB_TOKEN']}\0".encode())
        line = self.mod.parent_env()
        self.assertEqual(line, f"parent pid {os.getppid()} (bash -c sh scripts/py scripts/box_report.py) started with: "
                               "HOME=/root PYTHONPATH=/opt/data/.local/lib/python3.14/site-packages "
                               "PYTHONUSERBASE=unset VIRTUAL_ENV=unset")
        with mock.patch.object(self.mod, "PROC", Path(self.tmp.name) / "no_proc"):
            self.assertIn("no /proc here", self.mod.parent_env())

    def test_consumers_and_daemons_sections(self):
        self.mod._SECRETS = []
        lines = []
        self.mod.sec_consumers(lines.append)
        self.mod.sec_daemons(lines.append)
        text = "\n".join(self.mod.clean(ln) for ln in lines)
        self.assertIn(f"pid {self.other} ppid 1 started", text)
        self.assertIn("python3 /tmp/pull_20261208.py", text)
        self.assertIn("-> ['10.11.12.104']", text)
        self.assertNotIn(f"pid {self.me} ppid", text)  # the report's own process is not a suspect
        self.assertIn("scheduler: pid", text)
        self.assertIn(" alive ", text)
        self.assertIn("exe /opt/hermes/.venv/bin/python3", text)
        self.assertIn("scheduler env: HOME=/opt/data PYTHONPATH=/opt/data/.local/lib/python3.14/site-packages "
                      "PYTHONUSERBASE=unset VIRTUAL_ENV=unset", text)
        self.assertIn(f"ops/locks/recover.lock: held by pid {self.other}", text)
        self.assertNotIn(SECRETS["COINALYZE_API_KEY"], text)


    def test_daemons_fall_back_to_the_default_registry_and_count_a_held_lock(self):
        """procmgr reads ops/daemons.default.json when daemons.json is empty (the 2026-11-29 full disk) and counts a
        daemon whose lock is held as running whatever its pidfile says; the report must not show nothing, or 'dead'."""
        ops = self.root / "ops"
        write(ops / "daemons.json", "")
        put_json(ops / "daemons.default.json", {"high_low": {"cmd": ["python3", "scripts/backfill_high_low.py"]},
                                               "scheduler": {"cmd": ["python3", "scripts/scheduler.py"]}})
        write(ops / "pids" / "high_low.pid", "999999\n")
        write(ops / "pids" / "high_low.version", "abc1234\n")
        write(ops / "pids" / "scheduler.version", "0358b96\n")
        lock = ops / "locks" / "high_low.lock"
        write(lock, "")
        write(self.mod.PROC / "locks", f"1: FLOCK  ADVISORY  WRITE {self.me} 08:01:{lock.stat().st_ino} 0 EOF\n")
        lines = []
        with mock.patch.object(self.mod, "git", lambda *a, **k: "0358b96a\n"):  # git's --short grew a character
            self.mod.sec_daemons(lines.append)
        text = "\n".join(lines)
        self.assertIn("procmgr falls back to ops/daemons.default.json", text)
        self.assertIn("registry 2 daemons; HEAD 0358b96a", text)
        self.assertIn(f"high_low: pid {self.me} alive (pidfile says 999999, not alive; pid {self.me} holds "
                      "ops/locks/high_low.lock)", text)
        self.assertIn("version abc1234 STALE", text)
        self.assertRegex(text, r"scheduler: pid \d+ alive .* version 0358b96 exe ")  # same commit, shorter hash

    def test_box_section(self):
        """Uptime, boot, PID 1, memory, the cgroup's OOM counters, procmgr's lifecycle lines and the largest processes,
        read from a fake /proc and cgroup."""
        proc, page = self.mod.PROC, os.sysconf("SC_PAGE_SIZE")
        write(proc / "uptime", "12345.67 40000.00\n")
        write(proc / "sys" / "kernel" / "random" / "boot_id", "0f1e2d3c-boot\n")
        write(proc / "meminfo", "MemTotal:        2030436 kB\nMemFree:  1 kB\nMemAvailable:     512000 kB\n")
        (proc / "1").mkdir()
        (proc / "1" / "cmdline").write_bytes(b"/.fly/init\0")
        write(proc / "1" / "stat", "1 (init) " + " ".join(["S", "0"] + ["0"] * 17 + ["500"] + ["0"] * 5))
        write(proc / str(self.me) / "statm", "9000 500 0 0 0 0 0\n")
        write(proc / str(self.other) / "statm", "9000 2000 0 0 0 0 0\n")
        cgroup = Path(self.tmp.name) / "cgroup"
        write(cgroup / "memory.max", "max\n")
        write(cgroup / "memory.peak", "1073741824\n")
        write(cgroup / "memory.events", "low 0\nhigh 0\nmax 2\noom 1\noom_kill 1\n")
        write(self.root / "ops" / "daemons.log", "".join(
            f"2026-12-17T08:{m:02d}:00Z START d{m} pid={600 + m} version=abc by=cron-supervise\n" for m in range(16))
            + "2026-12-17T08:20:00Z ENABLE sweep_xs: back on after the A2 test\n")
        put_json(self.root / "ops" / "supervise_last.json", {"ts": "2026-12-17T08:40:00Z", "by": "hourly",
                                                             "line": "supervise: checked 14, dead [], started []"})
        self.mod._SECRETS = []
        lines = []
        with mock.patch.object(self.mod, "CGROUP", cgroup):
            self.mod.sec_box(lines.append)
        text = "\n".join(lines)
        self.assertIn("uptime 12345s (3:25:45); btime 2026-11-30T00:53Z; boot_id 0f1e2d3c-boot", text)
        self.assertIn("pid 1: started 2026-11-30T00:53Z; cmdline /.fly/init", text)
        self.assertIn("meminfo: MemTotal 2030436 kB MemAvailable 512000 kB", text)
        self.assertIn("cgroup memory.max max, memory.peak 1073.7MB, memory.current unavailable; "
                      "memory.events low 0 high 0 max 2 oom 1 oom_kill 1", text)
        self.assertIn("ops/boot.json: unavailable (missing)", text)
        self.assertIn("ops/supervise_last.json: 2026-12-17T08:40:00Z by hourly: supervise: checked 14, dead []", text)
        self.assertIn("ops/daemons.log lifecycle lines (START STOP DEAD BOOT SUPERVISE PIDFILE MEM SIGNAL): 16, "
                      "last 10:", text)
        self.assertNotIn("START d5 ", text)  # the 11th from the end is not shown
        self.assertIn("START d15 pid=615", text)
        self.assertNotIn("ENABLE", text)
        self.assertIn("top 2 of 2 processes by RSS:", text)
        first = lines[lines.index("top 2 of 2 processes by RSS:") + 1]
        self.assertTrue(first.startswith(f"  pid {self.other} ppid 1 rss {self.mod.mb(2000 * page)} started "), first)
        self.assertIn("python3 /tmp/pull_20261208.py", first)
        self.assertLessEqual(len(lines), dict((s[0], s[2]) for s in self.mod.SECTIONS)["box"])

    def test_box_section_without_proc_or_cgroup(self):
        lines = []
        nothing = Path(self.tmp.name)
        with mock.patch.object(self.mod, "PROC", nothing / "no_proc"), \
                mock.patch.object(self.mod, "CGROUP", nothing / "no_cgroup"), \
                mock.patch.object(self.mod, "IMAGE_PROVENANCE", nothing / "no_etc" / "image-provenance.json"), \
                mock.patch.dict(os.environ, {"HERMES_LOGS_DIR": str(nothing / "no_logs")}):
            self.mod.sec_box(lines.append)
        self.assertEqual(lines, [
            "uptime unavailable; btime unavailable; boot_id unavailable",
            "pid 1: started unavailable; cmdline unavailable",
            "platform (unavailable): no Fly variable set; net6pn unavailable",
            f"image {nothing / 'no_etc' / 'image-provenance.json'}: unavailable",
            "meminfo: unavailable",
            "cgroup memory.max unavailable, memory.peak unavailable, memory.current unavailable; "
            "memory.events unavailable; /proc/vmstat oom_kill unavailable (since boot)",
            "ops/boot.json: unavailable (missing)",
            "ops/supervise_last.json: unavailable (missing)",
            "ops/daemons.log: unavailable (missing)",
            f"Hermes logs {nothing / 'no_logs'}: unavailable (missing)",
            "processes by RSS: unavailable"])

    def test_scripts_lead_the_vendor_file_list(self):
        """The agent's own transcripts name api.coinalyze.net too; a script that calls it must not be pushed out."""
        for i in range(9):
            write(self.mod.DATA_ROOT / "sessions" / f"a{i}.json", "we talked about https://api.coinalyze.net/v1")
        write(self.mod.DATA_ROOT / "z" / "pull.py", "URL = 'https://api.coinalyze.net/v1'\n")
        lines = []
        self.mod.sec_consumers(lines.append)
        files = [ln.strip() for ln in lines if ln.startswith("  /")]
        self.assertTrue(files[0].endswith("pull.py"), files)
        self.assertEqual(len(files), 7)
        self.assertIn("changed in the last 3 days: 10 (1 scripts, 9 other, 0 logs)", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()

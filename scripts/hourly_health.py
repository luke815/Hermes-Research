"""Hourly health. Reads panel. Writes results/<today>_hourly.json. Never writes panel.csv.

pandas and regime_tester are imported inside the functions that read the panel, not at the top. The scheduler
imports this module for stall_check, and ensure_supervisor, catch_up and post_line are what repair a box whose
interpreter or panel is broken, so they must run under any python3.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("/opt/data/workspace/regime-tester")
sys.path.insert(0, str(ROOT))

BAND = 0.4
HORIZON = 10
MAX_AGE = 2
# Columns regime_tester/panel.py builds from the pullers recover --refresh runs, and the ones heat reads. A blank on
# the last row in one of them is a puller that stopped: a FAIL, and a catch-up can fill it. Any other column blank on
# the last row (basis_btc and basis_eth when scripts/laevitas_refresh.py has not extended them: from 2026-11-28 until
# that producer landed, or after its guard refused the vendor's rows) is a source lag: reported with its last valid
# date as a WARN, never filled, never a FAIL reason. As a FAIL it blocked heat every hour.
REQUIRED = ("btc_price", "eth_price", "btc_funding", "eth_funding", "alt_price", "alt_funding", "oi_spread",
            "btc_oi_share")
COINALYZE_STALE = 30 * 60  # seconds: a 'behind' status this old is not a refresh still at work


def write_atomic(path: Path, text: str) -> None:
    """tmp, flush, fsync, replace: the 2026-11-29 full disk truncated files written in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def zone(value: float) -> str:
    if value >= BAND:
        return "hot"
    if value <= -BAND:
        return "cold"
    return "mid"


def verify_panel(path: Path, today: datetime) -> dict:
    import pandas as pd
    panel = pd.read_csv(path, index_col=0, parse_dates=True)
    panel.index = pd.to_datetime(panel.index, utc=True)
    panel = panel.sort_index()
    end = panel.index.max()
    age = (today.date() - end.date()).days
    dupes = int(panel.index.duplicated().sum())
    if len(panel.index) > 1:
        gaps = panel.index.to_series().diff().dt.days
        missing_days = int((gaps[gaps > 1] - 1).sum())
    else:
        missing_days = 0
    numeric = panel.select_dtypes(include="number")
    nan_share = {c: float(numeric[c].isna().mean()) for c in numeric.columns}
    trailing_blank = [c for c in REQUIRED if c not in numeric.columns or pd.isna(numeric[c].iloc[-1])]
    source_lag = {}
    for c in numeric.columns:
        if c in REQUIRED or not pd.isna(numeric[c].iloc[-1]):
            continue
        last_valid = numeric[c].last_valid_index()
        source_lag[c] = None if last_valid is None else last_valid.date().isoformat()
    fill_forward = []
    jumps = []
    for c in numeric.columns:
        values = numeric[c].dropna()
        if len(values) < 8:
            continue
        same = values == values.shift(1)
        run = 0
        longest = 0
        run_end = None
        for ts, flag in same.fillna(False).items():
            if flag:
                run += 1
                if run > longest:
                    longest = run
                    run_end = ts
            else:
                run = 0
        if longest >= 5 and values.nunique() > 1 and run_end is not None and (values.index[-1] - run_end).days <= 3:
            fill_forward.append(c)
        delta = values.diff().dropna()
        if len(delta) < 30:
            continue
        scale = float(delta.abs().median())
        if scale == 0:
            continue
        last_jump = abs(float(delta.iloc[-1]))
        if last_jump > 20 * scale and last_jump > float(delta.abs().quantile(0.999)):
            jumps.append(c)
    reasons = []
    if age > MAX_AGE:
        reasons.append(f"age {age}d > {MAX_AGE}")
    if dupes:
        reasons.append(f"duplicate dates {dupes}")
    if trailing_blank:
        reasons.append(f"trailing blanks {trailing_blank}")
    if fill_forward:
        reasons.append(f"fill_forward {fill_forward}")
    if jumps:
        reasons.append(f"jumps {jumps}")
    status = "FAIL" if reasons else "PASS"
    summary = (
        f"{status} panel_end={end.date().isoformat()} today={today.date().isoformat()} "
        f"age={age}d rows={len(panel)} trailing_blank_cols={len(trailing_blank)} "
        f"dupes={dupes} missing_days={missing_days}"
    )
    if reasons:
        summary += " reasons=" + ";".join(reasons)
    if source_lag:
        summary += " WARN source_lag=" + lag_text(source_lag)
    return {
        "status": status,
        "summary": summary,
        "panel_end": end.date().isoformat(),
        "age": age,
        "rows": int(len(panel)),
        "dupes": dupes,
        "missing_days": missing_days,
        "trailing_blank_cols": trailing_blank,
        "source_lag": source_lag,
        "nan_share_max": max(nan_share.values()) if nan_share else None,
        "panel": panel,
    }


def lag_text(source_lag: dict) -> str:
    return ",".join(f"{c}:{d}" for c, d in sorted(source_lag.items()))


def last_ta(price: pd.Series) -> dict:
    import pandas as pd
    from regime_tester.ta import atr_regime, moving_average_structure
    ma = moving_average_structure(price)
    atr = atr_regime(price)
    return {
        "date": price.index[-1].date().isoformat(),
        "slope_ma20": None if pd.isna(ma["slope_ma20"].iloc[-1]) else float(ma["slope_ma20"].iloc[-1]),
        "atr_regime": None if pd.isna(atr.iloc[-1]) else float(atr.iloc[-1]),
    }


def stall_due(runs: int) -> bool:
    """Post a stall at the sixth run and then once a day (24 runs), not every hour."""
    return runs >= 6 and (runs - 6) % 24 == 0


def health_log(line: str) -> None:
    log = ROOT / "ops" / "health.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as fh:
        fh.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ") + line + "\n")


def ensure_supervisor() -> str:
    """Start every registered daemon that is not running. Runs first and cannot be skipped.

    From 2026-11-29 to 2026-12-08 this job stopped on the stale panel before it reached the supervisor, so the
    scheduler that runs the 05:30 refresh stayed dead and the panel stayed stale. procmgr reads the registry from
    its working directory, so it runs from the repo root. Its line names the daemons it found dead, not only the
    ones it started (the supervisor daemon it starts starts the rest at the same time), and ends with 'box restarted
    at <time> (previous boot last seen <time>; <reason>)' when the box came up since the last pass.
    """
    try:
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "procmgr.py"), "supervise"], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=180, env={**os.environ, "PROCMGR_BY": "hourly"})
        lines = [ln for ln in ((p.stdout or "") + (p.stderr or "")).splitlines() if ln.strip()]
        line = lines[-1] if lines else f"supervise exit {p.returncode}"
    except Exception as exc:  # noqa: BLE001
        line = f"supervise failed: {exc}"
    health_log(f"ensure_supervisor {line}")
    print(line)
    return line


def coinalyze_behind(now: datetime) -> str | None:
    """ops/coinalyze_status.json (refresh_coinalyze.py writes it) says 'behind' and is more than 30 minutes old: the
    last refresh left work and none has finished since. This catches a funding stop at age 1-2, which the panel age
    alone saw only at age 3 (2026-12-09). None when the file is missing or unreadable."""
    try:
        st = json.loads((ROOT / "ops" / "coinalyze_status.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or st.get("status") != "behind":
        return None
    ts = st.get("ts_epoch")
    if not isinstance(ts, (int, float)):
        try:
            when = datetime.fromisoformat(str(st.get("ts")).replace("Z", "+00:00"))
        except ValueError:
            return None
        ts = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    if now.timestamp() - ts <= COINALYZE_STALE:
        return None
    return f"coinalyze behind {json.dumps(st.get('behind') or {}, sort_keys=True)} since {st.get('ts')}"


def catch_up_reason(check: dict, now: datetime) -> str | None:
    """Why scripts/recover.py --refresh should run now, or None: the panel is older than MAX_AGE or unreadable, a
    REQUIRED column is blank on the last row, or Coinalyze is behind (coinalyze_behind). A source lag is not a
    reason: laevitas_refresh.py (the 05:35 slot and recover's laevitas step) already extends basis every day, and
    when its guard refuses the vendor's rows a catch-up would get the same rows back and only spend the shared
    vendor budget."""
    reasons = []
    if not check.get("no_pandas"):  # an interpreter without pandas read nothing; that is not a stale panel
        if check.get("age") is None:
            reasons.append("panel unreadable")
        elif check["age"] > MAX_AGE:
            reasons.append(f"age {check['age']}d > {MAX_AGE}")
        if check.get("trailing_blank_cols"):
            reasons.append(f"required blanks {check['trailing_blank_cols']}")
    behind = coinalyze_behind(now)
    if behind:
        reasons.append(behind)
    return "; ".join(reasons) or None


def catch_up(now: datetime, reason: str = "") -> str:
    """Start scripts/recover.py --refresh in the background, at most once every six hours, and say what the
    previous background run ended with. main() calls this when catch_up_reason() gives a reason.

    recover.py pulls only the missing days through the committed scripts, rebuilds and pushes, holding a lock so two
    runs never overlap. It can take longer than a tool call lives, so it runs detached; its output is in
    ops/logs/recover.log, and a run that crashed shows as "no SUMMARY" with its last line instead of an old success.
    recover.py needs only the stdlib to start: under a python3 without pandas it re-launches itself under one.
    """
    recover = [sys.executable, str(ROOT / "scripts" / "recover.py")]
    try:
        last = subprocess.run(recover + ["--last"], cwd=str(ROOT), capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as exc:  # noqa: BLE001
        last = f"unreadable: {exc}"
    marker = ROOT / "ops" / "catchup_last"
    if marker.exists() and now.timestamp() - marker.stat().st_mtime < 6 * 3600:
        line = f"not started (one started {marker.read_text().strip()}); previous run: {last}"
    else:
        try:
            p = subprocess.run(recover + ["--background", "--by", "hourly"], cwd=str(ROOT), capture_output=True,
                               text=True, timeout=120)
            line = (p.stdout or p.stderr).strip().splitlines()[-1] if (p.stdout or p.stderr).strip() else f"exit {p.returncode}"
            # only after a start: 'not started' (a recover already running) exits 0 too and must not hold off the
            # next catch-up for six hours
            if line.startswith("started"):
                write_atomic(marker, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        except Exception as exc:  # noqa: BLE001
            line = f"recover not started: {exc}"
    health_log(f"catch_up ({reason or 'no reason given'}) {line}")
    print(line)
    return line


def repair_interpreter() -> str:
    """This run's python cannot import pandas: an older prompt's $(cat ops/python_path) named an interpreter that
    works only with an inherited PYTHONPATH. scripts/recover.py --find-python needs only the stdlib; it verifies a
    candidate in a fresh process and rewrites ops/python_path, so the next hourly run reads the panel. Returns its
    last line: the interpreter now saved, or its FAIL line."""
    try:
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "recover.py"), "--find-python"], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=180)
        lines = (p.stdout or "").strip().splitlines() or (p.stderr or "").strip().splitlines()
        line = lines[-1] if lines else f"exit {p.returncode}"
    except Exception as exc:  # noqa: BLE001
        line = f"find-python failed: {exc}"
    health_log(f"find_python {line}")
    return line


def post_line(check: dict, supervised: str, caught: str | None) -> None:
    """The one line the hourly job posts, decided here so the agent does not improvise. POST when the status,
    the panel end, the source lags or the daemon picture changed, or a catch-up started; QUIET otherwise."""
    st = "OK" if check.get("status") == "PASS" else "FAIL"
    lag = check.get("source_lag") or {}
    line = (f"STATUS {st} panel_end={check.get('panel_end')} age={check.get('age')}d "
            f"supervise={supervised} catch_up={caught or 'not needed'}")
    if lag:
        line += f" WARN source_lag={lag_text(lag)}"
    if check.get("no_pandas"):
        line += f" no_pandas={sys.executable} ops/python_path={check.get('interpreter_repair')}"
    started = any(f"{w} [" in supervised and f"{w} []" not in supervised
                  for w in ("dead", "started", "pidfile repaired")) \
        or "box restarted" in supervised  # a daemon was dead, restarted or re-found, or the whole box came up again
    # a blocked daemon (its lock held by a process that is not the daemon) stays blocked until someone acts: posted
    # when the blocked list changes, not every hour; the supervise line names each holder's pid and command
    blocked = re.search(r", blocked (\[[^\]]*\])", supervised)
    key = (f"{st} {check.get('panel_end')}" + (f" source_lag={lag_text(lag)}" if lag else "")
           + (" no_pandas" if check.get("no_pandas") else "") + (f" blocked={blocked.group(1)}" if blocked else ""))
    path = ROOT / "ops" / "hourly_last_post"
    try:
        prev = path.read_text().strip() if path.exists() else ""
    except OSError:
        prev = ""
    post = key != prev or started or (caught or "").startswith("started")
    print(("POST " if post else "QUIET ") + line)
    try:
        write_atomic(path, key)
    except OSError:
        pass


def stall_check() -> str:
    """The top backlog item without a verdict, and how long it has sat there.

    The top item is the first '- X1.' line that carries no verdict word, which
    is what a research run takes next. A blocked item has no verdict, so it
    stays the top item until it is done or rejected. A rejected or insufficient
    item is closed, and so are one marked Done and one the owner closed
    ("Closed <date> by owner: <reason>.", done_check.CLOSED_MARK). The line is
    appended to the health log either way, so the check running is visible,
    and a top item unchanged for six runs is posted as a stall.
    """
    import re
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from done_check import CLOSED_MARK  # stdlib only; one definition of the owner's mark
    except Exception:  # noqa: BLE001 - a broken import must not stop the hourly job; Done and verdicts still close
        CLOSED_MARK = None
    backlog = (ROOT / "research" / "backlog.md").read_text()
    top = ""
    for line in backlog.splitlines():
        if not re.match(r"^- [A-Z]{1,3}\d{1,3}[a-z]?\. ", line):
            continue
        closed = bool(re.search(r"\b(Done|Rejected|Insufficient|Admitted|Archived) \d{4}-\d{2}-\d{2}\b", line)
                      or (CLOSED_MARK and CLOSED_MARK.search(line)))
        if closed:
            continue
        top = line
        break
    item = top.split(".", 1)[0].lstrip("- ").strip()
    hlog = ROOT / "ops" / "health.log"
    prior = [ln for ln in (hlog.read_text(errors="replace").splitlines() if hlog.exists() else [])
             if "stall_check" in ln and f"item={item} " in ln] if item else []
    hour = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    if any(ln.startswith(hour) for ln in prior):
        return top  # counted once per hour: the scheduler (:05) and the hourly job (:40) both call this
    runs = len(prior) + 1
    log = ROOT / "ops" / "health.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with log.open("a") as fh:
        fh.write(f"{stamp} stall_check item={item} runs={runs} top={top[:60]}\n")
    if stall_due(runs):
        try:
            sys.path.insert(0, str(ROOT / "scripts"))
            import scheduler
            scheduler.post(f"stall: {item} has been the top backlog item for {runs} hourly checks")
        except Exception as exc:  # noqa: BLE001
            with log.open("a") as fh:
                fh.write(f"{stamp} stall_post_failed {exc}\n")
    return top


def main() -> None:
    supervised = ensure_supervisor()
    stall_check()
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    written = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        check = verify_panel(ROOT / "data" / "panel.csv", now)
    except ImportError as exc:  # this interpreter has no pandas: say so, repair ops/python_path, and do not take it
        # for a stale panel
        repaired = repair_interpreter()
        check = {"status": "FAIL", "age": None, "panel_end": None, "no_pandas": True, "interpreter_repair": repaired,
                 "summary": f"FAIL panel not read: {type(exc).__name__}: {str(exc)[:80]} under {sys.executable}; "
                            f"ops/python_path now: {repaired}; the job runs sh scripts/py scripts/hourly_health.py"}
    except Exception as exc:  # noqa: BLE001 - an unreadable panel (empty after a full disk, missing) is the stalest panel
        check = {"status": "FAIL", "age": None, "panel_end": None,
                 "summary": f"FAIL panel unreadable: {type(exc).__name__}: {str(exc)[:120]}"}
    print(check["summary"])
    reason = catch_up_reason(check, now)
    caught = catch_up(now, reason) if reason else None
    if check["status"] != "PASS":
        out = ROOT / "results" / f"{today}_hourly.json"
        payload = {
            "job": "hourly-health",
            "written_utc": written,
            "today": today,
            "verify_panel": check["summary"],
            "source_lag": check.get("source_lag") or {},
            "interpreter_repair": check.get("interpreter_repair"),
            "supervise": supervised,
            "catch_up_reason": reason,
            "catch_up": caught or ("not started: this interpreter cannot read the panel" if check.get("no_pandas")
                                   else "not needed: the failure is not age, a required blank or Coinalyze behind"),
            "status": "FAIL",
        }
        write_atomic(out, json.dumps(payload, indent=2))
        print(out)
        post_line(check, supervised, caught)
        sys.exit(1)

    import pandas as pd
    from regime_tester.heat import COMPONENTS, heat_score

    panel = check["panel"]
    scored = heat_score(panel)
    heat = scored["heat"].dropna()
    last_ts = heat.index[-1]
    prev_ts = heat.index[-2]
    heat_now = float(heat.iloc[-1])
    heat_prev_bar = float(heat.iloc[-2])

    legs = {}
    for name in COMPONENTS:
        series = scored[f"leg_{name}"].dropna()
        legs[name] = {"now": float(series.iloc[-1]), "prev": float(series.iloc[-2])}

    btc = panel["btc_price"].dropna()
    eth = panel["eth_price"].dropna()
    alt_cols = [c for c in panel.columns if c.endswith("_price") and c not in ("btc_price", "eth_price")]
    alt = panel[alt_cols].mean(axis=1).dropna() if alt_cols else pd.Series(dtype=float)
    ta = {
        "btc": last_ta(btc),
        "eth": last_ta(eth),
        "alt": last_ta(alt) if len(alt) else None,
        "alt_price_cols": alt_cols,
    }

    results_dir = ROOT / "results"
    prior_path = results_dir / f"{today}_hourly.json"
    prior = json.loads(prior_path.read_text()) if prior_path.exists() else {}
    if not prior:
        candidates = sorted(results_dir.glob("*_hourly.json"))
        if candidates:
            prior = json.loads(candidates[-1].read_text())
            prior["_source"] = str(candidates[-1].name)

    agrees = []
    if heat_now >= BAND:
        for asset, reading in (("btc", ta["btc"]), ("eth", ta["eth"]), ("alt", ta["alt"])):
            if not reading:
                continue
            slope = reading["slope_ma20"]
            if slope is not None and slope > 0:
                agrees.append({
                    "asset": asset,
                    "direction": "long",
                    "horizon_days": HORIZON,
                    "slope_ma20": slope,
                    "atr_regime": reading["atr_regime"],
                    "date": reading["date"],
                })

    payload = {
        "job": "hourly-health",
        "written_utc": written,
        "today": today,
        "panel_end": last_ts.date().isoformat(),
        "panel_prev": prev_ts.date().isoformat(),
        "panel_rows": int(len(panel)),
        "age_days": check["age"],
        "heat": heat_now,
        "heat_prev_bar": heat_prev_bar,
        "zone": zone(heat_now),
        "prev_bar_zone": zone(heat_prev_bar),
        "crossed_plus_0_4_vs_prev_bar": heat_prev_bar < BAND and heat_now >= BAND,
        "crossed_minus_0_4_vs_prev_bar": heat_prev_bar > -BAND and heat_now <= -BAND,
        "legs": legs,
        "ta": ta,
        "prior_run_written": prior.get("written_utc"),
        "prior_run_heat": prior.get("heat"),
        "prior_run_zone": prior.get("zone"),
        "prior_run_qualifying": prior.get("qualifying_setups"),
        "prior_run_file": prior.get("_source") or (prior_path.name if prior else None),
        "heat_delta_vs_prior_run": None if prior.get("heat") is None else heat_now - float(prior["heat"]),
        "crossed_plus_0_4_vs_prior_run": (
            None if prior.get("heat") is None else (float(prior["heat"]) < BAND and heat_now >= BAND)
        ),
        "crossed_minus_0_4_vs_prior_run": (
            None if prior.get("heat") is None else (float(prior["heat"]) > -BAND and heat_now <= -BAND)
        ),
        "oos_zone": heat_now >= BAND,
        "qualifying_setups": len(agrees),
        "qualifying": agrees,
        "setups_file": (ROOT / "signals" / "setups.md").exists(),
        "verify_panel": check["summary"],
        "verify_note": "scripts/verify_panel.py missing; checks run inside scripts/hourly_health.py",
        "source_lag": check.get("source_lag") or {},
        "catch_up_reason": reason,
        "catch_up": caught,
    }
    out = results_dir / f"{today}_hourly.json"
    write_atomic(out, json.dumps(payload, indent=2) + "\n")
    print(out)
    print(json.dumps({k: payload[k] for k in (
        "heat", "zone", "panel_end", "age_days", "qualifying_setups",
        "crossed_plus_0_4_vs_prior_run", "crossed_minus_0_4_vs_prior_run",
        "heat_delta_vs_prior_run", "prior_run_qualifying",
    )}))
    post_line(check, supervised, caught)


if __name__ == "__main__":
    main()

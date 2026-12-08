"""Hourly health. Reads panel. Writes results/<today>_hourly.json. Never writes panel.csv."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path("/opt/data/workspace/regime-tester")
sys.path.insert(0, str(ROOT))

from regime_tester.heat import COMPONENTS, heat_score
from regime_tester.ta import atr_regime, moving_average_structure

BAND = 0.4
HORIZON = 10
MAX_AGE = 2


def zone(value: float) -> str:
    if value >= BAND:
        return "hot"
    if value <= -BAND:
        return "cold"
    return "mid"


def verify_panel(path: Path, today: datetime) -> dict:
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
    trailing_blank = [
        c for c in numeric.columns if numeric[c].iloc[-1] != numeric[c].iloc[-1]
    ]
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
    return {
        "status": status,
        "summary": summary,
        "panel_end": end.date().isoformat(),
        "age": age,
        "rows": int(len(panel)),
        "dupes": dupes,
        "missing_days": missing_days,
        "trailing_blank_cols": trailing_blank,
        "nan_share_max": max(nan_share.values()) if nan_share else None,
        "panel": panel,
    }


def last_ta(price: pd.Series) -> dict:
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
    its working directory, so it runs from the repo root.
    """
    try:
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "procmgr.py"), "supervise"], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=180)
        lines = [ln for ln in ((p.stdout or "") + (p.stderr or "")).splitlines() if ln.strip()]
        line = lines[-1] if lines else f"supervise exit {p.returncode}"
    except Exception as exc:  # noqa: BLE001
        line = f"supervise failed: {exc}"
    health_log(f"ensure_supervisor {line}")
    print(line)
    return line


def catch_up(now: datetime) -> str:
    """When the panel is stale (more than MAX_AGE days) or unreadable, start scripts/recover.py --refresh in the
    background, at most once every six hours, and say what the previous background run ended with.

    recover.py pulls only the missing days through the committed scripts, rebuilds and pushes, holding a lock so two
    runs never overlap. It can take longer than a tool call lives, so it runs detached; its output is in
    ops/logs/recover.log, and a run that crashed shows as "no SUMMARY" with its last line instead of an old success.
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
            if p.returncode == 0:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(now.strftime("%Y-%m-%dT%H:%M:%SZ"))  # only after a start that worked
        except Exception as exc:  # noqa: BLE001
            line = f"recover not started: {exc}"
    health_log(f"catch_up {line}")
    print(line)
    return line


def post_line(check: dict, supervised: str, caught: str | None) -> None:
    """The one line the hourly job posts, decided here so the agent does not improvise. POST when the status,
    the panel end or the daemon picture changed, or a catch-up started; QUIET otherwise."""
    st = "OK" if check.get("status") == "PASS" else "FAIL"
    line = (f"STATUS {st} panel_end={check.get('panel_end')} age={check.get('age')}d "
            f"supervise={supervised} catch_up={caught or 'not needed'}")
    started = "started [" in supervised and "started []" not in supervised
    key = f"{st} {check.get('panel_end')}"
    path = ROOT / "ops" / "hourly_last_post"
    try:
        prev = path.read_text().strip() if path.exists() else ""
    except OSError:
        prev = ""
    post = key != prev or started or (caught or "").startswith("started")
    print(("POST " if post else "QUIET ") + line)
    try:
        path.write_text(key)
    except OSError:
        pass


def stall_check() -> str:
    """The top backlog item without a verdict, and how long it has sat there.

    The top item is the first '- X1.' line that carries no verdict word, which
    is what a research run takes next. A blocked item has no verdict, so it
    stays the top item until it is done or rejected. A rejected or insufficient
    item is closed, and so is one marked Done. The line is appended to the
    health log either way, so the check running is visible, and a top item
    unchanged for six runs is posted as a stall.
    """
    import re
    backlog = (ROOT / "research" / "backlog.md").read_text()
    top = ""
    for line in backlog.splitlines():
        if not re.match(r"^- [A-Z]{1,3}\d{1,3}[a-z]?\. ", line):
            continue
        closed = bool(re.search(r"\b(Done|Rejected|Insufficient|Admitted|Archived) \d{4}-\d{2}-\d{2}\b", line))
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
    except Exception as exc:  # noqa: BLE001 - an unreadable panel (empty after a full disk, missing) is the stalest panel
        check = {"status": "FAIL", "age": None, "panel_end": None,
                 "summary": f"FAIL panel unreadable: {type(exc).__name__}: {str(exc)[:120]}"}
    print(check["summary"])
    caught = None
    if check["status"] != "PASS" and (check.get("age") is None or check["age"] > MAX_AGE):
        caught = catch_up(now)
    if check["status"] != "PASS":
        out = ROOT / "results" / f"{today}_hourly.json"
        payload = {
            "job": "hourly-health",
            "written_utc": written,
            "today": today,
            "verify_panel": check["summary"],
            "supervise": supervised,
            "catch_up": caught or "not needed (the failure is not age)",
            "status": "FAIL",
        }
        out.write_text(json.dumps(payload, indent=2))
        print(out)
        post_line(check, supervised, caught)
        sys.exit(1)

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
    }
    out = results_dir / f"{today}_hourly.json"
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(out)
    print(json.dumps({k: payload[k] for k in (
        "heat", "zone", "panel_end", "age_days", "qualifying_setups",
        "crossed_plus_0_4_vs_prior_run", "crossed_minus_0_4_vs_prior_run",
        "heat_delta_vs_prior_run", "prior_run_qualifying",
    )}))
    post_line(check, supervised, None)


if __name__ == "__main__":
    main()

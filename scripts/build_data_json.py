"""Rebuild dashboard/data.json from the panel and raw series. No invented values.

Writes only the keys this script owns, through dashboard_io.update_keys, so the
keys other jobs own (internals, cycle, universe_rank, sweep, book) survive a
rebuild. Run only after verify_panel.py passes.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dashboard_io import update_keys  # noqa: E402
from regime_tester.derivatives import TENORS  # noqa: E402
from regime_tester.panel import venue_mean  # noqa: E402

ROOT = Path("/opt/data/workspace/regime-tester")
RAW = ROOT / "data" / "raw"
PANEL = ROOT / "data" / "panel.csv"
HEAT = ROOT / "reports" / "heat_data.json"
OUT = ROOT / "dashboard" / "data.json"
LEDGER = ROOT / "research" / "ledger.csv"
HORIZON = 10
# Coinalyze returns symbols it has no friendly name for as the raw exchange code,
# e.g. HYPEUSDT_PERP.A. Those arrays stopped updating on 2026-11-05 and were
# padded with nulls back to 2020: 70 percent of the file. Only mapped tokens ship.
TOKEN = re.compile(r"[A-Z0-9]{2,10}")

LABELS = {
    "btc_ret_30": ("BTC 30-day momentum", "How hard price has already been running"),
    "btc_vol_z90": ("BTC volatility z-score", "Realized volatility against its own trailing history"),
    "btc_trend_stretch": ("BTC trend stretch", "Distance of price from its 50-day average"),
    "eth_funding_z30": ("ETH funding z-score", "ETH perpetual funding against its trailing 30 days"),
    "basis_btc_z30": ("BTC basis z-score", "90-day annualized basis against its trailing 30 days"),
    "basis_gap_btc_eth": ("BTC vs ETH basis gap", "BTC basis relative to ETH basis"),
    "dispersion_14": ("Alt dispersion", "How far apart the alts moved over 14 days"),
}


def num(value):
    if value is None or value != value:
        return None
    return float(value)


def round_or_none(value, places):
    value = num(value)
    if value is None:
        return None
    return round(value, places)


def rows_by_day(rows):
    """(UTC day, row) for each row with a date; seconds or milliseconds."""
    for row in rows:
        if not isinstance(row, dict) or "date" not in row:
            continue
        stamp = int(row["date"])
        if stamp > 10_000_000_000:
            stamp //= 1000
        yield datetime.fromtimestamp(stamp, timezone.utc).date().isoformat(), row


def epoch_frame(rows, value_fn):
    out = {}
    for day, row in rows_by_day(rows):
        out[day] = value_fn(row)
    return out


def load_list(pattern):
    """Rows of every raw file the pattern matches.

    A <stem>_v.json (scripts/laevitas_refresh.py's daily basis, OI-weighted
    funding and realized vol) is read last, so where one value per day is kept,
    its row is the one kept on a day an older file also has.
    """
    rows = []
    for path in sorted(RAW.glob(pattern), key=lambda p: (p.stem.endswith("_v"), p.name)):
        payload = json.loads(path.read_text())
        if isinstance(payload, list):
            rows.extend(payload)
        elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
            rows.extend(payload["items"])
    return rows


def coinalyze(blob, field, extra=None):
    """Read one field per bar, or the sum of two when extra is given.

    Liquidation bars carry long and short separately. A series named liq_ is
    the total, so it sums both rather than keeping only the longs.
    """
    frames = {}
    for path in sorted(RAW.glob(blob)):
        payload = json.loads(path.read_text())
        inverse = {v: k for k, v in payload.get("symbols", {}).items()}
        for series in payload.get("data", []):
            token = inverse.get(series["symbol"], series["symbol"])
            column = frames.setdefault(token, {})
            for bar in series.get("history", []):
                stamp = int(bar["t"])
                day = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
                value = num(bar.get(field))
                if extra:
                    other = num(bar.get(extra))
                    value = (value or 0) + (other or 0) if value is not None or other is not None else None
                column[day] = value
    return frames


def venue_basis(rows):
    """Daily basis, the mean across venues of venue-shaped rows only (regime_tester.panel.venue_mean).

    The tenor-curve rows saved under the same stem for 2026-11-05..11-28 are a
    different quantity: they are skipped, so they cannot blank or replace a
    venue row for their day.
    """
    out = {}
    for day, row in rows_by_day(rows):
        value = venue_mean(row)
        if value is not None:
            out[day] = value
    return out


def tenor_mean(rows):
    """Mean of numeric tenor keys. A date-only row is a gap, not a zero."""

    def value(row):
        vals = [v for k, v in row.items() if k != "date" and isinstance(v, (int, float))]
        if not vals:
            return None
        return sum(vals) / len(vals)

    return epoch_frame(rows, value)


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def atm_iv_sources(asset):
    """ATM IV rows from both stems: laevitas_refresh's refills, then the daily history.

    laevitas_refresh writes atm_iv_<asset>_gap.json; the older daily files are
    atmiv_<asset>_*.json and end 2026-11-28. atm_iv_<asset>_* is never globbed:
    it also matches the 2024-25 hourly _p and _t files.
    """
    return load_list(f"atm_iv_{asset}_gap.json"), load_list(f"atmiv_{asset}_*.json")


def atm_iv(asset):
    """Daily ATM IV, the mean over the tenors both sources carry.

    The chart and the data_health row both read this. Averaging every numeric
    key would shift the level on the first refill day if the sources carry
    different tenors, so only TENORS present in both count (in one, when only
    one source exists). Sources with no tenor in common are not spliced: the
    refills stay out and the series ends where the daily files end. The daily
    files win a day both have; a row with no value is a gap and does not blank
    a value already read for that day.
    """
    gap, daily = atm_iv_sources(asset)

    def tenors(rows):
        return {k for row in rows if isinstance(row, dict) for k in TENORS if _numeric(row.get(k))}

    new, old = tenors(gap), tenors(daily)
    if new and old and not new & old:
        gap, new = [], set()
    shared = sorted(new & old if new and old else new | old)
    out = {}
    for day, row in rows_by_day(gap + daily):
        vals = [row[k] for k in shared if _numeric(row.get(k))]
        if vals:
            out[day] = sum(vals) / len(vals)
    return out


def align(dates, mapping):
    return [None if mapping.get(day) is None else mapping[day] for day in dates]


def latest_results(suffix):
    """Newest results/<date>_<suffix>.json, by the date in the name."""
    files = sorted((ROOT / "results").glob(f"*_{suffix}.json"))
    return files[-1] if files else None


def factor_rows(heat):
    latest = latest_results("independent")
    if latest is None:
        return []
    payload = json.loads(latest.read_text())
    factors = payload["factors"]
    learned = {row["name"]: row["weight"] for row in heat["learned_weights"]}
    active = [row["name"] for row in heat["components"]]
    weight = round(1 / len(active), 4) if active else 0
    legs = heat.get("legs", {})
    rows = []
    for name, block in factors.items():
        btc = block.get("btc_price", {}).get("test", {})
        alt = block.get("alt_price", {}).get("test", {})
        sign_holds = (
            btc.get("spread_pct", 0) > 0 and alt.get("spread_pct", 0) > 0
        )
        label, measures = LABELS.get(name, (name, name))
        last_leg = legs.get(name, [None])[-1] if name in legs else None
        rows.append({
            "name": name,
            "label": label,
            "measures": measures,
            "weight": weight if name in active else 0,
            "learned": learned.get(name),
            "value": last_leg,
            "oos_btc": btc.get("spread_pct"),
            "oos_alt": alt.get("spread_pct"),
            "n": btc.get("independent_n"),
            "sign_holds": bool(sign_holds),
            "status": "active" if name in active else "dropped",
            "source": latest.name,
        })
    return rows


def _laevitas_span(stem):
    """Newest bar and day count across the daily files of one Laevitas series.

    The _p and _t files are hourly windows of the same series (data/INVENTORY.md);
    counting them made the row count hourly. Days, not rows: laevitas_refresh's
    <stem>_v.json overlaps the older files, and a day in both counts once. For
    basis only venue-shaped rows count; the tenor-curve rows are not the series.
    """
    newest, days = 0, set()
    for path in RAW.glob(f"{stem}_*.json"):
        if re.search(r"_[pt]\d+$", path.stem):
            continue
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        rows = payload if isinstance(payload, list) else []
        for row in rows:
            if not isinstance(row, dict) or (stem.startswith("basis_") and venue_mean(row) is None):
                continue
            stamp = row.get("date")
            if isinstance(stamp, (int, float)):
                seconds = int(stamp) // 1000 if stamp > 10_000_000_000 else int(stamp)
                newest = max(newest, seconds)
                days.add(seconds // 86_400)
    return newest, len(days)


def liq_note():
    """The coverage note, read from data/COVERAGE.md so the page and the file agree.

    A missing file or a file that does not mention the series yields an empty
    note, which the test rejects.
    """
    path = ROOT / "data" / "COVERAGE.md"
    try:
        text = path.read_text().strip()
    except OSError:
        return ""
    return text if "liq_BTC" in text else ""


# name, source, venue, raw file (Coinalyze) or stem (Laevitas), shipped series key
HEALTH = [
    ("BTC, ETH, alt OHLCV", "Coinalyze", "Binance", "coinalyze_ohlcv-history.json", "btc"),
    ("Funding", "Coinalyze", "Binance", "coinalyze_funding-rate-history.json", "btc_funding"),
    ("Open interest", "Coinalyze", "Binance", "coinalyze_open-interest-history.json", "oi_BTC"),
    ("Liquidations", "Coinalyze", "Binance", "coinalyze_liquidation-history.json", "liq_BTC"),
    ("Long/short ratio", "Coinalyze", "Binance", "coinalyze_long-short-ratio-history.json", "lsr_BTC"),
    ("Risk reversal 25d", "Laevitas", "Deribit", "rr_btc", "rr_btc"),
    ("Skew 25d", "Laevitas", "Deribit", "skew_btc", "skew_btc"),
    ("ATM IV", "Laevitas", "Deribit", "atm_iv_btc", "atm_iv_btc"),
    ("DVOL", "Laevitas", "Deribit", "dvol_btc", "dvol_btc"),
    ("Basis 90d", "Laevitas", "cross-venue", "basis_btc", "basis_btc"),
    ("OI-weighted funding", "Laevitas", "cross-venue", "oiw_funding_btc", "oiw_funding_btc"),
    ("Realized vol", "Laevitas", "aggregate spot", "rv_btc", "rv_btc"),
]
# A series with no committed puller, and since when: a fact about the code, so it is its own field. Basis,
# OI-weighted funding and realized vol had none from 2026-11-28 (the old LLM daily refresh pulled them through MCP)
# until scripts/laevitas_refresh.py took them on (backlog N10), so none is listed now.
NO_PULLER = {}


def _coinalyze_span(filename):
    """Newest bar and bar count across every series of one Coinalyze file; (0, 0) when unreadable."""
    try:
        payload = json.loads((RAW / filename).read_text())
    except (OSError, json.JSONDecodeError):
        return 0, 0
    newest, count = 0, 0
    for series in payload.get("data", []):
        history = series.get("history") or []
        count += len(history)
        if history:
            newest = max(newest, history[-1]["t"])
    return newest, count


def _last_day(dates, values):
    """The last date whose shipped value is not null."""
    for day, value in zip(reversed(dates), reversed(values or [])):
        if value is not None:
            return day
    return None


def data_health(dates, series=None):
    """One row per source: the last day shipped, the newest raw day and a status.

    With series (what data.json ships), last is the series' own last non-null
    day, so a stale chart cannot sit beside a fresh health date; raw_last is
    the newest bar on disk. Without series, last is the raw day. Status: lag
    when last is before the panel end, ahead when the raw data runs past the
    panel end (the panel waits on another input), ok otherwise.
    """
    panel_end = dates[-1]
    rows = []
    for name, source, venue, filename, key in HEALTH:
        if key == "atm_iv_btc":
            gap, daily = atm_iv_sources("btc")
            raw_last, count = max(atm_iv("btc"), default=None), len(gap) + len(daily)
        else:
            newest, count = _laevitas_span(filename) if source == "Laevitas" else _coinalyze_span(filename)
            raw_last = datetime.fromtimestamp(newest, timezone.utc).date().isoformat() if newest else None
        last = raw_last if series is None else _last_day(dates, series.get(key))
        if last is None or last < panel_end:
            status = "lag"
        elif raw_last is not None and raw_last > panel_end:
            status = "ahead"
        else:
            status = "ok"
        rows.append({
            "series": name,
            "source": source,
            "venue": venue,
            "last": last,
            "raw_last": raw_last,
            "rows": count,
            "status": status,
            "producer": NO_PULLER.get(key, ""),
            "note": liq_note() if name == "Liquidations" else "",
        })
    return rows


# The research job's one-line note per run ("2026-12-11 N0: ..."), written under the last heading with no heading
# of its own
NOTE_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) [A-Z][A-Za-z0-9]*:.*(?:\n|$)", re.M)


def research_rows():
    """The last 30 log entries in file order, newest first.

    An entry is a '## ' heading with the text under it, or a one-line dated note. A note is its own row (what is
    the line, why is empty) and is cut out of the heading above it, which used to swallow it into its body and cut
    it at 600 characters, so the newest notes never showed.
    """
    text = (ROOT / "research" / "log.md").read_text()
    heads = list(re.finditer(r"^## (.+)$", text, re.M))
    entries = []
    for i, match in enumerate(heads):
        start = match.end()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = NOTE_LINE.sub("", text[start:end]).strip().replace("\n", " ")
        title = match.group(1)
        date = title[:10]
        entries.append((match.start(), {
            "date": date,
            "decision": (decision_of(title)
                         or decision_of(body[:600], prereg="verdict" not in title.lower())
                         or "note"),
            "what": title,
            "why": body[:600],
        }))
    for note in NOTE_LINE.finditer(text):
        line = note.group(0).strip()
        entries.append((note.start(), {"date": note.group(1), "decision": decision_of(line) or "note",
                                       "what": line, "why": ""}))
    rows = [row for _, row in sorted(entries, key=lambda entry: entry[0])]
    return list(reversed(rows[-30:]))


VERDICTS = {
    "admitted": r"\badmit(?:s|ted)?\b",
    "rejected": r"\breject(?:s|ed)?\b|\bclosed\b",
    "insufficient": r"\binsufficient\b",
    "void": r"\bvoid(?:ed)?\b",
}
NEGATED = re.compile(r"\b(?:nothing (?:is|was) |not |no |never |none (?:is|was) )(?=admit|reject|insufficient|void)")
OPS = re.compile(r"refresh|heartbeat|backfill|\bpull\b|daemon|row count|hourly")


def decision_of(text, prereg=True):
    """The first verdict word in a log entry, or None. Negated words ("nothing is admitted") don't count."""
    lower = text.lower()
    if prereg and re.search(r"pre-?regist", lower[:120]):
        return "prereg"
    lower = NEGATED.sub("NEG ", lower)
    hits = [(m.start(), name) for name, pattern in VERDICTS.items()
            for m in [re.search(pattern, lower)] if m and lower[max(0, m.start() - 4):m.start()] != "NEG "]
    if hits:
        return min(hits)[1]
    if OPS.search(lower[:120]):
        return "ops"
    return None


def backlog_rows():
    """Every open item from the top of backlog.md down to the completed list.

    The agent works top-down, and the items it takes next (X1, P1, L-items, the
    audit's A-block) sit above "## Queue", so reading only that section hid them.
    Items are "- X1. text" bullets or "4. text" lines; a repeated id keeps its
    first, highest occurrence.
    """
    text = (ROOT / "research" / "backlog.md").read_text()
    stop = min([i for i in (text.find("\nCompleted,"), text.find("\n## Pass rules")) if i >= 0] or [len(text)])
    rows, seen, section = [], set(), ""
    for line in text[:stop].splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        bullet = re.match(r"^- ([A-Z]{1,3}\d{1,3}[a-z]?)\.\s+(.*)", line)
        numbered = re.match(r"^(\d{1,3})\.\s+(.*)", line)
        if not (bullet or numbered):
            continue
        item = backlog_item(f"{bullet.group(1)}. {bullet.group(2)}" if bullet else numbered.group(2),
                            numbered.group(1) if numbered else len(rows) + 1)
        if numbered and item["id"] == numbered.group(1):
            # a plain numbered line; prefix the section so "Queue 4" and "Next ten 4" differ
            item["id"] = f"{section[:1]}{numbered.group(1)}" if section else numbered.group(1)
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        item["section"] = section
        rows.append(item)
    return rows


def backlog_item(text, position):
    """The page reads id, title, status. The backlog line is free text, so parse it.

    Status comes only from an explicit "Verdict <date>: <word>" phrase, never from
    a verdict word used in passing ("the admitted momentum factor").
    """
    head = re.match(r"([A-Z]{1,3}\d{1,3}[a-z]?)\b[,.:]?\s*(.*)", text)
    item_id, rest = (head.group(1), head.group(2)) if head else (str(position), text)
    sentences = re.split(r"(?<=[.!?])\s", rest)
    title = sentences[0]
    if len(title) < 25 and len(sentences) > 1:
        title = title + " " + sentences[1]
    lower = text.lower()
    said = re.search(r"verdict(?:\s+\d{4}-\d{2}-\d{2})?\s*:\s*([a-z]+)", lower)
    if said:
        word = said.group(1)
        status = word if word in ("admitted", "rejected", "insufficient", "void") else "done"
    elif re.search(r"\bdone(?:\s+20\d\d-\d\d-\d\d)?\s*:", lower):
        status = "done"
    elif re.search(r"not yet scored|pre-?registered", lower):
        status = "prereg"
    elif re.search(r"\bblocked\b|\bon hold\b", lower):
        status = "blocked"
    else:
        status = "queued"
    return {"id": item_id, "title": title[:200], "status": status, "verdict": text[:600]}


HOLDOUT_PASSED = False

# name, series key, unit, decimals, what it reads as
DERIVATIVES = {
    "BTC": [
        ("DVOL", "dvol_btc", "vol pts", 1, "Deribit 30-day implied vol index"),
        ("ATM implied vol", "atm_iv_btc", "vol pts", 1, "mean across tenors"),
        ("Realized vol", "rv_btc", "vol pts", 1, "mean across windows"),
        ("Implied minus realized", "vrp_btc", "vol pts", 1, "positive: options price more movement than is happening"),
        ("Skew", "skew_btc", "vol pts", 1, "Laevitas skew, mean across tenors"),
        ("25d risk reversal", "rr_btc", "vol pts", 1, "calls minus puts; negative means puts bid"),
        ("Basis, annualized", "basis_btc", "%", 2, "90-day tenor, mean across venues"),
        ("Funding, Binance", "btc_funding", "% / 8h", 4, "daily close of the perp funding rate"),
        ("Funding, OI-weighted", "oiw_funding_btc", "% / 8h", 4, "cross-venue"),
    ],
    "ETH": [
        ("DVOL", "dvol_eth", "vol pts", 1, "Deribit 30-day implied vol index"),
        ("ATM implied vol", "atm_iv_eth", "vol pts", 1, "mean across tenors, history from 2025-10"),
        ("Realized vol", "rv_eth", "vol pts", 1, "history from 2024-10"),
        ("Implied minus realized", "vrp_eth", "vol pts", 1, "positive: options price more movement than is happening"),
        ("Skew", "skew_eth", "vol pts", 1, "Laevitas skew, mean across tenors"),
        ("25d risk reversal", "rr_eth", "vol pts", 1, "calls minus puts; negative means puts bid"),
        ("Basis, annualized", "basis_eth", "%", 2, "90-day tenor, mean across venues"),
        ("Funding, Binance", "eth_funding", "% / 8h", 4, "daily close of the perp funding rate"),
        ("Funding, OI-weighted", "oiw_funding_eth", "% / 8h", 4, "cross-venue"),
    ],
}


def reading(values, dates, window=365):
    """Latest value, 1d and 7d change, percentile in the trailing year, last 30 points."""
    points = [(d, v) for d, v in zip(dates, values) if v is not None]
    if not points:
        return None
    last_day, last = points[-1]
    by_day = dict(points)

    def back(days):
        day = (pd.Timestamp(last_day) - pd.Timedelta(days=days)).date().isoformat()
        prior = by_day.get(day)
        return None if prior is None else last - prior

    year_start = (pd.Timestamp(last_day) - pd.Timedelta(days=window)).date().isoformat()
    year = [v for d, v in points if d > year_start]
    return {
        "value": last,
        "as_of": last_day,
        "chg_1d": back(1),
        "chg_7d": back(7),
        "pct_1y": sum(1 for v in year if v <= last) / len(year) if len(year) >= 60 else None,
        "spark": [v for _, v in points[-30:]],
    }


def derivatives_block(series, dates):
    vrp = {}
    for asset in ("btc", "eth"):
        iv, rv = series.get(f"dvol_{asset}"), series.get(f"rv_{asset}")
        if iv and rv:
            vrp[f"vrp_{asset}"] = [None if a is None or b is None else a - b for a, b in zip(iv, rv)]
    assets = {}
    for asset, rows in DERIVATIVES.items():
        out = []
        for name, key, unit, places, note in rows:
            values = series.get(key) if key in series else vrp.get(key)
            got = reading(values, dates) if values else None
            if not got:
                continue
            got = {k: (round(v, places + 2) if isinstance(v, float) else v) for k, v in got.items()}
            got["spark"] = [round(v, places + 2) for v in got["spark"]]
            out.append({"name": name, "key": key, "unit": unit, "decimals": places, "note": note, **got})
        assets[asset] = out
    return {"as_of": dates[-1], "assets": assets,
            "note": "Readings, not signals. None of these has passed the holdout as a predictor."}


def score_ledger(rows, dates, btc, horizon=HORIZON):
    """Each forecast scored against the BTC return over the NEXT horizon days.

    ledger.csv's realized_10d column held the trailing 10-day return, so the
    page compared each forecast with the move that had already happened. Here
    the forward return is taken from the price series itself, and it stays null
    until the horizon has passed.
    """
    index = {day: i for i, day in enumerate(dates)}
    out = []
    for row in rows:
        day = row["date"]
        forecast = num(row.get("forecast_10d"))
        i = index.get(day)
        realized = None
        if i is not None and i + horizon < len(btc) and btc[i] and btc[i + horizon]:
            realized = (btc[i + horizon] / btc[i] - 1) * 100
        hit = None
        if realized is not None and forecast is not None and forecast != 0:
            hit = (forecast > 0) == (realized > 0)
        out.append({
            "date": day,
            "heat": round_or_none(row.get("heat"), 4),
            "forecast": None if forecast is None else round(forecast * 100, 4),
            "realized": round_or_none(realized, 4),
            "matures": None if i is None else (pd.Timestamp(day) + pd.Timedelta(days=horizon)).date().isoformat(),
            "hit": hit,
        })
    return out


def job_line(now, panel_end):
    """Status from the panel's actual age, not a hard-coded 'OK age=1d'.

    OK only at one day: yesterday's close is the newest a daily panel can have. Two days is LAG (the top bar's dot
    is amber then, and this line said OK), more is STALE.
    """
    age = (datetime.fromisoformat(now[:10]) - datetime.fromisoformat(panel_end)).days
    status = "OK" if age <= 1 else "LAG" if age == 2 else "STALE"
    return {
        "name": "regime-daily-refresh",
        "last_run": now,
        "status": status,
        "age_days": age,
        "line": f"STATUS {status} regime-daily-refresh panel_end={panel_end} age={age}d",
    }


def headline(dates, heat, forecast):
    """The regime and forecast blocks for the panel's last day.

    Heat is scored only through the last day its inputs exist, so the panel can
    end on a day with no score. Then the score, the zone and the reliable flag
    are all null; the zone used to fall through to 'middle' for a day that was
    never scored. scored_through names the last day that was.
    """
    heat_now = heat[-1]
    heat_week = next((v for v in reversed(heat[:-7]) if v is not None), None)
    if heat_now is None:
        zone = None
    else:
        zone = "hot" if heat_now >= 0.4 else "cold" if heat_now <= -0.4 else "middle"
    regime = {
        "score": round(heat_now, 2) if heat_now is not None else None,
        "hot": 0.4,
        "cold": -0.4,
        "label": "Momentum and volatility, four factors",
        "change_7d": None if heat_now is None or heat_week is None else round(heat_now - heat_week, 4),
        "zone": zone,
        "scored_through": _last_day(dates, heat),
        "validated": False,
        "note": ("Context, not a signal. The four-factor score and its hot zone failed the "
                 "three-period holdout (log.md, 2026-10-29 to 11-01): t 1.39 on BTC, n=25, "
                 "and the hot-zone mean rests on 2020 and 2024."),
    }
    outlook = {
        "btc_10d": forecast[-1],
        # Reliable needs both an elevated zone and a holdout that passed. The
        # holdout failed, so this stays false until a results file says otherwise.
        "reliable": None if zone is None else bool(zone == "hot" and HOLDOUT_PASSED),
        "zone_hit_rate": None,
        "zone_n": None,
        "note": "Rolling two-year regression of BTC 10-day return on the four factors. Not validated out of sample.",
    }
    return regime, outlook


def laevitas_series() -> dict:
    """The Laevitas series by day, as the charts ship them. The panel's basis columns replace basis_btc and
    basis_eth afterwards; venue_basis gives the same quantity, so a panel without them cannot bring the
    tenor-curve rows back."""
    return {
        "basis_btc": venue_basis(load_list("basis_btc*.json")),
        "basis_eth": venue_basis(load_list("basis_eth*.json")),
        "oiw_funding_btc": epoch_frame(load_list("oiw_funding_btc*.json"), lambda r: num(r.get("funding"))),
        "oiw_funding_eth": epoch_frame(load_list("oiw_funding_eth*.json"), lambda r: num(r.get("funding"))),
        "rv_btc": tenor_mean(load_list("rv_btc_*.json")),
        "rv_eth": tenor_mean(load_list("rv_eth_*.json")),
        "dvol_btc": epoch_frame(load_list("dvol_btc_*.json"), lambda r: num(r.get("dvol"))),
        "dvol_eth": epoch_frame(load_list("dvol_eth_*.json"), lambda r: num(r.get("dvol"))),
        "skew_btc": tenor_mean(load_list("skew_btc_*.json")),
        "skew_eth": tenor_mean(load_list("skew_eth_*.json")),
        "atm_iv_btc": atm_iv("btc"),
        "atm_iv_eth": atm_iv("eth"),
        "rr_btc": tenor_mean(load_list("rr_btc_*.json")),
        "rr_eth": tenor_mean(load_list("rr_eth_*.json")),
    }


def main() -> None:
    panel = pd.read_csv(PANEL, index_col=0, parse_dates=True)
    panel.index = pd.to_datetime(panel.index, utc=True)
    heat = json.loads(HEAT.read_text())
    heat_by_date = dict(zip(heat["dates"], heat["heat"]))
    pred_by_date = dict(zip(heat["dates"], heat["predicted"]))
    leg_by_date = {
        name: dict(zip(heat["dates"], values))
        for name, values in heat["legs"].items()
    }

    dates = [ts.date().isoformat() for ts in panel.index]
    price = coinalyze("coinalyze_ohlcv-history.json", "c")
    funding = coinalyze("coinalyze_funding-rate-history.json", "c")
    oi = coinalyze("coinalyze_open-interest-history.json", "c")
    liq = coinalyze("coinalyze_liquidation-history.json", "l", extra="s")
    lsr = coinalyze("coinalyze_long-short-ratio-history.json", "r")

    series = {"date": dates}
    def named(frames):
        return {t: m for t, m in frames.items() if TOKEN.fullmatch(t)}

    for token, mapping in named(price).items():
        key = "btc" if token == "BTC" else "eth" if token == "ETH" else f"price_{token}"
        series[key] = [round_or_none(v, 4) for v in align(dates, mapping)]
    for token, mapping in named(funding).items():
        if f"{token.lower()}_funding" in panel.columns:
            continue  # btc_funding and eth_funding come from the panel, same values
        series[f"funding_{token}"] = [round_or_none(v, 6) for v in align(dates, mapping)]
    for token, mapping in named(oi).items():
        series[f"oi_{token}"] = [round_or_none(v, 0) for v in align(dates, mapping)]
    for token, mapping in named(liq).items():
        series[f"liq_{token}"] = [round_or_none(v, 0) for v in align(dates, mapping)]
    for token, mapping in named(lsr).items():
        series[f"lsr_{token}"] = [round_or_none(v, 4) for v in align(dates, mapping)]

    for name, mapping in laevitas_series().items():
        series[name] = [round_or_none(v, 4) for v in align(dates, mapping)]

    for column in panel.columns:
        if column in ("btc_price", "eth_price"):
            continue
        series[column] = [round_or_none(v, 6) for v in panel[column]]

    series["heat"] = [round_or_none(heat_by_date.get(day), 4) for day in dates]
    series["forecast_btc_10d"] = [
        None if pred_by_date.get(day) is None else round(float(pred_by_date[day]) * 100, 4)
        for day in dates
    ]
    series["factors"] = {
        name: [round_or_none(leg_by_date[name].get(day), 4) for day in dates]
        for name in leg_by_date
    }

    length = len(dates)
    bad = [key for key, value in series.items() if key != "factors" and len(value) != length]
    bad += [name for name, value in series["factors"].items() if len(value) != length]
    if bad:
        raise SystemExit(f"length mismatch {bad}")

    last = dates[-1]
    regime, outlook = headline(dates, series["heat"], series["forecast_btc_10d"])
    ledger_rows = []
    if LEDGER.exists():
        frame = pd.read_csv(LEDGER)
        ledger_rows = score_ledger(
            [{"date": str(r["date"])[:10], "heat": r.get("heat"), "forecast_10d": r.get("forecast_10d")}
             for _, r in frame.iterrows()],
            dates, series["btc"])

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "generated_at": now,
        "panel_end": last,
        "regime": regime,
        "forecast": outlook,
        "series": series,
        "factors": factor_rows(heat),
        "alt_ranking": [],
        "alt_ranking_note": "No cross-sectional ranking model exists yet.",
        "setups": [],
        "setups_note": "Scanner did not qualify a setup on this bar.",
        "ledger": {"rows": ledger_rows},
        "data_health": data_health(dates, series),
        "research": research_rows(),
        "backlog": backlog_rows(),
        "jobs": [job_line(now, last)],
    }
    # series is replaced whole, so macro_pull's series.macro_* would vanish until it runs again; update_keys copies
    # them over from the file under its lock, re-aligned by date (a new day is null until macro_pull writes it)
    update_keys(OUT, payload, stamp=now, keep_series_prefix="macro_")
    print(f"wrote {OUT} bytes {OUT.stat().st_size} panel_end {last} series {len(series) - 1} dates {length}")


if __name__ == "__main__":
    main()

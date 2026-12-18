"""Alt long/short board: the pre-registered ranking (research/outside/ALT_LS_PREREG.md), its weekly ledger and its
measured history. Writes dashboard/keys/ls_board.json (the assembler copies it into data.json), appends each week's
lists to results/ls_ledger.csv once (frozen at the first write, see update_ledger; in xs mode that write waits for
Monday's bars and funding, see not_listed_yet, and the run then ends with a LEDGER-WAIT line), and writes a stamped
results file through write_result when regime_tester is importable.

Rule (fixed before any number was computed, see the pre-registration):
  universe   names in data/panel_xs with 365 closes, crypto only, liquid AT EACH DATE (point in time, so the history
             carries no survivorship): trailing 30-day median volume_usd >= $15M and oi_usd >= $20M where the file
             carries oi_usd (amended 2026-12-08 before the first xs run: the first draft used today's universe.csv for
             every past date, which would have kept only today's survivors in the history)
  funding    converted at load to a fraction per day: the dashboard series are percent per 8h, the xs panel is the
             daily sum of settlements (A1, 2026-11-20 rewrote panel_xs funding from data/funding_sum); the percentile is
             scale-free, the carry and the displayed bps are not. The units line in the output says which was assumed
  signal     rs30 = 30-day return minus BTC's 30-day return, at the close
  crowding   fund_pct = trailing-365-day percentile of the funding rate, read from a funding reading dated at most
             FUND_MAX_AGE_DAYS (3) days before the list's date (amended 2026-12-17 by owner decision, from the first
             week listed after the change; see RULE_CHANGES). A name without one gets fund_pct null and is not
             excluded, as a name with no funding never was; its row says why (fund_note)
  longs      top decile by rs30 with fund_pct < 0.8 (not crowded)
  shorts     bottom decile by rs30 with fund_pct > 0.2 (not already washed out)
  hold       entered at the next close after the Monday close, equal weight, held 7 days; costs 30 bps round trip per
             name plus funding carry by side
  history    every Monday with 365 days behind it: top minus bottom decile forward 7-day relative return, filtered and
             unfiltered, train <= 2024-06-30 / validation 2024-07-01..2025-12-31 / test 2026, weekly rows so the t is
             on non-overlapping observations. Each Monday uses the funding filter in force that week: the reading of
             any age up to 2026-12-17, the 3-day cut after it (past weeks unchanged), and those past weeks read the
             funding that was on file then, without the cells panel_xs_funding.py filled later (FUND_FILLED);
             history.cut_every_week has the same weeks with the cut on every Monday

Usage: python scripts/alt_ls_board.py [--mode xs|dashboard] [--asof YYYY-MM-DD]
  xs         Hermes's point-in-time panel (data/panel_xs/<venue>_<SYMBOL>USDT.csv with date, close, funding_rate, ...)
  dashboard  the 18-alt dashboard series in dashboard/data.json (the fallback used for the first run off the box)

Exit 0 when the stamped result is written. When write_result fails, the dashboard key is still written, the
record goes to results/<date>_ls_board.unstamped.json with its unstamped_reason, the reason is printed, and the
exit is 3, so recover records the step as failed instead of OK.
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
PANEL = os.path.join(ROOT, "data", "panel_xs")
UNIVERSE = os.path.join(ROOT, "data", "universe.csv")
DASH = os.path.join(ROOT, "dashboard", "data.json")
KEY = os.path.join(ROOT, "dashboard", "keys", "ls_board.json")
LEDGER = os.path.join(ROOT, "results", "ls_ledger.csv")
PERIODS = {"train": (None, "2024-06-30"), "validation": ("2024-07-01", "2025-12-31"), "test": ("2026-01-01", None)}
COST_RT = 0.003  # 30 bps round trip per name, the alt tier
HOLD = 7
# Owner decision 2026-12-17: the crowding filter reads only a funding reading dated at most this many days before the
# list's date. The 2026-12-17 audit found fund_pct identical for every name on the 2026-12-07, 2026-12-14 and
# 2026-12-16 lists and fund_bps_day null on every row: the percentile ranked the last value on file however old it was.
# The code says why: no committed writer had extended funding_rate on data/panel_xs since the A1 rewrite of 2026-11-20
# (scripts/probe_panel_xs_funding.py reads where each file's funding ends). A name without a fresh reading gets fund_pct
# NaN, which select() already treats as not crowded and not washed out. Weeks already in results/ls_ledger.csv keep the
# lists they were written with, and history keeps the old reading on Mondays up to FUND_CUT_DATE.
FUND_MAX_AGE_DAYS = 3
FUND_CUT_DATE = "2026-12-17"  # the decision: lists of Mondays after it use the cut; earlier weeks stay as they were
# {panel file name: dates up to FUND_CUT_DATE that scripts/panel_xs_funding.py filled after the decision}, written by it
# before it fills a cell; box state, gitignored, beside the panel it describes. frozen_funding empties those cells again
# for the past weeks, or the fill would give them fresh readings and move their baskets, carry and the published record
FUND_FILLED = os.path.join(ROOT, "ops", "panel_xs_funding_filled.json")
FUND_RULE = f"max_age_{FUND_MAX_AGE_DAYS}d"  # the ledger's fund_rule on rows listed under the cut; empty before it
RULE_CHANGES = [{
    "date": FUND_CUT_DATE, "rule": FUND_RULE,
    "text": (f"fund_pct reads only a funding reading dated at most {FUND_MAX_AGE_DAYS} days before the list's date "
             "(owner decision 2026-12-17). Before, it ranked the last funding value on file however old it was: the "
             "2026-12-17 audit found fund_pct the same for every name on the 2026-12-07, 2026-12-14 and 2026-12-16 "
             "lists, because nothing had extended the funding column since 2026-11-20. A name without a fresh reading "
             "has fund_pct null and is not excluded; its row says why (fund_note). From the next week's basket on; "
             "earlier weeks keep their lists (fund_rule empty in results/ls_ledger.csv) and their history rows."),
}]
# fund_rule, appended last like listed_at, so no column moves: empty on rows listed before 2026-12-17's cut
LEDGER_FIELDS = ["week", "side", "symbol", "rs30", "fund_pct", "rel_ret_7d", "abs_ret_7d", "filled_at", "listed_at",
                 "fund_rule"]
# Rows written after their week's entry close, kept in results/ls_ledger.csv as the record of what happened and never
# filled or scored. (week, side, symbol):
#   2026-12-14 long RIVER: appended on 2026-12-17 (commit 1b92cf6) by a recompute of Monday 2026-12-14 after the
#   week's list was first written on 2026-12-15 (commit 565445d) and after its 2026-12-15 entry close; refilled
#   panel_xs rows had made RIVER eligible. Since then a week's list is frozen at its first write (update_ledger).
LATE = {("2026-12-14", "long", "RIVER")}
TRADFI = re.compile(r"^(XYZ:|.*(SPX|SP500|NDX|GOLD|XAU|XAG|OIL|CL|NATGAS|TSLA|NVDA|AAPL|MSTR|COIN|HOOD|AMZN|GOOG|META|EUR|GBP|JPY)$)")


def is_crypto(symbol):
    try:
        from universe_rank import is_crypto as _ic  # Hermes's own denylist when present
        return _ic(symbol)
    except Exception:
        return not TRADFI.match(symbol)


def load_xs():
    """Close, funding and OI matrices from data/panel_xs; one column per symbol (venue dropped, first file wins)."""
    closes, fundings, ois, vols, files = {}, {}, {}, {}, []
    for path in sorted(glob.glob(os.path.join(PANEL, "*.csv"))):
        name = os.path.basename(path)[:-4]
        sym = name.split("_", 1)[1] if "_" in name else name
        sym = re.sub(r"(-USDT-SWAP|-USDT|USDT)$", "", sym)
        if sym in closes or (sym not in ("BTC", "ETH") and not is_crypto(sym)):  # the denylist excludes BTC itself
            continue
        f = pd.read_csv(path)
        if "date" not in f or "close" not in f:
            continue
        f["date"] = pd.to_datetime(f["date"])
        f = f.drop_duplicates("date").set_index("date").sort_index()
        if f["close"].notna().sum() < 365:
            continue
        closes[sym] = f["close"].astype(float)
        fcol = next((c for c in ("funding_rate", "funding") if c in f), None)
        if fcol:
            fundings[sym] = f[fcol].astype(float)
        ocol = next((c for c in ("oi_usd", "open_interest_usd", "open_interest", "oi") if c in f), None)
        if ocol:
            ois[sym] = f[ocol].astype(float)
        vcol = next((c for c in ("volume_usd", "vol_quote", "quote_volume") if c in f), None)
        if vcol:
            vols[sym] = f[vcol].astype(float)
        elif "volume_base" in f:
            vols[sym] = f["volume_base"].astype(float) * f["close"].astype(float)
        files.append(os.path.relpath(path, ROOT))
    btc = closes.pop("BTC", None)
    if btc is None:
        raise SystemExit("no BTC file in the panel")
    closes.pop("ETH", None)
    for d in (fundings, ois, vols):
        d.pop("BTC", None); d.pop("ETH", None)
    closes = pd.DataFrame(closes)
    oi = pd.DataFrame(ois).reindex(index=closes.index, columns=closes.columns)
    vol = pd.DataFrame(vols).reindex(index=closes.index, columns=closes.columns)
    liquid = None
    if vol.notna().any().any():
        # point in time: a name is in the universe on a date only if it was liquid on that date
        vol30 = vol.rolling(30, min_periods=20).median()
        liquid = (vol30 >= 15e6) & (oi.isna() | (oi >= 20e6))
    return btc, closes, pd.DataFrame(fundings), oi, liquid, files


def load_dashboard():
    d = json.load(open(DASH))
    S = d["series"]
    idx = pd.to_datetime(S["date"])
    btc = pd.Series(S["btc"], index=idx, dtype=float)
    closes = {k[6:]: pd.Series(v, index=idx, dtype=float) for k, v in S.items() if k.startswith("price_")}
    fundings = {k[8:]: pd.Series(v, index=idx, dtype=float) for k, v in S.items() if k.startswith("funding_") and k[8:] in closes}
    ois = {k[3:]: pd.Series(v, index=idx, dtype=float) for k, v in S.items() if k.startswith("oi_") and k[3:] in closes}
    return btc, pd.DataFrame(closes), pd.DataFrame(fundings), pd.DataFrame(ois), None, [os.path.relpath(DASH, ROOT)]


def funding_per_day(fund, mode):
    """Funding as a fraction per day. Dashboard: percent per 8h (0.01 = 1 bp per 8h). xs: the daily sum of
    settlements as a fraction; if its median magnitude looks like percent (above 0.002 a day, i.e. 20 bps) it is
    divided by 100 and the units line says so."""
    if mode == "dashboard":
        return fund / 100 * 3, "dashboard percent per 8h, times 3 settlements, as a fraction per day"
    med = float(np.nanmedian(np.abs(fund.to_numpy(float)))) if fund.size else 0.0
    if med > 0.002:
        return fund / 100, f"xs daily sum read as percent (median {med:.4f}), divided by 100"
    return fund, f"xs daily sum of settlements as a fraction (median {med:.6f})"


def filled_note_lost(path):
    """Why FUND_FILLED (path) cannot just be absent, or '': a record of the funding job says it filled days up to
    FUND_CUT_DATE, and each of them was noted there first."""
    for rec in sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(path)), "results", "*_xs_funding.json"))):
        try:
            with open(rec) as fh:
                written = json.load(fh).get("written") or {}
            if any(str(got["first"]) <= FUND_CUT_DATE for got in written.values()):
                return f"missing, but results/{os.path.basename(rec)} has days filled up to {FUND_CUT_DATE}"
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            continue
    return ""


def frozen_funding(fund, files):
    """(funding as it was on file at the 2026-12-17 decision, how many filled cells that hides, why not or None).

    files are the panel files load_xs read. Without FUND_FILLED nothing has been filled and fund is returned as it is;
    one that cannot be read, or was lost after a fill (filled_note_lost), returns fund too, and the reason goes on the
    board: past weeks may then have moved."""
    try:
        with open(FUND_FILLED) as fh:
            filled = json.load(fh)
        hidden = {}
        for rel in files:
            name = os.path.basename(rel)
            sym = re.sub(r"(-USDT-SWAP|-USDT|USDT)$", "", name[:-4].split("_", 1)[-1])  # load_xs's name for it
            if filled.get(name) and sym in fund.columns:
                hidden[sym] = fund.index.isin(pd.to_datetime(filled[name]))
    except FileNotFoundError:
        lost = filled_note_lost(FUND_FILLED)
        return fund, 0, f"ops/{os.path.basename(FUND_FILLED)} {lost}: past weeks may have moved" if lost else None
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        why = f"ops/{os.path.basename(FUND_FILLED)} unreadable ({type(exc).__name__}): past weeks may have moved"
        return fund, 0, why
    frozen, cells = fund.copy(), 0
    for sym, rows in hidden.items():
        cells += int(frozen.loc[rows, sym].notna().sum())
        frozen.loc[rows, sym] = np.nan
    return frozen, cells, None


def pct_rank_last(s, window=365, min_periods=180):
    """Share of the previous window values at or below the last value (the panel's convention).

    It reads the last value on file whatever its date; fund_reading is what the rule calls, with the age cut."""
    v = s.dropna().to_numpy(float)
    if len(v) < min_periods + 1:
        return np.nan
    past = v[-window - 1:-1]
    return float((past <= v[-1]).mean())


def fund_reading(s, t, max_age_days=FUND_MAX_AGE_DAYS):
    """One name's funding at close t: (fund_pct, fund_pct of any age, the last reading's date, its age in days).

    s is the name's funding up to t. fund_pct is the percentile of the last reading when that reading is dated at
    most max_age_days before t (exactly max_age_days still counts), else NaN; a name with no reading has every field
    empty. The any-age percentile is what the rule read before 2026-12-17: history uses it on the Mondays up to
    FUND_CUT_DATE, and funding_fresh names what it would have excluded.
    """
    v = s.loc[:t].dropna()
    if not len(v):
        return np.nan, np.nan, None, np.nan
    seen = pd.Timestamp(v.index[-1])
    age = (pd.Timestamp(t) - seen).days
    any_age = pct_rank_last(v)
    return (any_age if age <= max_age_days else np.nan), any_age, seen.date().isoformat(), float(age)


CARRY_DAYS = 2  # funding and OI land on the panel after the close does; a reading this many days old is shown, dated


def dated_last(frame, days=CARRY_DAYS):
    """Per column, the date (YYYY-MM-DD) of the value frame.ffill(limit=days) shows on the last row, or None."""
    tail = frame.iloc[-(days + 1):]
    has = tail.notna().to_numpy()
    if not has.size:
        return pd.Series(None, index=frame.columns, dtype=object)
    back = has[::-1].argmax(axis=0)  # rows back from the last one to the newest value
    when = tail.index[len(tail) - 1 - back]
    return pd.Series([pd.Timestamp(d).date().isoformat() if ok else None for d, ok in zip(when, has.any(axis=0))],
                     index=frame.columns, dtype=object)


def signals_at(closes, fund, oi, btc, t, liquid=None):
    """Cross-sectional readings known at close t, over the names liquid at t when a liquidity mask is given.

    fund_last and oi_chg30 are display readings, not the rule: they read funding and OI carried forward at most
    CARRY_DAYS rows, because those columns are often still empty on the newest close, and fund_date and oi_date
    name the day the value is from. Older values are not shown. oi_chg30 is the exact 30-day change on that day
    (OI on the dated day over OI 30 days before it); the base is never carried, so a missing base is no reading.
    fund_pct, the rule's filter, reads a reading at most FUND_MAX_AGE_DAYS old (fund_reading); fund_pct_any (the
    reading of any age, the rule before 2026-12-17), fund_seen (the last reading's date) and fund_age go beside it.
    """
    c = closes.loc[:t]
    if len(c) < 31:
        return None
    r30 = c.iloc[-1] / c.iloc[-31] - 1
    b30 = btc.loc[:t].iloc[-1] / btc.loc[:t].iloc[-31] - 1
    r7 = c.iloc[-1] / c.iloc[-8] - 1
    b7 = btc.loc[:t].iloc[-1] / btc.loc[:t].iloc[-8] - 1
    out = pd.DataFrame({"rs30": r30 - b30, "rs7": r7 - b7})
    if len(fund.columns):
        f = fund.loc[:t]
        got = {s: fund_reading(f[s], t) for s in f.columns if s in out.index}
        names = list(got)
        out["fund_pct"] = pd.Series([got[s][0] for s in names], index=names, dtype=float)
        out["fund_pct_any"] = pd.Series([got[s][1] for s in names], index=names, dtype=float)
        out["fund_seen"] = pd.Series([got[s][2] for s in names], index=names, dtype=object)
        out["fund_age"] = pd.Series([got[s][3] for s in names], index=names, dtype=float)
        out["fund_last"] = f.iloc[-(CARRY_DAYS + 1):].ffill(limit=CARRY_DAYS).iloc[-1].reindex(out.index)
        out["fund_date"] = dated_last(f).reindex(out.index)
    if len(oi.columns):
        o = oi.loc[:t]
        if len(o) > 31:
            # the change is taken per day first and then carried, so a reading from 2 days back is still 30 days
            # long and its base is OI on the day 30 days before it, never a value carried into that day
            tail = o.iloc[-(31 + CARRY_DAYS):]
            chg = (tail / tail.shift(30) - 1).iloc[30:]
            out["oi_chg30"] = chg.ffill(limit=CARRY_DAYS).iloc[-1].reindex(out.index)
            out["oi_date"] = dated_last(chg).reindex(out.index)
        else:
            out["oi_chg30"] = np.nan
    out = out[out["rs30"].notna()]
    if liquid is not None:
        ok = liquid.loc[:t].iloc[-1].reindex(out.index).fillna(False).astype(bool)
        out = out[ok]
    return out


def select(sig, min_names=3):
    n = len(sig)
    k = max(min_names, int(round(n / 10)))
    ranked = sig.sort_values("rs30", ascending=False)
    top, bottom = ranked.head(k), ranked.tail(k)
    fp = sig.get("fund_pct")
    longs = top[(top["fund_pct"].isna()) | (top["fund_pct"] < 0.8)] if fp is not None else top
    shorts = bottom[(bottom["fund_pct"].isna()) | (bottom["fund_pct"] > 0.2)] if fp is not None else bottom
    return longs, shorts, top, bottom


def forward_rel(closes, btc, t, h=HOLD):
    """Relative return from the close after t over h days (entry lag 1), per name; NaN when the window is open."""
    pos = closes.index.get_loc(t)
    if pos + 1 + h >= len(closes):
        return None
    if closes.iloc[pos + 1 + h].isna().all() or closes.iloc[pos + 1].isna().all():
        return None  # an outage day at entry or exit: no week to score
    e, x = closes.iloc[pos + 1], closes.iloc[pos + 1:pos + 2 + h].ffill().iloc[-1]
    be, bx = btc.iloc[pos + 1], btc.iloc[pos + 1 + h]
    return (x / e - 1) - (bx / be - 1)


def carry(fund, t, names, h=HOLD):
    """Funding paid (longs) or received (shorts) over the hold, from funding already converted to a fraction per day."""
    if not len(fund.columns):
        return pd.Series(0.0, index=names)
    pos = fund.index.get_loc(t) if t in fund.index else None
    if pos is None:
        return pd.Series(0.0, index=names)
    w = fund.iloc[pos + 2:pos + 2 + h].reindex(columns=names)  # settlements after the entry close, through the exit day
    return w.sum(min_count=1).fillna(0.0)


def nw_t(x):
    x = np.asarray([v for v in x if v == v], float)
    if len(x) < 5:
        return None
    m = x.mean(); e = x - m; n = len(x)
    var = (e @ e) / n
    for lag in range(1, 2):  # weekly rows are non-overlapping; one lag for safety
        wgt = 1 - lag / 2
        var += 2 * wgt * (e[:-lag] @ e[lag:]) / n
    return float(m / np.sqrt(var / n)) if var > 0 else None


def history(closes, fund, oi, btc, liquid=None, frozen=None):
    """Weekly top-minus-bottom decile spreads, filtered and unfiltered, net of costs and carry.

    Each Monday uses the funding filter in force that week. Owner decision 2026-12-17: the cut applies from the next
    week's basket on and past weeks stay as they were, so a Monday up to FUND_CUT_DATE reads the funding reading of any
    age, as the code did then, and a later one reads a reading at most FUND_MAX_AGE_DAYS old. cut_every_week sums the
    same weeks with the cut on every Monday and names the weeks whose baskets it changes, so what the cut would have
    done to the record is on the board too.

    frozen is fund without the cells filled after the decision (frozen_funding). A Monday up to FUND_CUT_DATE reads it
    for both filters, and for its carry when its exit close was in by then too; the week of 2026-12-14, still open at
    the decision, keeps its basket's reading and is charged the funding it settled.
    """
    frozen = fund if frozen is None else frozen
    cut_date = pd.Timestamp(FUND_CUT_DATE)
    mondays = [t for t in closes.index if t.weekday() == 0]
    rows = []
    for t in mondays:
        if (t - closes.index[0]).days < 365:
            continue
        past = t <= cut_date
        sig = signals_at(closes, frozen if past else fund, oi, btc, t, liquid)
        if sig is None or len(sig) < 6:
            continue
        paid = frozen if t + pd.Timedelta(days=1 + HOLD) <= cut_date else fund
        rel = forward_rel(closes, btc, t)
        if rel is None:
            continue
        cut_longs, cut_shorts, top, bottom = select(sig)
        longs, shorts = cut_longs, cut_shorts
        if "fund_pct_any" in sig and past:  # a past week keeps the reading it had
            longs, shorts, _, _ = select(sig.assign(fund_pct=sig["fund_pct_any"]))
        def basket(names, side):
            if not len(names):
                return np.nan
            r = rel.reindex(names.index).dropna()
            if not len(r):
                return np.nan
            c = carry(paid, t, list(r.index))
            gross = r.mean() * side
            return float(gross - COST_RT - (c.mean() * side))
        uni = rel.reindex(sig.index).dropna()
        uc = float(carry(paid, t, list(uni.index)).mean()) if len(uni) else np.nan
        long, short = basket(longs, 1), basket(shorts, -1)
        changed = set(longs.index) != set(cut_longs.index) or set(shorts.index) != set(cut_shorts.index)
        rows.append({"week": t.date().isoformat(), "n": len(sig), "long_raw": basket(top, 1), "short_raw": basket(bottom, -1),
                     "long": long, "short": short, "n_long": len(longs), "n_short": len(shorts),
                     "long_cut": basket(cut_longs, 1) if changed else long,
                     "short_cut": basket(cut_shorts, -1) if changed else short, "changed": changed,
                     "universe_mean": float(uni.mean()) if len(uni) else np.nan, "universe_carry": uc})  # the control: every name in the universe vs BTC, gross
    h = pd.DataFrame(rows)
    if not len(h):
        return {"weeks": 0}
    h["spread_raw"] = h["long_raw"] + h["short_raw"]
    h["spread"] = h["long"] + h["short"]
    h["spread_cut"] = h["long_cut"] + h["short_cut"]
    out = {"weeks": int(len(h)), "first_week": h["week"].iloc[0], "last_week": h["week"].iloc[-1], "periods": {},
           "fund_rule": (f"each Monday uses the funding filter in force that week: the reading of any age up to "
                         f"{FUND_CUT_DATE}, a reading at most {FUND_MAX_AGE_DAYS} days old after it (owner decision "
                         "2026-12-17: past weeks unchanged, so they read the funding on file at the decision, and a "
                         "day that had none counts as no carry); a name without a reading the week's rule accepts is "
                         "not filtered that week")}
    changed = h[h["changed"]]
    cut = {"text": (f"the same weeks with the {FUND_MAX_AGE_DAYS}-day funding cut on every Monday; the baskets differ "
                    "only in the weeks named"),
           "weeks_changed": int(len(changed)), "changed_weeks": list(changed["week"])[-20:], "periods": {}}
    for pname, (lo, hi) in PERIODS.items():
        m = pd.Series(True, index=h.index)
        if lo:
            m &= h["week"] >= lo
        if hi:
            m &= h["week"] <= hi
        s = h[m]
        if len(s) < 4:
            out["periods"][pname] = cut["periods"][pname] = {"weeks": int(len(s))}
            continue
        cut["periods"][pname] = {
            "weeks": int(len(s)), "weeks_changed": int(s["changed"].sum()),
            "spread_mean": float(s["spread_cut"].mean()), "spread_t": nw_t(s["spread_cut"]),
            "long_mean": float(s["long_cut"].mean()), "short_mean": float(s["short_cut"].mean())}
        out["periods"][pname] = {
            "weeks": int(len(s)),
            "spread_mean": float(s["spread"].mean()), "spread_t": nw_t(s["spread"]), "spread_hit": float((s["spread"].dropna() > 0).mean()),
            "long_mean": float(s["long"].mean()), "long_hit": float((s["long"].dropna() > 0).mean()),
            "short_mean": float(s["short"].mean()), "short_hit": float((s["short"].dropna() > 0).mean()),
            "spread_raw_mean": float(s["spread_raw"].mean()), "spread_raw_t": nw_t(s["spread_raw"]),
            "worst_week": float(s["spread"].min()), "best_week": float(s["spread"].max()),
            # control: the average name vs BTC over the same weeks; a short basket only shows selection if it beats shorting the average
            "universe_mean": float(s["universe_mean"].mean()), "universe_hit_below_zero": float((s["universe_mean"] < 0).mean()),
            "short_vs_universe": float((s["short"] - (-s["universe_mean"] - COST_RT + s["universe_carry"])).mean()),
            "long_vs_universe": float((s["long"] - (s["universe_mean"] - COST_RT - s["universe_carry"])).mean()),
        }
    signs = [np.sign(p.get("spread_mean", 0)) for p in out["periods"].values() if p.get("weeks", 0) >= 4]
    out["agreement"] = "consistent" if len(signs) == 3 and len(set(signs)) == 1 and signs[0] != 0 else "mixed"
    out["cut_every_week"] = cut
    return out


def write_atomic(path, write):
    """write(handle) into a tmp file beside path, flushed and synced, then renamed over it.

    The 2026-11-29 full disk truncated files written in place or without fsync; this way a reader (and the next
    commit of results/ls_ledger.csv) sees the old file or the new one, never part of one.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", newline="") as fh:
            write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def update_ledger(asof, longs, shorts, closes, fund, btc, today=None, hold=None):
    """Append this week's lists once; fill realized outcomes for rows whose hold has ended.

    A week's lists are frozen at their first write: when the ledger already has any row for `asof`, nothing is
    appended for it, so a recompute later in the week (refilled panel rows can change who is eligible) cannot add a
    name after the entry close. hold (not_listed_yet's words) keeps a week that is not there yet from being written by
    this run; the returned held_back repeats it then, else None. New rows carry listed_at, the UTC date of the run that
    wrote them; rows written before the column existed keep it empty. Rows in LATE stay in the file but are never
    filled or scored, and the returned dict names them. first_week is the ledger's first Monday, next_fill_close the
    earliest exit close (Monday + 8 days) of an open week that is not on the panel yet: a row whose exit close is
    already in but which cannot fill (no entry close, say) does not pin it to a past date.

    New rows carry fund_rule = FUND_RULE (the 3-day funding cut of 2026-12-17); rows listed before it keep it empty,
    and no stored row is changed. The returned fund_rule block scores the two apart (any_age is the empty value),
    names the first week listed under the cut, or, before one is, the next Monday that will be (first_week_listed
    false), so the record can be read before and after the change.
    """
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    today = today or datetime.now(timezone.utc).date().isoformat()
    rows = []
    if os.path.exists(LEDGER):
        with open(LEDGER) as fh:
            rows = list(csv.DictReader(fh))
    new = not any(r["week"] == asof for r in rows)
    if new and not hold:
        for side, names in (("long", longs), ("short", shorts)):
            for sym, r in names.iterrows():
                rows.append({"week": asof, "side": side, "symbol": sym, "rs30": f"{r['rs30']:.4f}", "fund_pct": "" if pd.isna(r.get("fund_pct", np.nan)) else f"{r['fund_pct']:.3f}",
                             "rel_ret_7d": "", "abs_ret_7d": "", "filled_at": "", "listed_at": today, "fund_rule": FUND_RULE})
    def late(r):
        return (r["week"], r["side"], r["symbol"]) in LATE
    for r in rows:
        if r["rel_ret_7d"] or late(r):
            continue
        t = pd.Timestamp(r["week"])
        if t not in closes.index or r["symbol"] not in closes.columns:
            continue
        rel = forward_rel(closes, btc, t)
        if rel is None or pd.isna(rel.get(r["symbol"], np.nan)):
            continue
        pos = closes.index.get_loc(t)
        c = closes[r["symbol"]]
        exit_close = c.iloc[pos + 1:pos + 2 + HOLD].ffill().iloc[-1]  # the exit forward_rel uses for rel_ret_7d
        r["rel_ret_7d"] = f"{rel[r['symbol']]:.4f}"
        r["abs_ret_7d"] = f"{exit_close / c.iloc[pos + 1] - 1:.4f}"
        r["filled_at"] = closes.index[pos + 1 + HOLD].date().isoformat()
    def write(fh):
        w = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS)
        w.writeheader(); w.writerows(rows)
    write_atomic(LEDGER, write)  # the live record: a truncated rewrite would lose every past week
    filled = [r for r in rows if r["rel_ret_7d"] and not late(r)]
    def side_stats(side, among=None):
        v = [float(r["rel_ret_7d"]) * (1 if side == "long" else -1) for r in (filled if among is None else among)
             if r["side"] == side]
        return {"n": len(v), "mean_rel": float(np.mean(v)) if v else None, "hit": float(np.mean([x > 0 for x in v])) if v else None}
    weeks = sorted({r["week"] for r in filled})
    def rule_of(r):
        return r.get("fund_rule") or "any_age"  # empty: listed before the 2026-12-17 cut, the reading of any age
    by_rule = {}
    for name in sorted({rule_of(r) for r in rows if not late(r)}):
        among = [r for r in filled if rule_of(r) == name]
        by_rule[name] = {"weeks_listed": len({r["week"] for r in rows if rule_of(r) == name and not late(r)}),
                         "weeks_filled": len({r["week"] for r in among}),
                         "long": side_stats("long", among), "short": side_stats("short", among)}
    under = sorted({r["week"] for r in rows if r.get("fund_rule") == FUND_RULE})
    newest = max((r["week"] for r in rows), default=None)
    fund_rule = {"column": "fund_rule", "current": FUND_RULE, "first_week": under[0] if under else None,
                 "first_week_listed": bool(under), "by_rule": by_rule}
    if not under and newest:  # the next Monday after the newest listed week is the first one the cut will list
        fund_rule["first_week"] = (pd.Timestamp(newest) + pd.Timedelta(days=7)).date().isoformat()
    last_close = closes.index[-1].date() if len(closes.index) else None  # dates: no naive/aware comparison
    exits = sorted({(pd.Timestamp(r["week"]) + pd.Timedelta(days=1 + HOLD)).date() for r in rows
                    if not r["rel_ret_7d"] and not late(r)})
    ahead = [d for d in exits if last_close is None or d > last_close]
    return {"rows": len(rows), "filled": len(filled), "weeks_filled": len(weeks), "long": side_stats("long"), "short": side_stats("short"),
            "first_week": min((r["week"] for r in rows), default=None),
            "next_fill_close": ahead[0].isoformat() if ahead else None,
            "late": [{"week": r["week"], "side": r["side"], "symbol": r["symbol"], "listed_at": r.get("listed_at") or None}
                     for r in rows if late(r)],
            "fund_rule": fund_rule, "held_back": hold if new else None}


def not_listed_yet(t, sig, fund, now):
    """Why the lists of Monday t are not written to the ledger yet, in words, or None.

    The ledger keeps a week as first written, and the paper desk freezes what it finds there (scripts/desk_run.py runs
    this script for a list it lacks, at :50 each hour). So the first write waits for the Monday it ranks, as
    ls2_run.py's list does: for the append to be done with that day (ops/panel_append_state.json), since a run while
    it is storing the day ranks the names that have their bar and leaves the rest off; and for Monday's funding, which
    scripts/panel_xs_funding.py fills after the append, the most liquid names first, since a list made before reads
    Sunday's reading for some names and Monday's for others. Counted are the names ranked that had funding in the six
    days before, as ls2_run.unfunded counts them. From ls_core.MAKE_DO_HOUR UTC on the Tuesday nothing is waited for, so
    that a list is there before its entry close. now: an aware datetime.
    """
    from regime_tester import ls_core as ls  # xs mode, on the box: not needed for the dashboard fallback
    late = t + pd.Timedelta(hours=24 + ls.MAKE_DO_HOUR)
    if pd.Timestamp(now).tz_convert(None) >= late:
        return None
    day, done = f"{t:%Y-%m-%d}", ls.appended(ROOT)
    then = f"; from {late:%H:%M} UTC on {late:%a %d %b} with what is on file"
    if done < day:
        return f"the append is not done with {day} (ops/panel_append_state.json: {done or 'no day done'}){then}"
    paid = fund.loc[t - pd.Timedelta(days=6):t, [s for s in sig.index if s in fund.columns]].notna()
    there = paid.iloc[-1][paid.iloc[:-1].any()]
    if not len(there) or there.mean() >= ls.READY_SHARE:
        return None
    return f"only {int(there.sum())} of {len(there)} names have their funding of {day}{then}"


def fund_note(r):
    """Why a board row's fund_pct is null, in words; None when it is not null."""
    if pd.notna(r.get("fund_pct", np.nan)):
        return None
    seen = r.get("fund_seen")
    if not isinstance(seen, str):
        return "no funding on file"
    if r.get("fund_age", np.nan) > FUND_MAX_AGE_DAYS:
        return f"funding stale since {seen}"
    return "funding history too short for the percentile"


def funding_fresh(sig, top, bottom, t):
    """How many names have a funding reading inside the cut at close t, and which decile names it leaves unfiltered.

    unfiltered: top or bottom decile names kept without a funding check (fund_pct null: a stale reading, none, or too
    short a history; each row's fund_note says which). old_reading_would_exclude: those with a stale reading that the
    reading of any age would have removed (the rule before 2026-12-17), so a change in the lists that comes from the
    cut and not from the market is named on the board.
    """
    nan = pd.Series(np.nan, index=sig.index)
    age, pct, any_age = (sig[c] if c in sig else nan for c in ("fund_age", "fund_pct", "fund_pct_any"))
    seen = sig["fund_seen"] if "fund_seen" in sig else pd.Series(None, index=sig.index, dtype=object)
    fresh, none = age <= FUND_MAX_AGE_DAYS, age.isna()
    stale = ~fresh & ~none
    unchecked = lambda frame: [s for s in frame.index if pd.isna(pct.get(s, np.nan))]  # noqa: E731
    return {"max_age_days": FUND_MAX_AGE_DAYS, "as_of": t.date().isoformat(), "universe": int(len(sig)),
            "fresh": int(fresh.sum()), "stale": int(stale.sum()), "none": int(none.sum()),
            "newest_stale": max(seen[stale]) if stale.any() else None,
            "unfiltered": {"longs": unchecked(top), "shorts": unchecked(bottom)},
            "old_reading_would_exclude": {
                "longs": [s for s in top.index if stale.get(s, False) and any_age.get(s, np.nan) >= 0.8],
                "shorts": [s for s in bottom.index if stale.get(s, False) and any_age.get(s, np.nan) <= 0.2]}}


def write_board(payload, mode):
    """The key, then the stamped result. Returns (result path, unstamped reason or None).

    NaN and inf become null first: write_result hashes with allow_nan=False, so one NaN used to cost the stamp.
    The key is written here rather than with dashboard_io.write_key, which does not fsync.
    """
    from dashboard_io import clean
    payload = clean(payload)
    write_atomic(KEY, lambda fh: json.dump(payload, fh, indent=1, allow_nan=False))
    try:
        from regime_tester.results_io import write_result
        return write_result("ls_board", payload, inputs=["data/panel_xs"] if mode == "xs" else [os.path.relpath(DASH, ROOT)]), None
    except Exception as exc:  # the board is on the dashboard either way; this record is not a result
        reason = f"{type(exc).__name__}: {exc}"[:200]
        path = os.path.join(ROOT, "results", f"{datetime.now(timezone.utc).date().isoformat()}_ls_board.unstamped.json")
        write_atomic(path, lambda fh: json.dump({**payload, "unstamped_reason": reason}, fh, indent=1))
        return path, reason


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("xs", "dashboard"), default="xs" if os.path.isdir(PANEL) else "dashboard")
    ap.add_argument("--asof", default=None)
    a = ap.parse_args()
    btc, closes, fund, oi, liquid, inputs = load_xs() if a.mode == "xs" else load_dashboard()
    closes = closes.dropna(how="all")
    n = closes.notna().sum(axis=1)
    closes = closes.loc[:n[n >= 0.8 * n.rolling(8).median().shift(1)].index[-1]]  # drop a trailing partial refresh
    closes = closes.asfreq("D")  # calendar days, so a 30-day window is 30 days even across an outage gap
    if a.mode == "xs" and liquid is None:
        raise SystemExit("xs panel has no volume column: refusing to run without the liquidity floor")
    if btc.last_valid_index() < closes.index[-1]:
        raise SystemExit(f"BTC ends {btc.last_valid_index().date()}, alts end {closes.index[-1].date()}")
    if liquid is not None:
        liquid = liquid.reindex(index=closes.index, columns=closes.columns).fillna(False)
        liquid &= closes.notna().cumsum() >= 365  # point in time: 365 closes behind the date, not in the whole file
    fund, funding_units = funding_per_day(fund, a.mode)
    fund = fund.reindex(columns=[c for c in closes.columns if c in fund.columns]).reindex(closes.index)
    oi = oi.reindex(columns=[c for c in closes.columns if c in oi.columns]).reindex(closes.index)
    btc = btc.reindex(closes.index).ffill()
    asof = pd.Timestamp(a.asof) if a.asof else closes.index[-1]
    sig = signals_at(closes, fund, oi, btc, asof, liquid)
    longs, shorts, top, bottom = select(sig)
    frozen, hidden, frozen_error = frozen_funding(fund, inputs) if a.mode == "xs" else (fund, 0, None)
    hist = history(closes, fund, oi, btc, liquid, frozen)
    hist["past_funding"] = {"filled_cells_hidden": hidden, "error": frozen_error}
    last_monday = max([t for t in closes.index if t.weekday() == 0 and t <= asof])
    sig_m = signals_at(closes, fund, oi, btc, last_monday, liquid)
    lm_longs, lm_shorts, _, _ = select(sig_m)
    hold = not_listed_yet(last_monday, sig_m, fund, datetime.now(timezone.utc)) if a.mode == "xs" else None
    ledger = update_ledger(last_monday.date().isoformat(), lm_longs, lm_shorts, closes, fund, btc, hold=hold)
    held = ledger.pop("held_back")
    fresh = funding_fresh(sig, top, bottom, asof)
    rule_changes = [{**change, "first_week": ledger["fund_rule"]["first_week"],
                     "first_week_listed": ledger["fund_rule"]["first_week_listed"],
                     "fresh_funding": {"as_of": fresh["as_of"], "names": fresh["fresh"], "universe": fresh["universe"]}}
                    if change["rule"] == FUND_RULE else dict(change) for change in RULE_CHANGES]
    oi_names = int(oi.loc[asof].reindex(sig.index).notna().sum()) if asof in oi.index and len(oi.columns) else 0
    def day(r, key):
        v = r.get(key)
        return None if v is None or pd.isna(v) else str(v)
    def rows(df):
        return [{"symbol": s, "rs30": round(float(r["rs30"]) * 100, 2),
                 "rs7": None if pd.isna(r["rs7"]) else round(float(r["rs7"]) * 100, 2),  # NaN when the close 7 days back is missing
                 "fund_pct": None if pd.isna(r.get("fund_pct", np.nan)) else round(float(r["fund_pct"]), 2),
                 "fund_bps_day": None if pd.isna(r.get("fund_last", np.nan)) else round(float(r["fund_last"]) * 1e4, 2),
                 # the newest reading on file, also when it is too old to show or to rank, so a null says since when
                 "fund_date": day(r, "fund_seen"),
                 "fund_note": fund_note(r),
                 "oi_chg30": None if pd.isna(r.get("oi_chg30", np.nan)) else round(float(r["oi_chg30"]) * 100, 1),
                 "oi_date": day(r, "oi_date") if pd.notna(r.get("oi_chg30", np.nan)) else None} for s, r in df.iterrows()]
    payload = {
        "as_of": asof.date().isoformat(), "universe": int(len(sig)), "mode": a.mode,
        # the names themselves, so scripts/ls_live.py can say through the day how fresh the funding behind them is
        "universe_names": sorted(str(s) for s in sig.index),
        "liquidity_floor": ("point in time: 30-day median volume_usd >= $15M and oi_usd >= $20M where present, on each date"
                            + ("" if oi_names else f"; no name in the universe has oi_usd on {asof.date()}, so the floor "
                               "is volume only on that date")
                            if liquid is not None else "none (the 18-alt dashboard universe)"),
        "funding_units": funding_units,
        "dated_readings": (f"fund_bps_day and oi_chg30 read funding and OI carried forward at most {CARRY_DAYS} days, "
                           "because they land on the panel after the close; fund_date and oi_date name the day each "
                           "reading is from, and an older value is not shown. fund_date stays when the newest funding "
                           f"reading is older: fund_pct uses it only when it is at most {FUND_MAX_AGE_DAYS} days old, "
                           "and fund_note says why fund_pct is null ('funding stale since <fund_date>'); oi_chg30 is "
                           "OI on oi_date over OI 30 days before it"),
        "rule": ("top decile by 30-day return vs BTC with funding percentile < 0.8 = long; bottom decile with funding "
                 "percentile > 0.2 = short; the percentile reads a funding reading at most "
                 f"{FUND_MAX_AGE_DAYS} days old, a name without one is not filtered (from 2026-12-17); entered the "
                 "close after the Monday close, equal weight, held 7 days; 30 bps round trip per name plus funding carry"),
        "rule_changes": rule_changes,
        "funding_fresh": fresh,
        "prereg": "research/outside/ALT_LS_PREREG.md",
        "longs": rows(longs), "shorts": rows(shorts), "decile_size": int(len(top)),
        "excluded": {"longs_crowded": [s for s in top.index if s not in longs.index], "shorts_washed": [s for s in bottom.index if s not in shorts.index],
                     "funding_unfiltered": fresh["unfiltered"]},
        "history": hist, "ledger": {**ledger, "week": last_monday.date().isoformat()},
        "note": ("A ranking with its measured record, not a signal. The history is the rule applied every Monday since "
                 "the first week with a year of data, each week with the funding filter in force that week "
                 f"(history.cut_every_week has every week with the {FUND_MAX_AGE_DAYS}-day cut); the ledger is the "
                 "live record from the first week this script ran, split by fund_rule at the cut."),
    }
    path, unstamped = write_board(payload, a.mode)
    print(json.dumps({"as_of": payload["as_of"], "universe": payload["universe"], "longs": [r["symbol"] for r in payload["longs"]],
                      "shorts": [r["symbol"] for r in payload["shorts"]], "history_weeks": hist.get("weeks"),
                      "periods": {k: {kk: (round(vv, 4) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in hist.get("periods", {}).items()},
                      "agreement": hist.get("agreement"), "cut_weeks_changed": hist.get("cut_every_week", {}).get("weeks_changed"),
                      "funding_fresh": {k: fresh[k] for k in ("as_of", "universe", "fresh", "stale", "none", "newest_stale")},
                      "ledger": ledger, "key": os.path.relpath(KEY, ROOT), "result": os.path.relpath(path, ROOT),
                      "unstamped_reason": unstamped}, indent=1))
    # recover keeps the last 3 lines and cuts its detail at 400 characters: UNSTAMPED goes before FUND-STALE, so a
    # 200-character reason stays whole and only the end of the FUND-STALE line can be cut
    if unstamped:
        print(f"UNSTAMPED ls_board: {unstamped}")
    if fresh["stale"] + fresh["none"]:
        # one greppable line: how much of the board the crowding filter could not check today
        stale = f"{fresh['stale']} stale" + (f", newest {fresh['newest_stale']}" if fresh["newest_stale"] else "")
        print(f"FUND-STALE ls_board {fresh['as_of']}: {fresh['stale'] + fresh['none']} of {fresh['universe']} names "
              f"without funding within {FUND_MAX_AGE_DAYS} days ({stale}; {fresh['none']} none on file); unfiltered "
              f"longs {' '.join(fresh['unfiltered']['longs']) or '-'}, shorts {' '.join(fresh['unfiltered']['shorts']) or '-'}")
    if held:  # last: the desk reports the last line of a run that left it without a list
        print(f"LEDGER-WAIT ls_ledger {payload['ledger']['week']} not written yet: {held}")
    if unstamped:
        sys.exit(3)


if __name__ == "__main__":
    main()

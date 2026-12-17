"""The risk card: one computation for one as_of, written whole to dashboard/keys/risk.json.

Until 2026-12-17 the card was put together by three scripts run at different times: the inputs and the note by
score_r1 (run once, values of 2026-11-20), the analogs, transitions and paper track by score_r5 (run once), and
the state, dial and rules by the daily score_r2, which also published a vol scalar the dial had not used.
build_card() builds the readings frame once (regime_tester.risk.risk_frame), walks the state machine once, and
takes every part of the card from that walk and its last row. check_card() lists what disagrees, and the
scripts write nothing while it lists anything. scripts/build_risk.py is the daily writer; scripts/score_r2.py
calls the same functions as a retry.

The inputs keep the names, order and fields of the published list (score_r1.py SECTION_1), plus as_of, the last
date the input's source series has a value on or before the card's as_of, stale, true when that date is more than
STALE_DAYS days before the card's as_of or the source is missing, and reason, why an input is unavailable. An input
with no reading on the card's as_of is unavailable: its last value is never carried forward. The state rules are
unchanged. Breadth, open interest, the liquidation cascade, the alt-basket drop cut and the vol-expanding check are
not wired into them; the card lists them unavailable with the reason, so a rule that cannot fire is not read as
calm.
"""

from __future__ import annotations

import glob
import json
import os
import re

import numpy as np
import pandas as pd

from regime_tester.risk import STATES, days_in_state, dial_of, inputs_on, risk_frame, run_states

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "panel.csv")
KEY = os.path.join(ROOT, "dashboard", "keys", "risk.json")
RESULTS = os.path.join(ROOT, "results")  # build_risk records each card here as <date>_risk_daily.json
STALE_DAYS = 3  # a source whose last value is more than this many days before the card's as_of is stale
SERIES_DAYS = 365
ANALOGS = 10
TRANSITIONS = 10

P, M = "panel", "market"  # data/panel.csv, and market_measures() from the derivatives store
SOURCE_LABELS = {
    (P, "btc_price"): "BTC price (data/panel.csv btc_price)",
    (P, "eth_price"): "ETH price (data/panel.csv eth_price)",
    (P, "alt_price"): "alt basket (data/panel.csv alt_price)",
    (P, "basis_btc"): "Laevitas basis (data/panel.csv basis_btc)",
    (M, "dvol_level_btc"): "Laevitas DVOL (data/raw/dvol_btc*.json)",
    (M, "funding_oiw_btc"): "Laevitas OI-weighted funding (data/raw/oiw_funding_btc*.json)",
}
MARKET_FILES = ("dvol_btc*.json", "oiw_funding_btc*.json")  # the store files the card's market inputs come from

OWNER = "wiring it into the state rules changes the model and needs the owner"
NOT_COMPUTED = {
    "oi": f"not computed: no builder reads open interest into the risk frame; {OWNER}",
    "liq": f"not computed: no builder reads long liquidations into the risk frame; {OWNER}",
    "breadth": f"not computed: the state machine does not read the breadth key (scripts/internals.py); {OWNER}",
    "macro": "not computed: no builder reads this series into the risk frame",
}

# (name, column of the readings frame, sources) in the published order. sources is a tuple of (frame, column) the
# reading is computed from, or the reason the input is not computed.
SECTION_1 = (
    ("btc_vs_200d", "btc_vs_200d", ((P, "btc_price"),)),
    ("weekly_band", "weekly_position", ((P, "btc_price"),)),
    ("sma50_vs_200d", "sma50_vs_200d", ((P, "btc_price"),)),
    ("alt_vs_200d", "alt_vs_200d", ((P, "alt_price"),)),
    ("alt_vs_50d", "alt_vs_50d", ((P, "alt_price"),)),
    ("eth_btc_30d", "eth_btc_30d", ((P, "eth_price"), (P, "btc_price"))),
    ("alt_vs_btc_30d", "alt_vs_btc_30d", ((P, "alt_price"), (P, "btc_price"))),
    ("rv_30", "rv_30", ((P, "btc_price"),)),
    ("rv_pct", "rv_pct", ((P, "btc_price"),)),
    ("dvol", "dvol", ((M, "dvol_level_btc"),)),
    ("dvol_minus_rv", "dvol_minus_rv", ((M, "dvol_level_btc"), (P, "btc_price"))),
    ("funding", "funding", ((M, "funding_oiw_btc"),)),
    ("funding_pct", "funding_pct", ((M, "funding_oiw_btc"),)),
    ("oi_vs_90d_high", None, NOT_COMPUTED["oi"]),
    ("oi_change_30d", None, NOT_COMPUTED["oi"]),
    ("oi_flush", None, NOT_COMPUTED["oi"]),
    ("liq_cascade", None, NOT_COMPUTED["liq"]),
    ("basis_pct", "basis_pct", ((P, "basis_btc"),)),
    ("breadth_above_50d", None, NOT_COMPUTED["breadth"]),
    ("breadth_above_200d", None, NOT_COMPUTED["breadth"]),
    ("funding_crowded_share", None, "not computed: no builder reads per-name funding into the risk frame"),
    ("stablecoin_supply_30d", None, NOT_COMPUTED["macro"]),
    ("etf_flows_20d", None, "not computed: no source on disk is read for ETF flows"),
    ("exchange_balance", None, "not computed: no source on disk is read for exchange balances"),
    ("dxy_30d", None, NOT_COMPUTED["macro"]),
    ("us10y_30d", None, NOT_COMPUTED["macro"]),
    ("btc_ndx_corr_60d", None, NOT_COMPUTED["macro"]),
    ("drawdown_90d", "drawdown_90d", ((P, "btc_price"),)),
    ("drawdown_ath", "drawdown_ath", ((P, "btc_price"),)),
    ("drawdown_alt_90d", "drawdown_alt_90d", ((P, "alt_price"),)),
    ("book_drawdown", None, "not computed: no book series is read into the risk frame"),
    ("heat", None, "not computed: the heat score is not read into the risk frame"),
)
# Two rules of RISK_REGIME.md section 2 the state machine does not apply, listed after the published inputs.
RULES_NOT_APPLIED = (
    ("alt_drop_cut", None, "not computed: the emergency cut reads only the cascade flag, not the alt basket's "
                           f"one-day drop past its one-year 1st percentile; {OWNER}"),
    ("vol_expanding", None, "not applied: risk_on_trend's check needs price below the 200-day inside the "
                            f"above-200-day branch, so it never fires, and risk_off_trend_down does not check it; "
                            f"{OWNER}"),
)


def _day(stamp):
    return pd.Timestamp(stamp).date().isoformat()


def _num(value):
    """A finite float, or None."""
    if value is None or isinstance(value, (bool, np.bool_)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _present(value):
    return value is not None and not (isinstance(value, float) and np.isnan(value))


def _stale(when, as_of):
    """A source date that is missing, or more than STALE_DAYS days before the card's as_of."""
    return when is None or (pd.Timestamp(_day(as_of)) - pd.Timestamp(when)).days > STALE_DAYS


def load_panel(path=PANEL):
    """data/panel.csv on a UTC index, rows without a BTC close dropped."""
    panel = pd.read_csv(path, index_col=0, parse_dates=True)
    panel.index = pd.to_datetime(panel.index, utc=True)
    return panel.dropna(subset=["btc_price"]).sort_index()


def _since_in(path):
    """paper.since of the card JSON at path, or None when the file, the field or its date is missing or bad."""
    try:
        with open(path) as handle:
            since = (json.load(handle).get("paper") or {}).get("since")
    except (OSError, ValueError, AttributeError):
        return None
    return since if isinstance(since, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", since) else None


def prior_since(path=KEY, results=RESULTS):
    """The paper track's start date, or None. The track never moves once started.

    Read from the key already on disk; when the key has none (a key another hand overwrote, or a lost one), from the
    newest results/<date>_risk_daily.json that has one, the record build_risk commits with each card.
    """
    since = _since_in(path)
    if since is None and results:
        for record in sorted(glob.glob(os.path.join(results, "*_risk_daily.json")), reverse=True):
            since = _since_in(record)
            if since is not None:
                break
    return since


def input_paths(root=ROOT):
    """The files build_card reads, relative to root, for write_result."""
    paths = ["data/panel.csv"]
    for pattern in MARKET_FILES:
        paths += sorted(os.path.relpath(p, root) for p in glob.glob(os.path.join(root, "data", "raw", pattern)))
    return paths


def blend(panel):
    """The reference blend, 40 percent BTC, 20 percent ETH, 40 percent alt basket, as an index."""
    parts = (0.40 * panel["btc_price"].astype(float).pct_change()
             + 0.20 * panel["eth_price"].astype(float).pct_change()
             + 0.40 * panel["alt_price"].astype(float).pct_change())
    return (1 + parts.fillna(0)).cumprod()


def analogs(walked, prices, state, count=ANALOGS):
    """The most recent dates before the last one in the same state, with the blend's next 10 and 30 days."""
    same = walked.index[walked["state"] == state]
    rows = []
    for stamp in reversed(list(same)):
        if stamp == walked.index[-1]:
            continue
        at = prices.index.get_loc(stamp)
        row = {"date": pd.Timestamp(stamp).strftime("%Y-%m-%d"), "state": state}
        for horizon, name in ((10, "fwd_10"), (30, "fwd_30")):
            end = at + horizon
            row[name] = (None if end >= len(prices)
                         else round(float(prices.iloc[end] / prices.iloc[at] - 1), 4))
        rows.append(row)
        if len(rows) == count:
            break
    return rows


def transitions(states):
    """Every state change, with its date and the two states."""
    rows = []
    previous = None
    for stamp, state in states.items():
        if previous is not None and state != previous:
            rows.append({"date": pd.Timestamp(stamp).strftime("%Y-%m-%d"),
                         "from": previous, "to": state})
        previous = state
    return rows


def paper_track(walked, prices, since):
    """The dial times the blend's daily return from the close of `since` to the last close, and holding the blend.

    Each day's return is taken at the dial of the close before it. A since date the walk does not hold gives no
    return rather than a moved start.
    """
    out = {"since": since, "return": None, "hold_return": None, "through": _day(walked.index[-1])}
    if since:
        stamp = pd.Timestamp(since, tz="UTC")
        if stamp in prices.index and stamp in walked.index:
            after = prices.loc[stamp:]
            held = walked["dial"].reindex(after.index).shift(1).fillna(walked["dial"].loc[stamp])
            change = after.pct_change().fillna(0)
            out["return"] = round(float(((1 + held * change).prod()) - 1), 4)
            out["hold_return"] = round(float(after.iloc[-1] / after.iloc[0] - 1), 4)
    return out


def source_dates(panel, market, as_of):
    """For each source the inputs read, the last date on or before as_of with a value, or None when missing."""
    frames = {P: panel, M: market}
    out = {}
    for key in SOURCE_LABELS:
        frame, column = frames[key[0]], key[1]
        if frame is None or column not in frame:
            out[key] = None
            continue
        series = pd.to_numeric(frame[column], errors="coerce").loc[:as_of].dropna()
        out[key] = None if series.empty else _day(series.index[-1])
    return out


def card_inputs(reading, sources, as_of):
    """The published input list for the row the state machine read, each with its source date and staleness."""
    known = {item["name"]: item for item in inputs_on(reading)}
    out = []
    for name, column, spec in SECTION_1 + RULES_NOT_APPLIED:
        item = {"name": name, "value": None, "pct": None, "flag": "unavailable", "effect": "none",
                "available": False, "as_of": None, "stale": False, "reason": None}
        if isinstance(spec, str):
            item["reason"] = spec
            out.append(item)
            continue
        dates = [sources.get(key) for key in spec]
        when = None if any(d is None for d in dates) else min(dates)
        item["as_of"] = when
        item["stale"] = _stale(when, as_of)
        value = reading.get(column)
        if not _present(value):
            missing = [SOURCE_LABELS[key] for key, d in zip(spec, dates) if d is None]
            if missing:
                item["reason"] = "source missing: " + ", ".join(missing)
            else:
                item["reason"] = f"no reading on {_day(as_of)}" + (
                    f"; the source ends {when}" if when < _day(as_of) else "")
            out.append(item)
            continue
        source = known.get(name) or known.get(column)
        shown = reading.get("weekly_distance") if name == "weekly_band" and source is not None else value
        item.update({
            "value": _num(shown),
            "pct": None if source is None else _num(source.get("pct")),
            "flag": "computed" if source is None else source.get("flag"),
            "effect": "none" if source is None else source.get("effect"),
            "available": True,
        })
        out.append(item)
    return out


def _names(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def stale_sources(sources, as_of):
    """The sources whose last value is more than STALE_DAYS days before as_of, or missing: {source: date or None}."""
    return {key: when for key, when in sources.items() if _stale(when, as_of)}


def card_note(inputs, sources, as_of):
    """Plain words: what the card is, which sources are stale and which inputs are not computed."""
    day = _day(as_of)
    reads = {name: spec for name, _, spec in SECTION_1 if not isinstance(spec, str)}
    stale = []
    for key, when in stale_sources(sources, as_of).items():
        named = [name for name, spec in reads.items() if key in spec]
        stale.append(f"{SOURCE_LABELS[key]} {'is missing' if when is None else 'ends ' + when}, so "
                     f"{_names(named)} {'is' if len(named) == 1 else 'are'} unavailable")
    lagging = [i["name"] for i in inputs if i["name"] in reads and not i["available"] and not i["stale"]]
    not_computed = [i["name"] for i in inputs if (i["reason"] or "").startswith(("not computed", "not applied"))]
    parts = [f"Provisional. One computation for {day}: the state, dial, rules, vol scalar, inputs, analogs, "
             "transitions and paper track all come from one walk of the readings frame."]
    if stale:
        parts.append("Stale sources: " + "; ".join(stale) + ".")
    if lagging:
        parts.append(f"No reading on {day}: " + _names(lagging) + ".")
    parts.append("Not computed, so the state rules cannot use them: " + _names(not_computed) + ".")
    return " ".join(parts)


def build_card(panel, market, since=None):
    """The whole risk key from one readings frame and one walk. Returns (card, walked).

    `since` is the paper track's start kept from the key on disk; without one the track starts on this as_of.
    """
    frame = risk_frame(panel, market)
    walked = run_states(frame)
    row = walked.iloc[-1]
    as_of = walked.index[-1]
    reading = {k: (None if not isinstance(v, (list, tuple)) and pd.isna(v)
                   else (bool(v) if isinstance(v, (bool, np.bool_)) else v))
               for k, v in row.items()}
    sources = source_dates(panel, market, as_of)
    inputs = card_inputs(reading, sources, as_of)
    held, changed = days_in_state(walked["state"])
    prices = blend(panel)
    state = row["state"]
    recent = walked.loc[walked.index > as_of - pd.Timedelta(days=SERIES_DAYS)]
    card = {
        "as_of": _day(as_of),
        "inputs": inputs,
        "note": card_note(inputs, sources, as_of),
        "state": state,
        "dial": float(row["dial"]),
        "days_in_state": held,
        "changed_on": changed,
        "rules_fired": list(row["rules"]),
        "vol_scalar": float(row["vol_scalar"]),
        "emergency_cut": bool(row["emergency_cut"]),
        "status": "provisional",
        "analogs": analogs(walked, prices, state),
        "transitions": transitions(walked["state"])[-TRANSITIONS:],
        "paper": paper_track(walked, prices, since or _day(as_of)),
        "series": {"date": [_day(d) for d in recent.index],
                   "dial": [float(v) for v in recent["dial"]],
                   "state": [str(v) for v in recent["state"]]},
    }
    return card, walked


def check_card(card):
    """What disagrees inside a card, as a list of sentences; empty when every part is for the card's as_of.

    Every dated part (the series' last day, the paper track's last day and each available input's source date)
    equals the card's as_of, no unavailable input is dated after it, staleness follows STALE_DAYS, and the dial is
    dial_of(state, vol_scalar), cut by a third when emergency_cut is on.
    """
    problems = []
    as_of = card.get("as_of")
    dated = {"series": (card.get("series", {}).get("date") or [None])[-1],
             "paper": card.get("paper", {}).get("through")}
    for item in card.get("inputs", []):
        if item.get("available"):
            dated[f"input {item['name']}"] = item.get("as_of")
        elif item.get("as_of") is not None and item["as_of"] > as_of:
            problems.append(f"input {item['name']} is dated {item['as_of']}, after the card's {as_of}")
        if item.get("as_of") is not None and bool(item.get("stale")) != _stale(item["as_of"], as_of):
            problems.append(f"input {item['name']} dated {item['as_of']} has stale {item.get('stale')}")
    for part, day in dated.items():
        if day != as_of:
            problems.append(f"{part} is for {day}, the card for {as_of}")
    if str(card.get("changed_on")) > str(as_of):
        problems.append(f"changed_on {card.get('changed_on')} is after the card's {as_of}")
    for row in card.get("analogs", []):
        if row["date"] >= as_of:
            problems.append(f"analog {row['date']} is not before the card's {as_of}")
    for row in card.get("transitions", []):
        if row["date"] > as_of:
            problems.append(f"transition {row['date']} is after the card's {as_of}")
    state = card.get("state")
    if state not in STATES:
        problems.append(f"state {state!r} is not one of the states")
        return problems
    expected = dial_of(state, card["vol_scalar"])
    if card.get("emergency_cut"):
        expected = round(expected * 2 / 3, 4)
    if card.get("dial") != expected:
        problems.append(f"dial {card.get('dial')} is not {expected}, the dial of {state} at vol scalar "
                        f"{card['vol_scalar']}" + (" cut by a third" if card.get("emergency_cut") else ""))
    return problems

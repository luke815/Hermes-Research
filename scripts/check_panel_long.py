"""Check data/panel_xs_long before a study reads it. Fails loudly; changes nothing and asks nobody.

A study calls it first and reads only what it returns:

    from check_panel_long import require
    good = require(allow=("XYZUSDT",))      # raises BadStore, with every failure, unless the store is fit to use
    for row in good["rows"]: ...            # the index rows of the contracts that are in the store
    good["through"]                         # the last day every live contract has: cut the study there

What fails, and why it would mislead a study:
  build        the first round is not finished, or the last finished one is more than MAX_AGE days old
  survivorship a contract the exchange or its archive lists is not in the store; a live one is missing; a known dead one
               (SENTINELS) is missing or ends on the wrong day; live names start long after their listing day, or went on
               after months without any bar and no new listing; many names start on the same day (the mark
               data/panel_xs's one-call pull left at 2022-10-06); a dead coin has the type of the stock that has its
               ticker now, so a crypto study would drop it
  dates        a day twice, out of order, not a date, or not over yet; holes in a life
  jumps        a day whose whole range lies PRICE_BREAK times away from the last close, or a close near 10, 100 or 1000
               times the last one on a day whose range spans it: what an unadjusted redenomination looks like
  bars         a close outside its day's range, or USD volume over base volume outside it (mixed-up units or columns)
  ends         a live name that stops before the round's day or has not traded for a week; a dead one that ends in flat bars
  funding      days without it, or a size that reads as a percent instead of a fraction. Of a contract that ended this
               month the last days have none until the archive has the month: a warning
  files        a file that is not the one the index describes (sha256)
A jump or a late start that is real goes into ACCEPTED with the reason, in a commit. A contract listed after the round's
last day is not missing: the next round brings it in. A name refused by the puller also fails here. `allow` takes the
names a study has looked at and leaves out: their failures become warnings and their rows are not returned. It does not
cover the failures of the store as a whole.

Usage: sh scripts/py scripts/check_panel_long.py [--allow A,B] [--max-age DAYS]
Prints FAIL and WARN lines, then SUMMARY, last. Exit 0: fit to use. 1: it is not.
"""

import argparse
import collections
import hashlib
import json
import os
import statistics
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import append_panel_xs  # noqa: E402,F401  (puts the box's user site on the path, for pandas)
import pandas as pd  # noqa: E402

from regime_tester import panel_long as pl  # noqa: E402

MAX_AGE = 21  # days; a round starts a week after the last and takes up to five days
SAME_START = 15  # contracts that may start on one day; the most the exchange listed in a day is 9 (2026-07-02)
LATE_WARN, LATE_FAIL, LATE_SHARE = 3, 150, 0.10  # days a live name's file may start after its listing
HOLE_DAYS, HOLE_SHARE = 3, 0.01
STALE_DAYS = 7
UNFUNDED_DAYS, UNFUNDED_SHARE = 3, 0.05
MONTH_FILE_DAYS = 5  # days into a month until the archive has the settlements of the month before (panel_xs_long MONTH_READY)
END_DAYS = 3  # a contract the exchange no longer lists may lack its last bars when it ended this close to the round's day
PERCENT_LIKE = 0.002  # the median of the names' median |funding| a day; about 0.0003 as a fraction, 0.03 as a percent
TENS = (10.0, 100.0, 1000.0, 10000.0)
SHOW = 40
# Dead contracts that must be in the store, with the first and last day they may end on. The settlement days of the
# first five are from exchangeInfo on 2026-12-17; LUNAUSDT is the 2022-05 collapse. BTCUSDT and ETHUSDT check the start
SENTINELS = {
    "SCUSDT": ("2022-06-15", "2022-06-18"), "FTTUSDT": ("2022-11-12", "2022-11-15"),
    "RAYUSDT": ("2022-11-13", "2022-11-16"), "BNXUSDT": ("2025-03-15", "2025-03-18"),
    "MKRUSDT": ("2025-09-06", "2025-09-09"), "LUNAUSDT": ("2022-05-09", "2022-06-30"),
}
STARTS = {"BTCUSDT": "2019-09-30", "ETHUSDT": "2019-12-31"}
# (contract id, day): why the jump on that day is real, or why the file starts on that day, long after the listing or
# after months without a bar. Empty until a full store has been looked at
ACCEPTED = {}


class BadStore(Exception):
    """The store is not fit for a study. failures has every reason."""

    def __init__(self, failures):
        self.failures = failures
        super().__init__(f"data/panel_xs_long is not fit to use, {len(failures)} failures: " + "; ".join(failures[:5]))


def _json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def check_file(row, store, through, today):
    """(failures, warnings, median |funding| a day or None) for one contract's file."""
    bad, odd = [], []
    path = os.path.join(store, row["file"])
    try:
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        frame = pl.read_life(row, store)
    except (OSError, ValueError) as exc:
        return [f"{row['file']} cannot be read ({type(exc).__name__})"], [], None
    if digest != row["sha256"]:
        bad.append("the file is not the one index.csv describes (sha256)")
    if tuple(frame.columns) != pl.COLUMNS or not len(frame):
        return [*bad, "the file has the wrong columns or no row"], [], None
    parsed = pd.to_datetime(frame["date"], format="%Y-%m-%d", errors="coerce")
    if parsed.isna().any():
        return [*bad, f"a row without a date ({int(parsed.isna().sum())})"], [], None
    days = frame["date"].tolist()
    twice = sorted(d for d, n in collections.Counter(days).items() if n > 1)
    if twice:
        bad.append(f"{len(twice)} days twice, first {twice[0]}")
    if days != sorted(days):
        bad.append("the days are out of order")
    if max(days) >= today:
        bad.append(f"a bar of {max(days)}, a day that is not over")
    frame = frame.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    close, high, low = frame["close"], frame["high"], frame["low"]
    base, usd = frame["volume_base"], frame["volume_usd"]

    shape = (low > 0) & (low <= close) & (close <= high) & (base >= 0) & (usd >= 0)
    if not shape.all():
        at = frame.index[~shape]
        bad.append(f"{len(at)} bars whose close is outside their range or without a number, first {frame['date'][at[0]]}")
    mean = (usd / base).where(base > 0)
    off = (mean < low * 0.99) | (mean > high * 1.01)
    if off.sum() > max(1, 0.01 * len(frame)):
        bad.append(f"{int(off.sum())} days whose USD volume over base volume is outside the day's range, first "
                   f"{frame['date'][frame.index[off][0]]}: the volume columns are not in the stated units")

    holes = pl.missing_runs(days)
    gone = sum(pl.days_between(a, b) + 1 for a, b in holes)
    if gone > max(HOLE_DAYS, HOLE_SHARE * len(frame)):
        bad.append(f"{gone} days missing inside its life, first {holes[0][0]}..{holes[0][1]}")
    elif gone:
        odd.append(f"{gone} days missing inside its life ({holes[0][0]})")

    prev = close.shift(1)
    away = pd.concat([low / prev, prev / high], axis=1).max(axis=1)
    move = (close / prev).where(prev > 0)
    size = move.where(move >= 1, 1 / move)
    wide = high / low
    for i in frame.index[(away >= pl.PRICE_BREAK) | ((size >= 8) & (wide >= 8))]:
        day = frame["date"][i]
        if (row["id"], day) in ACCEPTED:
            continue
        if away[i] >= pl.PRICE_BREAK:
            bad.append(f"{day}: the day's whole range is {away[i]:.1f} times away from the last close "
                       f"({prev[i]:g} to {close[i]:g}), as an unadjusted redenomination")
        elif any(abs(size[i] / ten - 1) <= 0.1 for ten in TENS):
            bad.append(f"{day}: the close went from {prev[i]:g} to {close[i]:g}, near a power of ten, in one bar; look, and "
                       "put it into ACCEPTED if it is real")

    traded = frame[base > 0]
    if not len(traded):
        return [*bad, "no day with volume"], odd, None
    if row["alive"] == "1":
        if days and max(days) < through:
            bad.append(f"alive, but its last day is {max(days)} and the round's is {through}")
        elif pl.days_between(traded["date"].iloc[-1], through) >= STALE_DAYS:
            bad.append(f"alive, but it has not traded since {traded['date'].iloc[-1]}")
    elif traded["date"].iloc[-1] != frame["date"].iloc[-1]:
        bad.append(f"dead since {traded['date'].iloc[-1]}, but flat bars follow to {frame['date'].iloc[-1]}")

    whole = traded[traded["partial"] == 0]
    none = whole[whole["funding_rate"].isna()]
    if row["alive"] != "1":  # the API no longer answers for it, and the archive has a month's settlements once it is over
        funded = traded["date"][traded["funding_rate"].notna()].max()
        open_month = pl.shift(through, -MONTH_FILE_DAYS)[:7]
        late = none["date"].str[:7].ge(open_month) & none["date"].gt(funded if isinstance(funded, str) else "")
        if late.any():
            odd.append(f"its last {int(late.sum())} days have no funding yet ({none['date'][late].iloc[0]} on): the archive "
                       "has a month's settlements after it ends")
            none = none[~late]
    if len(none) > max(UNFUNDED_DAYS, UNFUNDED_SHARE * len(whole)):
        bad.append(f"{len(none)} of {len(whole)} traded days without funding, first {none['date'].iloc[0]}")
    paid = traded["funding_rate"].dropna().abs()
    return bad, odd, float(paid.median()) if len(paid) >= 5 else None


def check(store=None, allow=(), max_age=MAX_AGE, now=None):
    """{failures, warnings, rows, through, ...} for the store. Reads every file once."""
    store = store or pl.STORE
    today = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    meta, census = _json(os.path.join(store, "meta.json")), _json(os.path.join(store, "census.json")).get("symbols", {})
    index, allow = pl.read_index(store), set(allow)
    whole, names, odd = [], collections.OrderedDict(), []
    through = meta.get("complete_to")
    out = {"through": through, "rows": [], "failures": whole, "warnings": odd, "contracts": 0, "alive": 0, "dead": 0}

    def name_fails(symbol, why):
        names.setdefault(symbol, []).append(why)

    if not through or not index or not census:
        whole.append(f"the first round is not finished ({len(meta.get('done') or {})} of {len(census)} contracts built): no "
                     "study can use the store yet")
        return out
    if max_age is not None and pl.days_between(through, today) > max_age:
        whole.append(f"the last finished round ends {through}, more than {max_age} days ago")

    by_symbol = {}
    for row in index:
        by_symbol.setdefault(row["symbol"], []).append(row)
    good = [row for row in index if row["state"] == "ok"]
    for symbol, seen in census.items():
        rows = by_symbol.get(symbol, [])
        ok, empty = [r for r in rows if r["state"] == "ok"], [r for r in rows if r["state"] == "empty"]
        if not rows and (seen.get("onboard_date") or "") > through:
            continue  # listed since: the round now running brings it in
        if not rows:
            name_fails(symbol, "listed by the exchange or its archive, not in the store")
        elif rows[0]["state"] == "refused":
            name_fails(symbol, f"refused by the puller: {rows[0]['reason']}")
        elif ok and (ok[-1]["alive"] == "1") != (ok[-1]["status"] == "TRADING"):
            name_fails(symbol, f"status {ok[-1]['status']}, but the index has alive {ok[-1]['alive']}")
        for row in empty:
            if row["status"] == "TRADING" and row["onboard_date"] <= through:
                name_fails(symbol, f"trading, and the store has no day of it: {row['reason']}")
            elif row["status"] != "TRADING" and seen.get("archived") and not ok:
                odd.append(f"{symbol}: in the archive, {row['reason']}")
        for row in ok:
            own = pl.contract_of(seen, row["first_day"], row["last_day"])
            if own is seen or pl.coin_type(seen):
                continue
            if row["kind"] == seen["contract_type"] != own.get("contract_type"):
                name_fails(symbol, f"{row['id']} ended {row['last_day']} and has the type {row['kind']} of the contract "
                                   f"listed {seen['onboard_date']}")
            elif row["kind"] == "unknown" and row["last_day"] >= pl.TRADFI_FROM:
                odd.append(f"{row['id']}: ended {row['last_day']} and its ticker is now a {seen['contract_type']} "
                           f"{seen['underlying_type']} contract; its own type is not known, taken as "
                           + ("a coin" if row["crypto"] == "1" else "no coin"))

    for symbol, (first, last) in SENTINELS.items():
        ends = [r["last_day"] for r in by_symbol.get(symbol, ()) if r["state"] == "ok" and r["alive"] != "1"]
        if not any(first <= end <= last for end in ends):
            whole.append(f"survivorship: {symbol} ended between {first} and {last}; the store has "
                         f"{'it ending ' + ', '.join(ends) if ends else 'no dead contract of it'}")
    for symbol, latest in STARTS.items():
        starts = [r["first_day"] for r in by_symbol.get(symbol, ()) if r["state"] == "ok"]
        if not starts or min(starts) > latest:
            whole.append(f"survivorship: {symbol} traded before {latest}; the store starts {min(starts, default='nowhere')}")
    starts = collections.Counter(r["first_day"] for r in good)
    for day, count in starts.most_common(3):
        if count > SAME_START:
            whole.append(f"survivorship: {count} contracts start on {day}: a pull that reached back only so far, not a listing day")
    for row in good:
        if row["alive"] != "1" and row["status"] == "not_listed" and pl.days_between(row["last_day"], through) < END_DAYS:
            odd.append(f"{row['id']}: ended {row['last_day']}, next to the round's last day: its last bars may come with the "
                       "next round only")
    living, late = [r for r in good if r["alive"] == "1"], []
    for row in living:
        if row["onboard_date"]:
            behind = pl.days_between(row["onboard_date"], row["first_day"])
            why = f"listed {row['onboard_date']}, its file starts {row['first_day']}, {behind} days later"
        else:  # its listing day lies in an earlier life. Flat bars show that it had stopped; no bar at all may be a hole
            behind = int(row["gap_absent"] or 0)
            why = (f"{row['id']} starts {row['first_day']} after {row['starts_by']}, and the exchange gives it no new "
                   "listing date")
        if (row["id"], row["first_day"]) in ACCEPTED:
            continue
        if behind > LATE_WARN:
            late.append(row["id"])
            (name_fails if behind > LATE_FAIL else lambda s, why: odd.append(f"{s}: {why}"))(row["symbol"], why)
        elif behind < -LATE_WARN:
            odd.append(f"{row['id']}: the exchange lists it since {row['onboard_date']}, its file starts {row['first_day']}")
    if len(late) > max(3, LATE_SHARE * len(living)):
        whole.append(f"survivorship: {len(late)} of {len(living)} live names start more than {LATE_WARN} days after their "
                     "listing, or have as many days without a bar before they went on")

    sizes = []
    for symbol, rows in by_symbol.items():
        rows = [r for r in rows if r["state"] == "ok"]
        for one, two in zip(rows, rows[1:]):
            if one["last_day"] >= two["first_day"]:
                name_fails(symbol, f"its lives overlap: {one['id']} to {one['last_day']}, {two['id']} from {two['first_day']}")
        for row in rows:
            bad, warn, size = check_file(row, store, through, today)
            for why in bad:
                name_fails(symbol, f"{row['id']}: {why}" if row["id"] != symbol else why)
            odd += [f"{row['id']}: {why}" for why in warn]
            if size is not None:
                sizes.append(size)
    if sizes and statistics.median(sizes) > PERCENT_LIKE:
        whole.append(f"funding: the median name pays {statistics.median(sizes):.4f} a day: a percent, not a fraction")

    for symbol, why in names.items():
        (odd if symbol in allow else whole).extend(f"{symbol}: {w}" for w in why)
    odd += [f"{s}: allowed, and nothing is wrong with it" for s in sorted(allow - set(names))]
    out["rows"] = [r for r in good if r["symbol"] not in names]
    out.update(contracts=len(good), alive=len(living), dead=len(good) - len(living))
    return out


def require(store=None, allow=(), max_age=MAX_AGE, now=None):
    """check(), or BadStore with every failure. What a study calls before it reads a price."""
    got = check(store, allow, max_age, now)
    if got["failures"]:
        raise BadStore(got["failures"])
    return got


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--allow", default="", help="names a study leaves out, comma separated")
    parser.add_argument("--max-age", type=int, default=MAX_AGE, help="days since the last finished round")
    args = parser.parse_args(argv)
    got = check(allow=[s.strip() for s in args.allow.split(",") if s.strip()], max_age=args.max_age, now=now)
    for label, found in (("WARN", got["warnings"]), ("FAIL", got["failures"])):
        for line in found[:SHOW]:
            print(f"{label} {line}")
        if len(found) > SHOW:
            print(f"{label} and {len(found) - SHOW} more")
    print(f"SUMMARY check_panel_long: {'NOT FIT' if got['failures'] else 'fit to use'} through {got['through']}; "
          f"{got['contracts']} contracts, {got['alive']} alive, {got['dead']} dead; {len(got['failures'])} failures, "
          f"{len(got['warnings'])} warnings")
    return 1 if got["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())

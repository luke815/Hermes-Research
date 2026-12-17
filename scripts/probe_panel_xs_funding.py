"""Read-only: how far funding_rate and oi_usd reach in data/panel_xs, per live Binance name.

Why (2026-12-17 audit): the long/short board's fund_pct was the same for every name across the 2026-12-07 and
2026-12-14 weeks and the 2026-12-16 board, and every row had fund_bps_day and oi_chg30 null. The code says no writer
has added funding_rate to an existing panel_xs row since the A1 swap of 2026-11-20 (panel_append, the only daily
writer, writes kline columns; listed_pull adds funding only to a file without the column; the funding_sum daemon
writes a name's sum once), and no daily writer writes oi_usd for a live name. That is a reading of the code; an
earlier look found both columns frozen. This reads the files and says how far each one reaches. It never writes a file
and never calls a vendor.

Per live Binance name (data/universe.csv, delisted 0: the list panel_append and panel_xs_funding read), from
data/panel_xs/binance_<SYMBOL>.csv: the last date with a close, with funding_rate and with oi_usd, how many rows carry
each, how many closes come after the last funding day, and the 30-day median volume_usd. Beside it, the last date in
data/funding_sum/binance_<SYMBOL>.csv, the A1 source the panel's funding was rewritten from.

Usage: sh scripts/py scripts/probe_panel_xs_funding.py [--root DIR] [--names A,B] [--top N] [--all]
  --root   the repository to read (default: the one this script is in), so a copy of the script can be run on the
           box before it is merged
  --names  list these names in the table too (ICNT or ICNTUSDT)
  --top    list the N live names with the largest 30-day median volume_usd (default 12)
  --all    list every live name
Prints the newest-date counts, the table, and one SUMMARY line, last. Exit 0; 2 when the root has no data/panel_xs
or no data/universe.csv.
"""

import argparse
import os
import sys
from collections import Counter

# procmgr and cron start from a clean environment without the user site, where pandas lives on the box
_SITE = "/opt/data/.local/lib/python3.14/site-packages"
if os.path.isdir(_SITE) and _SITE not in sys.path:
    sys.path.insert(0, _SITE)

import pandas as pd  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WANTED = ("date", "close", "funding_rate", "oi_usd", "volume_usd")
SHOW_DATES = 6  # newest dates listed by count per column; the rest are counted


def live_names(root):
    """Live Binance symbols in file order, each once, as append_panel_xs.live_names reads them."""
    universe = pd.read_csv(os.path.join(root, "data", "universe.csv"))
    listed = universe[(universe.exchange == "binance") & (universe.delisted == 0)]
    return list(dict.fromkeys(listed.symbol))


def last_line_date(path):
    """The date on a CSV's last line, from its last 4 KB, or None when the file is missing or has no rows."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 4096))
            lines = [ln for ln in handle.read().decode("utf-8", "replace").splitlines() if ln.strip()]
    except OSError:
        return None
    if not lines or lines[-1].startswith("date"):
        return None
    return lines[-1].split(",", 1)[0][:10]


def one(root, symbol):
    """The probe's record for one name. Every date is YYYY-MM-DD or None."""
    path = os.path.join(root, "data", "panel_xs", f"binance_{symbol}.csv")
    rec = {"symbol": symbol, "file": os.path.exists(path), "funding_col": False, "oi_col": False,
           "last_close": None, "last_funding": None, "n_funding": 0, "closes_after_funding": 0,
           "last_oi": None, "n_oi": 0, "vol30": None,
           "sum_last": last_line_date(os.path.join(root, "data", "funding_sum", f"binance_{symbol}.csv"))}
    if not rec["file"]:
        return rec
    try:
        frame = pd.read_csv(path, usecols=lambda c: c in WANTED)
    except (ValueError, OSError) as exc:  # an unreadable file is named, not fatal
        rec["error"] = f"{type(exc).__name__}: {exc}"[:80]
        return rec
    if "date" not in frame.columns:
        rec["error"] = "no date column"
        return rec
    frame["date"] = frame["date"].astype(str).str.slice(0, 10)
    frame = frame.sort_values("date")
    def last(col):
        if col not in frame.columns:
            return None, 0
        has = frame[col].notna()
        return (frame.loc[has, "date"].iloc[-1] if has.any() else None), int(has.sum())
    rec["funding_col"], rec["oi_col"] = "funding_rate" in frame.columns, "oi_usd" in frame.columns
    rec["last_close"], _ = last("close")
    rec["last_funding"], rec["n_funding"] = last("funding_rate")
    rec["last_oi"], rec["n_oi"] = last("oi_usd")
    if "close" in frame.columns:
        after = frame["close"].notna() & ((frame["date"] > rec["last_funding"]) if rec["last_funding"] else True)
        rec["closes_after_funding"] = int(after.sum())
    if "volume_usd" in frame.columns:
        tail = frame["volume_usd"].dropna().tail(30)
        rec["vol30"] = float(tail.median()) if len(tail) else None
    return rec


def probe(root):
    """Records for every live Binance name, in data/universe.csv order."""
    return [one(root, symbol) for symbol in live_names(root)]


def newest(records, key):
    """'2026-11-18 x812, 2026-11-17 x40, none x28': the dates a column ends on, most names first."""
    counts = Counter(r[key] or "none" for r in records if r["file"])
    shown = counts.most_common(SHOW_DATES)
    text = ", ".join(f"{day} x{n}" for day, n in shown)
    rest = sum(counts.values()) - sum(n for _, n in shown)
    return text + (f", {len(counts) - len(shown)} more dates x{rest}" if rest else "")


def table(records):
    head = f"{'name':<16}{'close':<12}{'funding':<12}{'n_fund':>7}{'after':>6}  {'oi_usd':<12}{'n_oi':>5}{'vol30_m':>9}  sum_last"
    lines = [head]
    for r in records:
        if not r["file"]:
            lines.append(f"{r['symbol']:<16}no file")
            continue
        vol = f"{r['vol30'] / 1e6:.0f}" if r["vol30"] is not None else "-"
        lines.append(f"{r['symbol']:<16}{r['last_close'] or '-':<12}{r['last_funding'] or '-':<12}{r['n_funding']:>7}"
                     f"{r['closes_after_funding']:>6}  {r['last_oi'] or '-':<12}{r['n_oi']:>5}{vol:>9}  "
                     f"{r['sum_last'] or '-'}" + (f"  {r['error']}" if r.get("error") else ""))
    return lines


def summary(records):
    """One line: where funding_rate and oi_usd end across the live files, and the A1 source beside them."""
    files = [r for r in records if r["file"]]
    funded = [r["last_funding"] for r in files if r["last_funding"]]
    top_day, top_n = Counter(funded).most_common(1)[0] if funded else (None, 0)
    oi = [r["last_oi"] for r in files if r["last_oi"]]
    sums = [r["sum_last"] for r in records if r["sum_last"]]
    after = sorted(r["closes_after_funding"] for r in files if r["last_funding"])
    closes = [r["last_close"] for r in files if r["last_close"]]
    return (f"SUMMARY probe panel_xs funding: {len(records)} live names, {len(files)} files, close to "
            f"{max(closes) if closes else 'none'}; funding_rate mostly to {top_day or 'none'} ({top_n} names), newest "
            f"{max(funded) if funded else 'none'}, none on {len(files) - len(funded)}; closes after the last funding "
            f"day median {after[len(after) // 2] if after else 0}; oi_usd column on "
            f"{sum(r['oi_col'] for r in files)} files, values on {len(oi)} names, newest {max(oi) if oi else 'none'}; "
            f"funding_sum newest {max(sums) if sums else 'none'} ({len(sums)} names)")


def report(records, names=(), top=12, every=False):
    """The lines main() prints, SUMMARY last."""
    files = [r for r in records if r["file"]]
    lines = [f"live binance names {len(records)}, files {len(files)}, funding_rate column on "
             f"{sum(r['funding_col'] for r in files)}, oi_usd column on {sum(r['oi_col'] for r in files)}",
             "newest close: " + newest(records, "last_close"),
             "newest funding_rate: " + newest(records, "last_funding"),
             "newest oi_usd: " + newest(records, "last_oi"),
             "newest data/funding_sum: " + newest([{**r, "file": True} for r in records], "sum_last")]
    wanted = {n if n.endswith("USDT") else n + "USDT" for n in names}
    if every:
        chosen = records
    else:
        liquid = sorted((r for r in files if r["vol30"] is not None), key=lambda r: -r["vol30"])[:top]
        chosen = liquid + [r for r in records if r["symbol"] in wanted and r not in liquid]
    lines += table(chosen)
    lines.append(summary(records))
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--names", default="")
    parser.add_argument("--top", type=int, default=12)
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)
    for need in (os.path.join("data", "panel_xs"), os.path.join("data", "universe.csv")):
        if not os.path.exists(os.path.join(args.root, need)):
            print(f"PROBE-REFUSED panel_xs funding: no {need} under {args.root}")
            return 2
    names = [n.strip().upper() for n in args.names.split(",") if n.strip()]
    for line in report(probe(args.root), names=names, top=args.top, every=args.all):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

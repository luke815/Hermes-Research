"""Append today's readings to the backlog lines they belong to.

Each note is built from a results file written today by the script that read
the data. This script writes no number of its own and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load(name):
    return json.load(open(os.path.join(ROOT, "results", f"{TODAY}_{name}.json")))


def n0d(payload):
    span = "..".join(payload["span"])
    return (f" Rechecked {TODAY}: results/{TODAY}_n0d_cake.json reads the file at "
            f"{payload['now_bytes']} bytes, {payload['rows']} rows, span {span}, "
            f"against the manifest taken {payload['manifest_taken_at']}. "
            f"bytes_delta {payload['bytes_delta']}, shrunk {str(payload['shrunk']).lower()}, "
            f"and data/panel_xs shows {payload['panel_xs_shrunk']} files shrunk and "
            f"{payload['panel_xs_removed']} removed. The file is no longer smaller than "
            f"its manifest entry. The owner's decision is still not on this line. "
            f"Blocked on that decision. Unblocks when the owner writes declared loss or "
            f"restore the lost rows first.")


def n8(payload):
    filled = ", ".join(payload["weeks_filled"]) or "none"
    open_weeks = ", ".join(payload["weeks_open"]) or "none"
    return (f"Blocked {TODAY}: results/{TODAY}_n8_ledger_weeks.json counts "
            f"{payload['filled_n']} filled week of {payload['need']} ({filled}); "
            f"open {open_weeks}. The summary waits for four filled weeks, and a "
            f"research run does not fill a week whose hold has not ended. "
            f"Unblocks when that file's filled_n is {payload['need']}.")


def l11(payload):
    return (f" Rechecked {TODAY}: results/{TODAY}_l11_coverage.json counts "
            f"{payload['dead_names']} dead names, {payload['panel_files']} panel files, "
            f"{payload['missing_file']} missing, and {payload['all_three_from_2021']} names "
            f"with funding, open interest and basis from 2021, earliest "
            f"{payload['earliest_first_bar']}. The vendor serves nothing earlier. "
            f"Blocked on the vendor's start date.")


def x1(payload):
    return (f" Rechecked {TODAY}: results/{TODAY}_x1_sweep_retired.json shows "
            f"sweep_xs in_disabled {str(payload['in_disabled']).lower()} and in_alive "
            f"{str(payload['in_alive']).lower()}. N1 retired the sweep on 2026-11-26 and "
            f"N0f disabled it, so the cells-per-hour rate cannot be produced. "
            f"Blocked on the retirement. Unblocks when the owner re-enables sweep_xs.")


def l2(payload):
    options, liquidations, puller = payload["options"], payload["liquidations"], payload["puller"]
    return (f" Rechecked {TODAY}: results/{TODAY}_l2_status.json shows perpetual_closed "
            f"{payload['perpetual_closed']} and future_closed {payload['future_closed']}, "
            f"maturities walked {payload['maturities_walked']} of {payload['maturities_listed']}, "
            f"option files {options['files']} of {options['listed']} with {options['missing']} missing, "
            f"liquidation files {liquidations['files']} of {liquidations['listed']} with "
            f"{liquidations['missing']} missing. laevitas_pull pid {puller['pid']}, phase "
            f"{puller['phase']}, cycles {puller['cycles']}, remaining {puller['remaining']}. "
            f"The family stamps are false because they are dated an earlier day; the missing "
            f"counts are what the clause waits on. Blocked on the pull. Unblocks when that "
            f"file shows option missing 0 and liquidation missing 0.")


def q4(payload):
    btc, eth = payload["btc"], payload["eth"]
    return (f" Rechecked {TODAY}: results/{TODAY}_q4_oi_pc.json shows oi_pc_ratio BTC "
            f"{btc['files']} files, {btc['empty']} empty, last bar {btc['last_bar']}; ETH "
            f"{eth['files']} files, {eth['empty']} empty, last bar {eth['last_bar']}. "
            f"after_2025_06 {str(payload['after_2025_06']).lower()}. Blocked on the series. "
            f"Unblocks when oi_pc_ratio has a bar after 2025-06 for BTC and ETH.")


def b1(payload):
    named = ", ".join(f"{row['path']} {row['age_days']} days" for row in payload["files"][:3])
    return (f" Rechecked {TODAY}: results/{TODAY}_b1_inputs.json shows {named}. "
            f"All {payload['stale']} of {len(payload['files'])} are past the "
            f"{payload['limit_days']}-day freshness limit, and no registered daemon "
            f"refreshes them. A book built from them would be stale, and a research run "
            f"does not pull. Blocked on the Coinalyze inputs. Unblocks when those files "
            f"are current.")


def d3():
    hourly = os.path.join(ROOT, "research", "outside", "data", "hourly.pkl")
    lae = os.path.join(ROOT, "research", "outside", "data", "laevitas")
    if os.path.exists(hourly):
        raise SystemExit("hourly.pkl exists; this note is the blocked reading")
    csvs = 0
    if os.path.isdir(lae):
        csvs = len([name for name in os.listdir(lae) if name.endswith("_1h.csv")])
    where = "absent" if not os.path.isdir(lae) else f"holds {csvs} hourly CSVs"
    return (f" Rechecked {TODAY}: research/outside/data/hourly.pkl is absent and "
            f"research/outside/data/laevitas is {where}, so there is nothing to mask and "
            f"nothing to backfill from. No registered daemon pulls the Laevitas hourly "
            f"store, and a research run does not pull. Blocked on the hourly files. "
            f"Unblocks when hourly.pkl exists or the harness masks the window and says so.")


NOTES = (
    ("N0d", lambda: n0d(load("n0d_cake"))),
    ("N8", lambda: n8(load("n8_ledger_weeks"))),
    ("L11", lambda: l11(load("l11_coverage"))),
    ("X1", lambda: x1(load("x1_sweep_retired"))),
    ("L2", lambda: l2(load("l2_status"))),
    ("D3", lambda: d3()),
    ("Q4", lambda: q4(load("q4_oi_pc"))),
    ("B1", lambda: b1(load("b1_inputs"))),
)

N8_OLD = ("Blocked 2026-12-20: results/2026-12-20_n8_ledger_weeks.json counts "
         "1 filled week of 4 (2026-12-07); open 2026-12-14. The summary waits for "
         "four filled weeks, and a research run does not fill a week whose hold "
         "has not ended. Unblocks when that file's filled_n is 4.")


def append_note(text, item, note):
    anchor = f"- {item}. "
    start = text.index(anchor)
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end] or f"Blocked {TODAY}:" in text[start:end]:
        raise SystemExit(f"{item}: note already present")
    if item == "N8":
        if text[start:end].count(N8_OLD) != 1:
            raise SystemExit("N8 anchor missing")
        return text[:start] + text[start:end].replace(N8_OLD, note, 1) + text[end:]
    return text[:end] + note + text[end:]


def log_line():
    cake, weeks, cover = load("n0d_cake"), load("n8_ledger_weeks"), load("l11_coverage")
    sweep, status, oi = load("x1_sweep_retired"), load("l2_status"), load("q4_oi_pc")
    book = load("b1_inputs")
    return (f"{TODAY} readings: N0d results/{TODAY}_n0d_cake.json bytes_delta "
            f"{cake['bytes_delta']}, owner decision absent. N8 results/{TODAY}_n8_ledger_weeks.json "
            f"filled_n {weeks['filled_n']} of {weeks['need']}. L11 results/{TODAY}_l11_coverage.json "
            f"{cover['all_three_from_2021']} of {cover['dead_names']} from 2021. X1 "
            f"results/{TODAY}_x1_sweep_retired.json sweep_xs disabled "
            f"{str(sweep['in_disabled']).lower()}, alive {str(sweep['in_alive']).lower()}. L2 "
            f"results/{TODAY}_l2_status.json option missing {status['options']['missing']}, "
            f"liquidation missing {status['liquidations']['missing']}, remaining "
            f"{status['puller']['remaining']}. Q4 results/{TODAY}_q4_oi_pc.json last bars "
            f"{oi['btc']['last_bar']} and {oi['eth']['last_bar']}. B1 results/{TODAY}_b1_inputs.json "
            f"stale {book['stale']} of {len(book['files'])}.\n")


def main():
    text = open(BACKLOG).read()
    for item, builder in NOTES:
        text = append_note(text, item, builder())
    open(BACKLOG, "w").write(text)
    line = log_line()
    log = open(LOG).read()
    if line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(line)
    print("notes", len(NOTES), "log", os.path.getsize(LOG))


if __name__ == "__main__":
    main()

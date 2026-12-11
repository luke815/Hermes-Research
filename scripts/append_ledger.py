"""Append today's ledger row from reports/heat_data.json. Idempotent on date.

research/ledger.csv is box-only and gitignored: there is no copy on GitHub. It is rewritten through a temp file
beside it, flushed, synced and renamed, so a full disk (2026-11-29) or a killed step leaves the old file whole
instead of a truncated one. A ledger that exists but is empty or has no header line is refused (exit 1), not
started again. recover runs this after the heat step (contract C8). Only the newest heat day is appended; days the
heat was not rebuilt for are not reconstructed here.
"""
import json
import os
from pathlib import Path

import pandas as pd

ROOT = Path("/opt/data/workspace/regime-tester")
HEAT = ROOT / "reports" / "heat_data.json"
LEDGER = ROOT / "research" / "ledger.csv"
HEADER = "date,heat,forecast_10d,btc_price,prior_forecast_date,prior_forecast,realized_10d,direction_right"


def write_atomic(path: Path, text: str) -> None:
    """tmp beside path, flushed and synced, then renamed over it; a failed write removes the tmp and raises.

    The tmp keeps path's suffix (.ledger.<pid>.tmp.csv), so the *.csv rule in .gitignore covers one a killed step
    leaves behind: it holds the whole box-only ledger and must never be committed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp{path.suffix}")
    try:
        with open(tmp, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ledger_row(heat: dict) -> str:
    date = heat["dates"][-1]
    forecast = heat["predicted"][-1]
    price = heat["price"][-1]
    score = heat["heat"][-1]
    ten = pd.Timestamp(date, tz="UTC") - pd.Timedelta(days=10)
    prior_date = ten.date().isoformat()
    prior_forecast = None
    if prior_date in heat["dates"]:
        prior_forecast = heat["predicted"][heat["dates"].index(prior_date)]
    # realized_10d is the return over the NEXT ten days, so today's row cannot have
    # one yet. scripts/fix_ledger_forward.py fills a row once the horizon elapses.
    realized = None
    direction = ""
    return ",".join([
        date,
        f"{score:.4f}",
        "" if forecast is None else f"{forecast:.5f}",
        f"{price:.1f}",
        prior_date,
        "" if prior_forecast is None else f"{prior_forecast:.5f}",
        "" if realized is None else f"{realized:.5f}",
        direction,
    ])


def append(heat_path: Path = None, ledger_path: Path = None) -> tuple:
    """Replace or add the newest heat day's row. Returns (row, data rows in the file)."""
    heat = json.loads(Path(heat_path or HEAT).read_text())
    path = Path(ledger_path or LEDGER)
    row = ledger_row(heat)
    lines = path.read_text().splitlines() if path.exists() else [HEADER]
    if not lines or not lines[0].startswith("date,"):
        # a file cut to nothing (or to no header) is a loss to restore, not a new ledger to start
        raise SystemExit(f"{path}: empty or no header line; not rewritten")
    kept = [line for line in lines if not line.startswith(row.split(",", 1)[0] + ",")]
    kept.append(row)
    write_atomic(path, "\n".join(kept) + "\n")
    return row, len(kept) - 1


def main() -> None:
    row, rows = append()
    print("appended", row)
    print("rows", rows)


if __name__ == "__main__":
    main()

"""One line in research/log.md for this run. The numbers come from the results files."""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "research", "log.md")
LINE = ("## 2026-12-19, readings\n\n"
        "N8: results/2026-12-19_n8_ledger_weeks.json counts 1 filled week of 4. "
        "L11: results/2026-12-19_l11_coverage.json counts 81 of 539 dead names from 2021, "
        "earliest 2021-08-07. X1: results/2026-12-19_x1_sweep_retired.json shows sweep_xs "
        "disabled and not alive. L2: results/2026-12-19_l2_status.json shows both families "
        "closed, option missing 12893, liquidation missing 11057. Q4: "
        "results/2026-12-19_q4_oi_pc.json shows last bars 2023-03-23 and 2023-09-21. "
        "B1: results/2026-12-19_b1_inputs.json shows 5 of 5 files stale, oldest 44 days.\n\n")


def main():
    text = open(LOG).read()
    if LINE.split("\n", 1)[0] in text.split("\n", 4)[0:4].__repr__() and "## 2026-12-19, readings" in text[:400]:
        raise SystemExit("line already present")
    if text.startswith("## 2026-12-19, readings"):
        raise SystemExit("line already present")
    open(LOG, "w").write(LINE + text)
    print("log", os.path.getsize(LOG))


if __name__ == "__main__":
    main()

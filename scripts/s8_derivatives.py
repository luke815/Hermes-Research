"""S8: record the derivatives and options family as the library holds it now.

The 2026-11-13 file was written before write_result existed and names library
1.1.0. The library is 1.2.0, so that file is not the current count. This script
reads the metadata and re-enumerates the cells. It scores no return.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from regime_tester.derivatives import DERIVATIVES_META, market_measures  # noqa: E402
from regime_tester.indicators import LIBRARY_VERSION, META  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
import s2_enumerate  # noqa: E402

FAMILIES = ("options", "derivatives")
ASSETS = ("btc", "eth")
# Named by the S8 spec and absent from the library: the tenor basis curve is
# shorter than every minimum history, no butterfly series is served, the
# put-call ratio needs an endpoint that returns a server error, SOL is not in
# the store, and the Hyperliquid aggregate has no series on disk.
ABSENT = ("basis_tenor_curve", "butterfly", "put_call_ratio", "sol", "hyperliquid_aggregate")


def family_of(meta):
    return meta[0]


def held_measures(frame):
    """Measure names the store built, stripped of the asset suffix."""
    return {name[:-4] for name in frame.columns if name.endswith(("_btc", "_eth"))}


def absent_from(store):
    """The spec's named series that the library does not build from the store.

    store is the set of measure names market_measures() produced. A name in
    ABSENT is absent by definition; a library measure missing from the store is
    absent too, and the caller records both rather than filling either.
    """
    return sorted(set(ABSENT) | (set(DERIVATIVES_META) - set(store)))


def measure_counts():
    """Measures per family, and the per-asset columns the library builds.

    META lists each market measure once and again with an _btc and an _eth
    suffix. indicators() only emits the suffixed columns, so the count is those.
    """
    counts = {family: 0 for family in FAMILIES}
    for meta in DERIVATIVES_META.values():
        counts[family_of(meta)] += 1
    columns = {family: 0 for family in FAMILIES}
    for name, meta in META.items():
        if family_of(meta) in FAMILIES and name.endswith(tuple(f"_{asset}" for asset in ASSETS)):
            columns[family_of(meta)] += 1
    return counts, columns


def cells_for(facts):
    """Re-enumerate, counting only the per-asset columns the library builds.

    The enumerator walks every META key, including the unsuffixed copy of each
    market measure. Those copies have no coverage, so they are skipped for a
    different reason than the columns, and a share of the family total would
    count them. Each built column is counted on its own.
    """
    by_family = {family: {"cells": 0, "testable": 0, "skipped": 0, "columns": 0} for family in FAMILIES}
    seen = []
    for name, meta in META.items():
        family, inputs, min_history, kind = meta
        if family not in FAMILIES or not name.endswith(tuple(f"_{asset}" for asset in ASSETS)):
            continue
        seen.append(name)
        by_family[family]["columns"] += 1
        for transform in s2_enumerate.TRANSFORMS:
            for threshold in s2_enumerate.THRESHOLDS:
                direction = "below" if threshold <= 20 else "above"
                for timeframe in s2_enumerate.TIMEFRAMES:
                    for target in s2_enumerate.targets_for(timeframe):
                        for universe in s2_enumerate.UNIVERSES:
                            for conditioning in s2_enumerate.CONDITIONING:
                                cell = s2_enumerate.make(
                                    name, family, inputs, min_history, kind, transform,
                                    direction, threshold, target, universe, conditioning,
                                    timeframe, facts)
                                by_family[family]["cells"] += 1
                                slot = "skipped" if cell["status"] == "skipped" else "testable"
                                by_family[family][slot] += 1
    if len(seen) != len(set(seen)):
        raise RuntimeError("a built column is counted twice")
    return {
        "measures_enumerated": len(seen),
        "cells": sum(row["cells"] for row in by_family.values()),
        "testable": sum(row["testable"] for row in by_family.values()),
        "skipped": sum(row["skipped"] for row in by_family.values()),
        "by_family": by_family,
        "duplicate_ids": len(seen) - len(set(seen)),
    }


def record():
    counts, columns = measure_counts()
    facts = s2_enumerate.panel_facts()
    enumerated = cells_for(facts)
    held = held_measures(market_measures())
    missing = absent_from(held)
    if not missing:
        raise RuntimeError("the store holds every named series, which the spec says it does not")
    return {
        "item": "S8",
        "library_version": LIBRARY_VERSION,
        "measures": counts,
        "columns": columns,
        "columns_total": sum(columns.values()),
        "assets": list(ASSETS),
        "cells_after": enumerated,
        "duplicate_ids": enumerated["duplicate_ids"],
        "absent": missing,
        "verdict": "recorded, not admitted",
    }


def main():
    payload = record()
    out = write_result("s8_derivatives", payload, inputs=["data/panel.csv"])
    print(out)


if __name__ == "__main__":
    main()

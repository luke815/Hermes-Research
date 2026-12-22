"""S8: record the derivatives and options family as the library holds it now.

The 2026-11-13 file was written before write_result existed and names library
1.1.0. The library is 1.2.0, so that file is not the current count. This script
reads the metadata and re-enumerates the cells. It scores no return.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from regime_tester.derivatives import DERIVATIVES_META  # noqa: E402
from regime_tester.indicators import LIBRARY_VERSION, META  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
import s2_enumerate  # noqa: E402

FAMILIES = ("options", "derivatives")
ASSETS = ("btc", "eth")


def family_of(meta):
    return meta[0]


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
    """Re-enumerate and keep the per-asset columns the library builds.

    The enumerator walks every META key, including the unsuffixed copy of each
    market measure, and those copies are not columns. It counts by family, so
    the built columns are that family's count times the share of its keys that
    are columns. The share is exact: two suffixes for three keys.
    """
    counted = s2_enumerate.enumerate_cells(facts)
    built = [name for name in META if name.endswith(tuple(f"_{asset}" for asset in ASSETS))
             and family_of(META[name]) in FAMILIES]
    by_family = {}
    for family in FAMILIES:
        names = [name for name in built if family_of(META[name]) == family]
        keys = [name for name, meta in META.items() if family_of(meta) == family]
        full = counted["by_family"].get(family, {"cells": 0, "testable": 0, "skipped": 0})
        if not keys or full["cells"] % len(keys) != 0:
            raise RuntimeError(f"{family}: the enumerator count is not a whole number of measures")
        if len(names) * 3 != len(keys) * 2:
            raise RuntimeError(f"{family}: expected two suffixed columns per measure, got {len(names)} of {len(keys)}")
        per_measure = full["cells"] // len(keys)
        cells = per_measure * len(names)
        testable = full["testable"] // len(keys) * len(names)
        by_family[family] = {"cells": cells, "testable": testable, "skipped": cells - testable,
                             "columns": len(names)}
    return {
        "measures_enumerated": len(built),
        "cells": sum(row["cells"] for row in by_family.values()),
        "testable": sum(row["testable"] for row in by_family.values()),
        "skipped": sum(row["skipped"] for row in by_family.values()),
        "by_family": by_family,
        "duplicate_ids": len(built) - len(set(built)),
    }


def record():
    counts, columns = measure_counts()
    facts = s2_enumerate.panel_facts()
    enumerated = cells_for(facts)
    return {
        "item": "S8",
        "library_version": LIBRARY_VERSION,
        "measures": counts,
        "columns": columns,
        "columns_total": sum(columns.values()),
        "assets": list(ASSETS),
        "cells_after": enumerated,
        "duplicate_ids": enumerated["duplicate_ids"],
        "verdict": "recorded, not admitted",
    }


def main():
    payload = record()
    out = write_result("s8_derivatives", payload, inputs=["data/panel.csv"])
    print(out)


if __name__ == "__main__":
    main()

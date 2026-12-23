"""Record whether D3's hourly files exist.

The clause is done when research/outside/data/hourly.pkl has no gap longer
than one hour in the named window, or the harness masks that window. This
script only records whether the file and the hourly directory exist. It does
not pull and it does not mask anything.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOURLY = os.path.join(ROOT, "research", "outside", "data", "hourly.pkl")
LAEVITAS = os.path.join(ROOT, "research", "outside", "data", "laevitas")


def reading():
    csvs = 0
    if os.path.isdir(LAEVITAS):
        csvs = len([name for name in os.listdir(LAEVITAS) if name.endswith("_1h.csv")])
    return {
        "item": "D3",
        "hourly_pkl": os.path.exists(HOURLY),
        "laevitas_dir": os.path.isdir(LAEVITAS),
        "hourly_csvs": csvs,
    }


def main():
    payload = reading()
    path = write_result("d3_hourly", payload, inputs=["research/outside/data"])
    print(f"hourly_pkl {payload['hourly_pkl']} laevitas_dir {payload['laevitas_dir']} "
          f"csvs {payload['hourly_csvs']}")
    print(path)


if __name__ == "__main__":
    main()

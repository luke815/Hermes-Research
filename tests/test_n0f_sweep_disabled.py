"""N0f counts sweep_xs stopped only when it is disabled and not alive.

The lists are the ones n0_check writes. A sweep that is alive, or missing
from disabled, must not count, including when both are true together.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n0f_sweep_disabled as n0f


class SweepDisabled(unittest.TestCase):
    def test_alive_or_not_disabled_is_not_stopped(self):
        off = n0f.sweep_row({
            "disabled": ["sweep_xs"],
            "alive": ["panel_append"],
        })
        self.assertTrue(off["in_disabled"])
        self.assertFalse(off["in_alive"])
        self.assertTrue(n0f.stopped(off))

        alive = n0f.sweep_row({
            "disabled": ["sweep_xs"],
            "alive": ["sweep_xs", "panel_append"],
        })
        self.assertTrue(alive["in_disabled"])
        self.assertTrue(alive["in_alive"])
        self.assertFalse(n0f.stopped(alive))

        missing = n0f.sweep_row({
            "disabled": [],
            "alive": ["panel_append"],
        })
        self.assertFalse(missing["in_disabled"])
        self.assertFalse(missing["in_alive"])
        self.assertFalse(n0f.stopped(missing))


if __name__ == "__main__":
    unittest.main()

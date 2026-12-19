"""X1 stays blocked while sweep_xs is disabled and not alive."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import x1_sweep_retired as x1  # noqa: E402


class Retirement(unittest.TestCase):
    def test_disabled_and_dead_blocks(self):
        row = x1.reading({"disabled": ["sweep_xs"], "alive": ["scheduler"]})
        self.assertTrue(x1.blocked_on_retirement(row))
        self.assertFalse(row["in_alive"])

    def test_an_alive_sweep_does_not_block(self):
        row = x1.reading({"disabled": [], "alive": ["sweep_xs"]})
        self.assertFalse(x1.blocked_on_retirement(row))


if __name__ == "__main__":
    unittest.main()

"""N0c records the audit lines that name N1, and only those.

A line about another item must not count as N1 still open. A line that
says N1 is marked Done with no record must.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n0c_audit as n0c


class AuditListsN1(unittest.TestCase):
    def test_only_an_n1_line_counts_as_listed(self):
        other = [
            "X1: cites results/sweeps/counter.json, which no provenance stamp",
            "L2: cites results/2026-11-17_l2_closed_family.json, which no provenance stamp",
        ]
        self.assertEqual(n0c.n1_lines(other), [])
        missing = "N1: marked Done in the backlog with no done_check record"
        named = n0c.n1_lines(other + [missing])
        self.assertEqual(named, [missing])
        self.assertTrue(any(n0c.MISSING in line for line in named))
        # a line that mentions N1 later is about the other item
        self.assertEqual(n0c.n1_lines(["X1: N1 is named in the note"]), [])


if __name__ == "__main__":
    unittest.main()

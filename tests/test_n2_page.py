"""N2 reads the page corrections; it does not invent them.

A page missing the positioning chip, the PASS3 caveat, the withdrawn book
or the heat line must not count as showing the corrections.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n2_page as n2


PAGE = (
    '<h3>Positioning <span class="chip">scored, not a watch level</span></h3>'
    '<div class="foot">PASS3 refutation</div>'
    "paper book, withdrawn pending review"
    '<div class="foot">Trend composite, context only. Not validated</div>'
)


class N2Page(unittest.TestCase):
    def test_a_page_missing_a_correction_does_not_count(self):
        marks = n2.page_marks(PAGE)
        self.assertTrue(marks["positioning_card"])
        self.assertTrue(marks["pass3_caveat"])
        self.assertTrue(marks["book_withdrawn"])
        self.assertTrue(marks["heat_context_only"])
        kept = PAGE.replace("scored, not a watch level", "kept")
        self.assertFalse(n2.page_marks(kept)["positioning_card"])
        self.assertTrue(n2.page_marks(kept)["book_withdrawn"])
        shown = PAGE.replace("paper book, withdrawn pending review", "paper book")
        self.assertFalse(n2.page_marks(shown)["book_withdrawn"])
        self.assertFalse(n2.page_marks(PAGE.replace("PASS3 refutation", "PASS3"))["pass3_caveat"])
        self.assertFalse(n2.page_marks(PAGE.replace("Trend composite, context only.", "Heat"))["heat_context_only"])
        self.assertNotEqual(n2.sha256("a"), n2.sha256("b"))
        self.assertEqual(n2.sha256("a"), n2.sha256("a"))


if __name__ == "__main__":
    unittest.main()

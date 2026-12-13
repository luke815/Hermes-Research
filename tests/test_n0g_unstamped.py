"""N0g reads the reason from the file recover already wrote. A missing file is
not a missing field, and a step list without ls_board is not a passing step."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import n0g_unstamped as n0g  # noqa: E402


class UnstampedReason(unittest.TestCase):
    def test_reason_is_the_field(self):
        self.assertEqual(n0g.reason_of({"unstamped_reason": "ValueError: nan"}), "ValueError: nan")

    def test_a_missing_field_is_not_a_reason(self):
        self.assertIsNone(n0g.reason_of({"as_of": "2026-12-13"}))

    def test_no_record_is_not_a_reason(self):
        self.assertIsNone(n0g.reason_of(None))

    def test_ls_board_line_is_that_step(self):
        line = n0g.ls_board_line({"steps": [{"step": "assemble", "ok": True},
                                            {"step": "ls_board", "ok": True, "exit": 0}]})
        self.assertEqual(line["exit"], 0)

    def test_a_record_without_the_step_has_no_line(self):
        self.assertIsNone(n0g.ls_board_line({"steps": [{"step": "assemble"}]}))

    def test_a_record_without_steps_has_no_line(self):
        self.assertIsNone(n0g.ls_board_line({}))


if __name__ == "__main__":
    unittest.main()

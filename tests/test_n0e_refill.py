"""N0e: the refill record reads the scheduler's slot and the recover's ls_board key.

Run: python3 -m unittest tests.test_n0e_refill
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import n0e_refill_record as rec


class N0eRefill(unittest.TestCase):
    def test_last_slot_is_the_newest_hour(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            os.makedirs(results)
            for name in ("2026-12-17_refill_panel_xs.json",
                         "2026-12-17T08_refill_panel_xs.json",
                         "2026-12-17T19_refill_panel_xs.json"):
                with open(os.path.join(results, name), "w") as handle:
                    handle.write("{}")
            saved = rec.RESULTS
            rec.RESULTS = results
            try:
                slot, path = rec.last_slot()
            finally:
                rec.RESULTS = saved
        self.assertEqual(slot, "2026-12-17T19")
        self.assertTrue(path.endswith("2026-12-17T19_refill_panel_xs.json"))

    def test_rs7_counts_only_the_long_and_short_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "results"))
            os.makedirs(os.path.join(tmp, "dashboard", "keys"))
            slot = {"result": {"ok": True, "exit": 0,
                               "tail": '{"live_names": 1, "holes": 0}\n'}}
            with open(os.path.join(tmp, "results", "2026-12-17T19_refill_panel_xs.json"), "w") as handle:
                json.dump(slot, handle)
            recover = {"steps": [{"step": "ls_board", "ok": True, "exit": 0}]}
            with open(os.path.join(tmp, "results", "2026-12-17_recover.json"), "w") as handle:
                json.dump(recover, handle)
            board = {"as_of": "2026-12-16",
                     "longs": [{"rs7": 1.0}, {"rs7": None}],
                     "shorts": [{"rs7": -2.0}],
                     "excluded": [{"rs7": 9.0}],
                     "history": {"last_week": "2026-12-07"}}
            with open(os.path.join(tmp, "dashboard", "keys", "ls_board.json"), "w") as handle:
                json.dump(board, handle)
            saved_root, saved_results = rec.ROOT, rec.RESULTS
            rec.ROOT, rec.RESULTS = tmp, os.path.join(tmp, "results")
            try:
                payload = rec.read_state()
            finally:
                rec.ROOT, rec.RESULTS = saved_root, saved_results
        self.assertEqual(payload["last_slot"], "2026-12-17T19")
        self.assertEqual(payload["ls_board_rows"], 3)
        self.assertEqual(payload["ls_board_rs7_rows"], 2)
        self.assertEqual(payload["ls_board_history_last_week"], "2026-12-07")


if __name__ == "__main__":
    unittest.main()

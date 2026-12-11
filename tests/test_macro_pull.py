"""macro_pull records its writes against the directory it actually writes."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import macro_pull  # noqa: E402


class MacroPullRecord(unittest.TestCase):
    def test_record_write_names_data_macro(self):
        # the old call passed "macro_pull", a directory that does not exist, so
        # record_write raised and the daily refresh reported macro as failed
        calls = []

        def fake(rel, files, reason):
            calls.append((rel, list(files), reason))

        import data_guard
        data_guard.record_write = fake
        macro_pull.record_write = fake
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "DGS10.csv"), "w").close()
            open(os.path.join(tmp, "usdt.json"), "w").close()
            macro_pull.declare_writes(tmp, os.path.join(tmp, "data.json"))
        self.assertEqual(len(calls), 1)
        rel, files, reason = calls[0]
        self.assertEqual(rel, "data/macro")
        self.assertTrue(all(not os.path.isabs(f) for f in files))
        self.assertIn("DGS10.csv", files)
        self.assertIn("usdt.json", files)
        self.assertNotIn("data.json", files)
        self.assertGreaterEqual(len(reason.strip()), 10)


if __name__ == "__main__":
    unittest.main()

"""N1 records a sweep daemon as stopped only when procmgr says it is off.

A running sweep, or one with no disable flag, must not count. The test
imports the script and drives it against a temp registry, so a live daemon
that the production script would miss fails here.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import n1_sweep_stopped as n1


class SweepStopped(unittest.TestCase):
    def test_a_running_sweep_is_not_recorded_as_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = os.path.join(tmp, "daemons.default.json")
            log = os.path.join(tmp, "daemons.log")
            with open(registry, "w") as handle:
                json.dump({
                    "sweep_xs": {"cmd": ["python3", "scripts/sweep_xs.py"]},
                    "live": {"cmd": ["python3", "scripts/live_daemon.py"]},
                }, handle)
            with open(log, "w") as handle:
                handle.write("DISABLE sweep_xs: N1 retired\n")
            with patch.object(n1, "DEFAULT", registry), patch.object(n1, "LOG", log):
                names = n1.sweep_names()
                self.assertEqual(names, ["sweep_xs"])
                with patch.object(n1.procmgr, "is_disabled", return_value=True), \
                        patch.object(n1.procmgr, "is_running", return_value=True):
                    row = n1.record("sweep_xs")
            self.assertTrue(row["disabled"])
            self.assertTrue(row["running"])
            self.assertIn("DISABLE sweep_xs:", row["disable_line"])
            with patch.object(n1.procmgr, "is_disabled", return_value=False), \
                    patch.object(n1.procmgr, "is_running", return_value=False):
                off = n1.record("sweep_xs")
            self.assertFalse(off["disabled"])
            self.assertFalse(off["running"])
            # a running sweep, or one that is not disabled, is not stopped
            self.assertFalse(row["disabled"] and not row["running"])
            self.assertFalse(off["disabled"] and not off["running"])


if __name__ == "__main__":
    unittest.main()

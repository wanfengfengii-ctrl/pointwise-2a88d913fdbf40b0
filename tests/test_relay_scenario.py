"""Run the repository's relay acceptance scenarios through the unittest entry.

``relay_scenario.py`` drives real loopback processes for the reception desk
and both hall listeners exactly as documented in RELAY.md.
"""
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import relay_scenario  # noqa: E402


class RelayScenarioTests(unittest.TestCase):
    def test_baseline_ordered_checkin_scenario(self):
        relay_scenario.baseline()

    def test_terminal_stamp_first_feature_scenario(self):
        # feature() also runs the out-of-order Q-only protection case.
        relay_scenario.feature()


if __name__ == '__main__':
    unittest.main(verbosity=2)

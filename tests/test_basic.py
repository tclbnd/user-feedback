import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LedgerSmokeTest(unittest.TestCase):
    def test_quiet_snapshot(self):
        events = """NODES 2
LINK 0 1 2
LINK 1 0 3
0 XFER 0 1 25
9 INIT_SNAP settled 1
"""
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "quiet.txt"
            path.write_text(events)
            result = subprocess.run([ROOT / "chandysnap", "run", path],
                                    capture_output=True, text=True, check=True, timeout=10)
        report = json.loads(result.stdout)
        self.assertEqual(report["total_balance"], 1_000_000_000_000)
        self.assertEqual(report["final_balances"], [499_999_999_975, 500_000_000_025])
        self.assertEqual(report["snapshots"], [{
            "id": "settled",
            "nodes": [{"balance": amount, "claims": [], "locks": []}
                      for amount in report["final_balances"]],
            "in_transit": [{"from": 0, "to": 1, "messages": []},
                           {"from": 1, "to": 0, "messages": []}],
            "total": 1_000_000_000_000,
            "deadlock": [],
        }])


if __name__ == "__main__":
    unittest.main()

import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from engine import analyze


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "study.bin"

    def write(self, *rows):
        self.path.write_bytes(b"".join(struct.pack("<diid", *row) for row in rows))

    def run_analysis(self, times=(0, 1, 2), tau=2):
        return analyze(self.path, times, 0, tau, 1)

    def test_right_continuous_event_and_area(self):
        self.write((1, 1, 7, 1), (2, 0, 7, 1))
        group = self.run_analysis()["groups"][0]
        self.assertEqual(group["survival"], [1, 0.5, 0.5])
        self.assertAlmostEqual(group["rmst"], 1.5)
        self.assertAlmostEqual(group["stderr"][1], 0.5 / 2**0.5)

    def test_censor_only(self):
        self.write((1, 0, -7, 1), (2, 0, -7, 2))
        result = self.run_analysis()
        self.assertEqual(result["groups"][0]["survival"], [1, 1, 1])
        self.assertEqual(result["logrank"], {"df": 0, "chi2": 0})

    def test_complete_event(self):
        self.write((1, 1, 3, 1))
        group = self.run_analysis()["groups"][0]
        self.assertEqual(group["log_survival"], [0, None, None])
        self.assertEqual(group["stderr"], [0, 0, 0])

    def test_partial_record(self):
        self.path.write_bytes(b"123")
        self.assertEqual(self.run_analysis(), {"ok": False, "error_code": "ERR_DATA"})

    def test_cli_relative_path_and_groups(self):
        self.write((1, 1, 7, 1), (2, 0, -9, 1))
        spec = self.path.with_name("task.json")
        spec.write_text(json.dumps({"path": self.path.name, "times": [2, 1, 2], "tau": 2}))
        process = subprocess.run([sys.executable, "-B", "survstat.py", "audit", str(spec)],
                                 check=True, capture_output=True, text=True)
        result = json.loads(process.stdout)
        self.assertEqual(result["times"], [2, 1, 2])
        self.assertEqual([group["group"] for group in result["groups"]], [-9, 7])
        self.assertEqual(result["logrank"]["chi2"], 1)


if __name__ == "__main__":
    unittest.main()

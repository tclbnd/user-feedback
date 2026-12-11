import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "driftguard.py"


class TestBasic(unittest.TestCase):
    def test_small_clean_stream(self):
        lines = [json.dumps({"op": "config", "window_ms": 10000, "allowed_lateness_ms": 2000, "drift_alpha": 0.05})]
        for i, v in enumerate([10.0, 20.0, 30.0, 40.0, 50.0]):
            lines.append(json.dumps({"op": "obs", "stream": "current", "ts": 1000 + i * 100, "value": v}))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.jsonl"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            r = subprocess.run([sys.executable, "-B", str(BIN), "analyze", str(p)], cwd=str(ROOT), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            o = json.loads(r.stdout.strip())
            self.assertTrue(o["ok"])
            self.assertEqual(o["active_count"], 5)
            self.assertAlmostEqual(o["mean"], 30.0, places=5)
            self.assertLessEqual(o["min"], o["p50"])
            self.assertLessEqual(o["p50"], o["p95"])
            self.assertLessEqual(o["p95"], o["max"])


if __name__ == "__main__":
    unittest.main()

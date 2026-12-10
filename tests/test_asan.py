import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "mincostflow_asan"


class TestAsan(unittest.TestCase):
    def test_negative_edges_and_negative_cycle_asan(self):
        lines = [
            "GRAPH 4 4",
            "0 1 5 -10",
            "1 3 5 3",
            "0 2 5 2",
            "2 3 5 1",
            "SOLVE 0 3 -1",
            "GRAPH 3 3",
            "0 1 5 -2",
            "1 2 5 -2",
            "2 0 5 -2",
            "SOLVE 0 2 -1",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["ok"] and outs[0]["flow"] == 10 and outs[0]["cost"] == -20)
            self.assertFalse(outs[1]["ok"])
            self.assertEqual(outs[1]["error"], "NEGATIVE_CYCLE")

    def test_stress_negative_cycle_fast_reject(self):
        # A layered graph full of legitimate negative arcs that still contains
        # a closing negative cycle must abort at once, not spin.
        n = 300
        lines = [f"GRAPH {n} {n * 4}"]
        for v in range(n):
            lines.append(f"{v} {(v + 1) % n} 4 -3")
            lines.append(f"{v} {(v + 7) % n} 5 1")
            lines.append(f"{v} {(v + 11) % n} 5 -1")
            lines.append(f"{v} {v} 2 2")
        lines.append("SOLVE 0 299 -1")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cycle.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=5)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            out = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(out, {"op": "solve", "ok": False, "error": "NEGATIVE_CYCLE"})

    def test_bench_correctness_under_sanitizers(self):
        # Sanitizers add large overhead, so the wall-clock/memory gates are
        # enforced on the release binary; here we only require the benchmark
        # to solve correctly without any sanitizer report.
        r = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=120)
        self.assertNotIn("AddressSanitizer", r.stderr)
        self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
        self.assertNotIn("runtime error", r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(out["nodes"], 5000)
        self.assertGreaterEqual(out["edges"], 25000)
        self.assertTrue(out["conserved"] and out["optimal"])


if __name__ == "__main__":
    unittest.main()


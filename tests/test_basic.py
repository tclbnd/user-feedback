import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "robreg.py"


class RobregTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)

    def cli(self, *args, code=0):
        process = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, code, process.stderr + process.stdout)
        return json.loads(process.stdout)

    def audit(self, task, code=0):
        spec = self.path / "audit.json"
        spec.write_text(json.dumps(task), encoding="utf-8")
        return self.cli("audit", spec, code=code)

    def test_generated_header_and_repeatability(self):
        first, second = self.path / "a.bin", self.path / "b.bin"
        for path in (first, second):
            summary = self.cli("gen", path, "--rows", 30, "--cols", 3, "--seed", 37)
            self.assertEqual((summary["rows"], summary["cols"]), (30, 3))
        blob = first.read_bytes()
        self.assertEqual(blob, second.read_bytes())
        self.assertEqual(struct.unpack_from("<8sqq", blob), (b"RBMAT001", 30, 3))
        self.assertEqual(len(blob), 24 + 30 * 5 * 8)

    def test_exact_line_and_batch(self):
        path = self.path / "line.bin"
        path.write_bytes(struct.pack("<8sqq", b"RBMAT001", 9, 1) + b"".join(
            struct.pack("<3d", 2 + i % 3, 3 + 2 * i, i) for i in range(-4, 5)
        ))
        ols = {"op": "ols", "path": path.name}
        huber = {"op": "huber", "path": path.name, "delta": 0.25, "max_iter": 10}
        result = self.audit({"name": "line", "tasks": [ols, huber]})
        self.assertEqual(result["name"], "line")
        for fit in result["tasks"]:
            self.assertTrue(fit["ok"])
            self.assertEqual((fit["rows"], fit["cols"]), (9, 1))
            self.assertAlmostEqual(fit["coef"][0], 2, places=6)
            self.assertAlmostEqual(fit["intercept"], 3, places=6)
            self.assertAlmostEqual(fit["r2"], 1.0, places=8)
            self.assertLess(fit["rmse"], 1e-6)
        self.assertTrue(result["tasks"][1]["converged"])

    def test_invalid_matrix(self):
        path = self.path / "short.bin"
        path.write_bytes(struct.pack("<8sqq", b"RBMAT001", 4, 2))
        result = self.audit({"op": "ols", "path": path.name}, code=1)
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()

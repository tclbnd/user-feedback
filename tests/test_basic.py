import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", ROOT / "tsaudit.py", *args],
                              cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    def fixture(self, name, values):
        path = self.directory / name
        path.write_bytes(struct.pack("<8sqq", b"TSER0001", len(values), 2) +
                         b"".join(struct.pack("<dd", 1.0, value) for value in values))
        return {"path": name}

    def audit(self, spec, code=0):
        path = self.directory / "run.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return self.cli("audit", path, code=code)

    def test_generator_roundtrip(self):
        first, second = (self.directory / name for name in ("a.bin", "b.bin"))
        for path in (first, second):
            self.cli("gen", path, "--rows", "42", "--period", "6", "--seed", "9")
        actual = first.read_bytes()
        self.assertEqual(actual, second.read_bytes())
        self.assertEqual(len(actual), 24 + 42 * 16)
        self.assertEqual(struct.unpack_from("<8sqq", actual), (b"TSER0001", 42, 6))

    def test_alternating_short_lags(self):
        path = self.fixture("alternating.bin", [-1, 1] * 12)
        result = self.audit(dict(path, op="acf", max_lag=3))
        self.assertTrue(result["ok"])
        self.assertEqual((result["rows"], result["shards"]), (24, 1))
        self.assertEqual(result["acf"][0], 1)
        self.assertLess(result["acf"][1], -0.8)
        self.assertGreater(result["acf"][2], 0.8)

    def test_weighted_recent_reading(self):
        path = self.fixture("step.bin", [0, 0, 4])
        result = self.audit(dict(path, op="ewma", alpha=0.5))
        self.assertEqual((result["mean"], result["variance"], result["stddev"]), (2, 4, 2))

    def test_period_and_constant(self):
        path = self.fixture("repeat.bin", [0, 2] * 6)
        constant = self.fixture("constant.bin", [3] * 6)
        result = self.audit({"name": "period", "tasks": [
            dict(path, op="season", period=2),
            dict(path, op="season", period=1),
            dict(constant, op="season", period=2),
        ]})
        self.assertEqual(result["name"], "period")
        self.assertEqual([item["season_r2"] for item in result["tasks"]], [1, 0, 0])

    def test_task_errors_and_order(self):
        path = self.fixture("short.bin", [1, 2])
        result = self.audit({"tasks": [
            dict(path, op="acf", max_lag=-1),
            dict(path, op="season", period=2),
            dict(op="acf", path="absent.bin", max_lag=1),
        ]}, code=1)
        self.assertFalse(result["ok"])
        self.assertEqual([item.get("error_code") for item in result["tasks"]],
                         ["ERR_ARGUMENT", None, "ERR_IO"])


if __name__ == "__main__":
    unittest.main()

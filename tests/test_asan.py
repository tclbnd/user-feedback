import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SanitizerTest(unittest.TestCase):
    def test_overlapping_audits_and_lock_lifetimes(self):
        for name, ids in (("overlap", ["first", "second"]), ("locks", ["blocked", "released"])):
            with self.subTest(name=name):
                result = subprocess.run(
                    [ROOT / "chandysnap-asan", "run", ROOT / "examples" / f"{name}.txt"],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertEqual([item["id"] for item in json.loads(result.stdout)["snapshots"]], ids)

    def test_benchmark_lifetimes(self):
        result = subprocess.run(
            [ROOT / "chandysnap-asan", "bench"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertEqual((report["transfers"], report["snapshots"]), (120_000, 60))


if __name__ == "__main__":
    unittest.main()

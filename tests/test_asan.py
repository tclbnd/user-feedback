import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SanitizerTests(unittest.TestCase):
    def invoke(self, source):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.qp"
            path.write_text(source)
            proc = subprocess.run(
                [str(ROOT / "admmqp_asan"), "run", str(path)],
                capture_output=True, text=True, timeout=8,
            )
        self.assertNotRegex(proc.stderr, "Sanitizer|runtime error:")
        return proc

    def test_sequence(self):
        proc = self.invoke("1 1 1 1\n0 0 4\n0 0 -2\n-1\n-inf\n1\nupdates 1\n-8\n-1\n3\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        records = json.loads(proc.stdout)["solutions"]
        self.assertEqual([r["status"] for r in records], ["SOLVED", "SOLVED"])
        self.assertAlmostEqual(records[0]["x"][0], 0.25, places=6)
        self.assertAlmostEqual(records[1]["x"][0], 0.5, places=6)

    def test_malformed_input(self):
        for source in ("2 0 1 0\n1 0 1\n3 4\n", "1 0 0 0\nnan\n",
                       "1 1 0 0\n0\n3\n2\n", "1 0 0 0\n0\nupdates 1\n"):
            with self.subTest(source=source):
                proc = self.invoke(source)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()

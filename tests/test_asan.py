import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class InstrumentedCases(unittest.TestCase):
    def invoke(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "input"
            case.write_text(data, encoding="ascii")
            return subprocess.run([ROOT / "polyclip_asan", "run", case],
                                  capture_output=True, text=True, timeout=10)

    def test_empty_operand(self):
        result = self.invoke("UNION EVEN_ODD NON_ZERO\n0\n0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {"area": "0", "polygons": []})

    def test_closed_walk_with_repeated_vertex(self):
        result = self.invoke("DIFF NON_ZERO EVEN_ODD\n1\n6 0 0 4 0 4 0 4 4 0 4 0 0\n0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout)["area"], "16")

    def test_reject_zero_denominator(self):
        result = self.invoke("UNION NON_ZERO EVEN_ODD\n1\n3 0 0 1/0 0 0 2\n0\n")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "polyclip: zero denominator\n")


if __name__ == "__main__":
    unittest.main()

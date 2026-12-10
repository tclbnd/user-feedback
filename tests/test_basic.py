import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Cases(unittest.TestCase):
    def clip(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "input"
            case.write_text(body, encoding="ascii")
            result = subprocess.run([ROOT / "polyclip", "run", case], capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def test_separate_rectangles(self):
        result = self.clip("UNION NON_ZERO NON_ZERO\n1\n4 0 0 2 0 2 2 0 2\n"
                           "1\n4 4 0 6 0 6 2 4 2\n")
        self.assertEqual(result, {"area": "8", "polygons": [
            {"outer": [["0", "0"], ["2", "0"], ["2", "2"], ["0", "2"]], "holes": []},
            {"outer": [["4", "0"], ["6", "0"], ["6", "2"], ["4", "2"]], "holes": []},
        ]})

    def test_cross_intersection(self):
        result = self.clip("INTERSECT EVEN_ODD EVEN_ODD\n1\n4 -2 0 4 0 4 2 -2 2\n"
                           "1\n4 0 -2 2 -2 2 4 0 4\n")
        self.assertEqual(result, {"area": "4", "polygons": [
            {"outer": [["0", "0"], ["2", "0"], ["2", "2"], ["0", "2"]], "holes": []},
        ]})


if __name__ == "__main__":
    unittest.main()

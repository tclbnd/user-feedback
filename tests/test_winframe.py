import json
import unittest
from pathlib import Path

from winframe import WindowError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def values(rep):
    return {r["alias"]: r["values"] for r in rep["results"]}


class BasicWindowTest(unittest.TestCase):
    def test_row_number_and_lag(self):
        got = values(load("basic_winframe.json"))
        self.assertEqual(got["rn"], [1, 2, 1, 3, 2, 4])
        self.assertEqual(got["prev_amount"], [0, 120, 0, 80, 200, None])

    def test_rows_frame_and_counts(self):
        got = values(load("basic_winframe.json"))
        self.assertEqual(got["moving_sum"], [120, 200, 200, 80, 350, 60])
        self.assertEqual(got["region_rows"], [4, 4, 2, 4, 2, 4])
        self.assertEqual(got["region_amounts"], [3, 3, 2, 3, 2, 3])

    def test_unknown_function_rejected(self):
        with self.assertRaises(WindowError):
            evaluate_case({"name": "t", "rows": [{"x": 1}], "windows": [{"alias": "m", "func": "MEDIAN", "arg": "x"}]})


if __name__ == "__main__":
    unittest.main()

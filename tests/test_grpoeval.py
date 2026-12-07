import json
import unittest
from pathlib import Path

from grpoeval import evaluate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicAuditTest(unittest.TestCase):
    def test_first_step_loss_is_zero(self):
        rep = load("basic_grpoeval.json")
        self.assertEqual(rep["loss"], 0.0)
        self.assertEqual(rep["stats"]["tokens"], 37)
        self.assertEqual(rep["stats"]["clip_fraction"], 0.0)

    def test_binary_group_advantages(self):
        rep = load("basic_grpoeval.json")
        group = rep["groups"][0]
        self.assertEqual(group["mean"], 0.5)
        self.assertEqual([round(a, 4) for a in group["advantages"]], [0.866, -0.866, 0.866, -0.866])

    def test_diagnostics_empty(self):
        rep = load("basic_grpoeval.json")
        self.assertEqual(rep["diagnostics"], {"zero_variance": [], "skipped": [], "empty_mask": []})


if __name__ == "__main__":
    unittest.main()

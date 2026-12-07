import json
import subprocess
import sys
import unittest
from pathlib import Path

from ednparse import evaluate, read_all

ROOT = Path(__file__).resolve().parents[1]


class PrototypeTest(unittest.TestCase):
    def test_usage_error(self):
        out = subprocess.run([sys.executable, "-B", "ednparse_check.py"], cwd=ROOT, capture_output=True)
        self.assertEqual(out.returncode, 2)

    def test_basic_fixture_reads_every_document(self):
        out = evaluate(json.loads((ROOT / "fixtures" / "basic_ednparse.json").read_text(encoding="utf-8")))
        self.assertEqual((out["ok"], out["failed"]), (5, 0))

    def test_vector_of_scalars(self):
        node = read_all('[1 "a" :k nil]')[0]
        self.assertEqual([n["type"] for n in node["value"]], ["integer", "string", "keyword", "nil"])


if __name__ == "__main__":
    unittest.main()

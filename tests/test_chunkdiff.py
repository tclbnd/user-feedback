import hashlib
import json
import unittest
from pathlib import Path

from chunkdiff import evaluate_case, merkle_root

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicChunkDiffTest(unittest.TestCase):
    def test_basic_batches(self):
        rep = load("basic_chunkdiff.json")
        first = rep["batches"][0]["ops"][0]
        self.assertEqual([first["added"], first["changed"], first["removed"], first["unchanged"]],
                         [["s3"], ["s1a"], ["s2"], ["s1"]])
        self.assertEqual(rep["batches"][0]["reembed"], 2)
        self.assertEqual(rep["batches"][1]["ops"][0]["removed"], ["q1"])
        self.assertEqual(rep["final"]["version"], 3)
        self.assertEqual(rep["final"]["query_hits"], {"installer": ["guide#s1a"], "password": []})

    def test_two_leaf_root(self):
        a, b = b"alpha", b"beta"
        la = hashlib.sha256(b"\x00" + a).digest()
        lb = hashlib.sha256(b"\x00" + b).digest()
        self.assertEqual(merkle_root([a, b]), hashlib.sha256(b"\x01" + la + lb).digest())


if __name__ == "__main__":
    unittest.main()

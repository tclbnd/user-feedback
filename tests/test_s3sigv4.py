import json
import unittest
from pathlib import Path

from s3sigv4 import evaluate_case, uri_encode

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicSigV4Test(unittest.TestCase):
    def test_documented_signatures(self):
        rep = load("basic_s3sigv4.json")
        sigs = [r.get("signature") for r in rep["results"][:3]]
        self.assertEqual(sigs, [
            "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41",
            "5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7",
            "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404",
        ])
        self.assertEqual(rep["results"][3]["mode"], "query")

    def test_uri_encode_unreserved(self):
        self.assertEqual(uri_encode("a-b_c.d~e f/é"), "a-b_c.d~e%20f%2F%C3%A9")

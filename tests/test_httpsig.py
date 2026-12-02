"""Smoke tests for basic HTTP signature verification."""

import base64
import copy
import json
from pathlib import Path
import unittest

from httpsig import verify_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class TestHttpSigSmoke(unittest.TestCase):
    def test_valid_single_header_signature(self):
        case = json.loads((FIXTURES / "webhook_post.json").read_text(encoding="utf-8"))
        out = verify_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["results"][0]["label"], "sig1")
        self.assertTrue(out["results"][0]["valid"])

    def test_wrong_key_rejected(self):
        case = json.loads((FIXTURES / "webhook_post.json").read_text(encoding="utf-8"))
        tampered = copy.deepcopy(case)
        tampered["keys"]["webhook-k1"]["secret_b64"] = base64.b64encode(b"wrong-secret").decode("ascii")
        out = verify_case(tampered)
        self.assertFalse(out["valid"])
        self.assertFalse(out["results"][0]["valid"])


if __name__ == "__main__":
    unittest.main()

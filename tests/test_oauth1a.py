import json
import unittest
from pathlib import Path

from oauth1a import evaluate_case, percent_encode

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicOAuthTest(unittest.TestCase):
    def test_rfc5849_photos_example(self):
        res = load("basic_oauth1a.json")["results"]
        self.assertEqual(res[1]["signature"], "MdpQcU8iPSUjWoN/UDMsK2sui9I=")
        self.assertEqual(res[0]["base_uri"], "http://photos.example.net/photos")
        self.assertTrue(res[2]["ok"])
        self.assertEqual(res[3]["error_code"], "NONCE_REUSED")

    def test_percent_encode_unreserved(self):
        self.assertEqual(percent_encode("Ab-._~ !*"), "Ab-._~%20%21%2A")
        self.assertEqual(percent_encode("é"), "%C3%A9")

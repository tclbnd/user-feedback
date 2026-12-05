import json
import unittest
from pathlib import Path

from coapwire import decode, encode, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCoapTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_coapwire.json")
        res = rep["results"]
        self.assertTrue(all(r["ok"] for r in res))
        self.assertEqual(res[0]["message"]["options"], [{"number": 11, "value": "74656d7065726174757265"}])
        self.assertEqual(res[1]["message"]["code"], "2.05")
        self.assertEqual(res[2]["hex"], "4102123471b36c6f671132ff6869")
        self.assertEqual(res[3]["size"], 20)

    def test_encode_decode_round_trip(self):
        msg = {"type": "NON", "code": "0.03", "mid": 513, "token": "0a0b",
               "options": [{"number": 15, "value": "613d31"}, {"number": 11, "value": "78"}], "payload": "00"}
        back = decode(bytes.fromhex(encode(msg)))
        self.assertEqual([o["number"] for o in back["options"]], [11, 15])
        self.assertEqual(back["token"], "0a0b")

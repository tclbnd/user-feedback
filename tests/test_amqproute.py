import json
import unittest
from pathlib import Path

from amqproute import RouteError, evaluate_case, topic_matches

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicReplayTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_amqproute.json")
        self.assertEqual([r["code"] for r in rep["results"]], ["OK"] * 8 + ["NO_ROUTE"])
        self.assertEqual([(d["tag"], d["message"], d["redelivered"]) for r in rep["results"] for d in r["deliveries"]],
                         [(1, "m2", False), (2, "m3", False), (3, "m3", True)])
        self.assertEqual(rep["results"][7]["dead"][0]["to"], ["parking"])
        self.assertEqual([q["ready"] for q in rep["queues"]], [[], [], ["m1"], ["m3"]])

    def test_topic_single_word(self):
        self.assertTrue(topic_matches("order.*", "order.paid"))
        self.assertFalse(topic_matches("order.*", "order.paid.late"))

    def test_unknown_op(self):
        with self.assertRaises(RouteError):
            evaluate_case({"name": "t", "exchanges": [{"name": "e", "type": "direct"}], "queues": [{"name": "q"}],
                           "events": [{"op": "purge", "at": 0}]})


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from pathlib import Path

from replaywf import args_hash, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicReplayTest(unittest.TestCase):
    def test_basic_fixture(self):
        res = load("basic_replaywf.json")["results"]
        self.assertEqual((res[0]["status"], res[0]["matched"]), ("completed", 3))
        self.assertEqual(res[1]["detail"], {"kind": "ARGS", "event_id": 3, "step": "0"})
        self.assertEqual([c["cmd"] for c in res[2]["new_commands"]], ["StartTimer", "CompleteWorkflow"])

    def test_hash_is_stable(self):
        self.assertEqual(args_hash({"a": 1}), args_hash({"a": 1}))
        self.assertEqual(len(args_hash(None)), 16)

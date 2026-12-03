"""Basic unit tests for wsframe."""
import json
import unittest
from pathlib import Path

from wsframe import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicWsframeTest(unittest.TestCase):
    def test_basic_masked_text_and_close(self):
        case = json.loads((ROOT / "fixtures/basic_frames.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["events"][0]["text"], "Hello")
        self.assertEqual(r0["events"][1]["type"], "close")
        self.assertEqual(r0["events"][1]["code"], 1000)

    def test_basic_binary_chunked(self):
        case = json.loads((ROOT / "fixtures/basic_frames.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["events"][0]["opcode"], 2)
        self.assertEqual(r1["events"][0]["payload_hex"], "deadbeef")


if __name__ == "__main__":
    unittest.main()

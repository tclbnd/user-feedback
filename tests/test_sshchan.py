import json
import unittest
from pathlib import Path

from sshchan import ChannelError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load_session():
    doc = json.loads((FIXTURES / "basic_sshchan.json").read_text(encoding="utf-8"))
    doc["events"] = doc["events"][:6] + doc["events"][7:11]
    return evaluate_case(doc)


class BasicChannelTest(unittest.TestCase):
    def test_basic_session_lifecycle(self):
        rep = load_session()
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["OK"] * 10)
        self.assertEqual(rep["totals"], {"bytes_sent": 1500, "bytes_received": 1000})

    def test_windows_after_data_and_adjust(self):
        rep = load_session()
        self.assertEqual([(r["send_window"], r["recv_window"]) for r in rep["results"][2:6]],
                         [(6692, 4096), (6692, 3096), (8192, 3096), (8192, 4096)])
        self.assertEqual(rep["channels"], [])

    def test_schema_rejects_unknown_op(self):
        with self.assertRaises(ChannelError):
            evaluate_case({"name": "t", "events": [{"op": "reset", "channel": 0}]})


if __name__ == "__main__":
    unittest.main()

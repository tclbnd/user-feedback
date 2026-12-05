import json
import unittest
from pathlib import Path

from h2stream import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def frame(direction, ftype, stream, **extra):
    item = {"dir": direction, "type": ftype, "stream": stream}
    item.update(extra)
    return item


def replay(frames, role="client", settings=None):
    case = {"name": "t", "role": role, "frames": frames}
    if settings is not None:
        case["settings"] = settings
    return evaluate_case(case)


def statuses(report):
    return [(r["status"], r["error_code"]) for r in report["results"]]


class BasicLifecycleTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_h2stream.json")
        self.assertTrue(all(r["status"] == "accepted" for r in rep["results"]))
        self.assertEqual(rep["connection"], {"send_window": 64535, "recv_window": 65525, "error_code": None})
        self.assertEqual([s["state"] for s in rep["streams"]], ["closed", "closed"])

    def test_end_stream_closes_sender_side(self):
        rep = replay([frame("recv", "HEADERS", 1, end_stream=True), frame("send", "DATA", 1, length=5),
                      frame("recv", "DATA", 1, length=1)], role="server")
        self.assertEqual([r["stream_state"] for r in rep["results"]], ["half_closed_remote", "half_closed_remote", "closed"])
        self.assertEqual(rep["results"][2]["error_code"], "STREAM_CLOSED")

    def test_data_on_idle_stream_is_connection_error(self):
        rep = replay([frame("recv", "DATA", 3, length=1), frame("send", "HEADERS", 5)])
        self.assertEqual(statuses(rep), [("connection_error", "PROTOCOL_ERROR"), ("ignored", None)])


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from pathlib import Path

from h2stream import MAX_WINDOW, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
DEFAULT_WINDOW = 65535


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


def stream_map(report):
    return {s["id"]: s for s in report["streams"]}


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


class PaddingFlowControlTest(unittest.TestCase):
    def test_padding_counts_pad_length_byte_and_padding(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "DATA", 1, length=10, padding=5)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None)])
        self.assertEqual(rep["connection"]["send_window"], 65535 - (10 + 5 + 1))
        self.assertEqual(stream_map(rep)[1]["send_window"], 65535 - (10 + 5 + 1))

    def test_zero_padding_still_costs_one_octet(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "DATA", 1, length=10, padding=0)])
        self.assertEqual(rep["connection"]["send_window"], 65535 - 11)
        self.assertEqual(stream_map(rep)[1]["send_window"], 65535 - 11)

    def test_absent_padded_flag_costs_only_payload(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "DATA", 1, length=10)])
        self.assertEqual(rep["connection"]["send_window"], 65535 - 10)
        self.assertEqual(stream_map(rep)[1]["send_window"], 65535 - 10)

    def test_receive_padding_counts_for_recv_window(self):
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "DATA", 1, length=20, padding=7)])
        self.assertEqual(rep["connection"]["recv_window"], 65535 - (20 + 7 + 1))
        self.assertEqual(stream_map(rep)[1]["recv_window"], 65535 - (20 + 7 + 1))

    def test_connection_window_checked_before_stream_state(self):
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "RST_STREAM", 1),
                      frame("recv", "DATA", 1, length=70000)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None),
                                         ("connection_error", "FLOW_CONTROL_ERROR")])


class WindowUpdateTest(unittest.TestCase):
    def test_zero_increment_on_stream_is_stream_error(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "WINDOW_UPDATE", 1, increment=0)])
        self.assertEqual(statuses(rep), [("accepted", None), ("stream_error", "PROTOCOL_ERROR")])
        self.assertEqual(stream_map(rep)[1]["state"], "closed")
        self.assertEqual(rep["connection"], {"send_window": 65535, "recv_window": 65535, "error_code": None})

    def test_zero_increment_on_stream_zero_is_connection_error(self):
        rep = replay([frame("send", "WINDOW_UPDATE", 0, increment=0)])
        self.assertEqual(statuses(rep), [("connection_error", "PROTOCOL_ERROR")])
        self.assertEqual(rep["connection"]["error_code"], "PROTOCOL_ERROR")

    def test_window_reaching_max_value_is_allowed(self):
        inc = MAX_WINDOW - DEFAULT_WINDOW
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "WINDOW_UPDATE", 1, increment=inc)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None)])
        self.assertEqual(stream_map(rep)[1]["send_window"], MAX_WINDOW)

    def test_stream_window_overflow_is_stream_error(self):
        inc = MAX_WINDOW - DEFAULT_WINDOW
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "WINDOW_UPDATE", 1, increment=inc),
                      frame("recv", "WINDOW_UPDATE", 1, increment=1)])
        self.assertEqual(statuses(rep)[-1], ("stream_error", "FLOW_CONTROL_ERROR"))
        self.assertEqual(stream_map(rep)[1]["state"], "closed")
        self.assertIsNone(rep["connection"]["error_code"])

    def test_connection_window_overflow_is_connection_error(self):
        inc = MAX_WINDOW - DEFAULT_WINDOW
        rep = replay([frame("recv", "WINDOW_UPDATE", 0, increment=inc),
                      frame("recv", "WINDOW_UPDATE", 0, increment=1)])
        self.assertEqual(statuses(rep), [("accepted", None), ("connection_error", "FLOW_CONTROL_ERROR")])
        self.assertEqual(rep["connection"]["send_window"], MAX_WINDOW)
        self.assertEqual(rep["connection"]["error_code"], "FLOW_CONTROL_ERROR")


class SettingsFlowControlTest(unittest.TestCase):
    def test_peer_initial_window_does_not_shrink_connection_window(self):
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "SETTINGS", 0, initial_window_size=16384)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None)])
        self.assertEqual(rep["connection"]["send_window"], DEFAULT_WINDOW)
        self.assertEqual(stream_map(rep)[1]["send_window"], 16384)
        self.assertEqual(stream_map(rep)[1]["recv_window"], DEFAULT_WINDOW)

    def test_initial_window_shrink_allows_negative_stream_window(self):
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "SETTINGS", 0, initial_window_size=100),
                      frame("send", "DATA", 1, length=50), frame("recv", "SETTINGS", 0, initial_window_size=0)],
                     settings={"peer": {"initial_window_size": 100}})
        self.assertEqual([r["status"] for r in rep["results"]], ["accepted"] * 4)
        self.assertEqual(stream_map(rep)[1]["send_window"], -50)
        self.assertEqual(rep["connection"]["send_window"], DEFAULT_WINDOW - 50)

    def test_local_settings_adjusts_receive_windows_only(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "SETTINGS", 0, initial_window_size=1000)])
        self.assertEqual(stream_map(rep)[1]["recv_window"], 1000)
        self.assertEqual(stream_map(rep)[1]["send_window"], DEFAULT_WINDOW)
        self.assertEqual(rep["connection"]["recv_window"], DEFAULT_WINDOW)

    def test_settings_adjustment_over_max_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "WINDOW_UPDATE", 1, increment=MAX_WINDOW),
                      frame("recv", "SETTINGS", 0, initial_window_size=MAX_WINDOW)],
                     settings={"peer": {"initial_window_size": 0}})
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None),
                                         ("connection_error", "FLOW_CONTROL_ERROR")])


class StreamIdentifierTest(unittest.TestCase):
    def test_data_on_implicitly_closed_stream_is_stream_error(self):
        rep = replay([frame("send", "HEADERS", 5), frame("recv", "DATA", 3, length=10)])
        self.assertEqual(statuses(rep), [("accepted", None), ("stream_error", "STREAM_CLOSED")])
        self.assertEqual(rep["connection"]["error_code"], None)
        self.assertEqual(rep["connection"]["recv_window"], DEFAULT_WINDOW - 10)
        self.assertEqual(sorted(stream_map(rep)), [5])

    def test_headers_on_implicitly_closed_stream_is_connection_error(self):
        # RFC 9113 5.1.1 / README: reusing a consumed lower identifier to
        # establish a new stream (ID not increasing) is PROTOCOL_ERROR.
        rep = replay([frame("recv", "HEADERS", 5), frame("recv", "HEADERS", 3)], role="server")
        self.assertEqual(statuses(rep), [("accepted", None), ("connection_error", "PROTOCOL_ERROR")])

    def test_local_reuse_of_lower_identifier_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 5), frame("send", "HEADERS", 3)])
        self.assertEqual(statuses(rep), [("accepted", None), ("connection_error", "PROTOCOL_ERROR")])

    def test_even_stream_from_client_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 2)])
        self.assertEqual(statuses(rep), [("connection_error", "PROTOCOL_ERROR")])

    def test_stream_zero_headers_is_connection_error(self):
        rep = replay([frame("recv", "HEADERS", 0)])
        self.assertEqual(statuses(rep), [("connection_error", "PROTOCOL_ERROR")])

    def test_window_update_on_implicitly_closed_stream_is_accepted(self):
        rep = replay([frame("send", "HEADERS", 5), frame("recv", "WINDOW_UPDATE", 3, increment=100)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None)])
        self.assertEqual(rep["connection"], {"send_window": DEFAULT_WINDOW, "recv_window": DEFAULT_WINDOW,
                                             "error_code": None})

    def test_rst_stream_on_implicitly_closed_stream_is_accepted(self):
        rep = replay([frame("send", "HEADERS", 5), frame("recv", "RST_STREAM", 3)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None)])


class ConcurrencyTest(unittest.TestCase):
    def test_half_closed_streams_count_toward_limit(self):
        rep = replay([frame("send", "HEADERS", 1, end_stream=True), frame("send", "HEADERS", 3)],
                     settings={"peer": {"max_concurrent_streams": 1}})
        self.assertEqual(statuses(rep), [("accepted", None), ("stream_error", "REFUSED_STREAM")])
        self.assertEqual(stream_map(rep)[1]["state"], "half_closed_local")
        self.assertEqual(stream_map(rep)[3]["state"], "closed")

    def test_refused_stream_identifier_still_consumed(self):
        rep = replay([frame("send", "HEADERS", 1, end_stream=True),
                      frame("send", "HEADERS", 3),
                      frame("send", "HEADERS", 3)],
                     settings={"peer": {"max_concurrent_streams": 1}})
        self.assertEqual(statuses(rep)[:2], [("accepted", None), ("stream_error", "REFUSED_STREAM")])
        self.assertEqual(statuses(rep)[2], ("stream_error", "STREAM_CLOSED"))
        self.assertEqual(sorted(stream_map(rep)), [1, 3])

    def test_reserved_stream_opening_counts_toward_limit(self):
        replay_frames = [
            frame("recv", "HEADERS", 1),
            frame("send", "PUSH_PROMISE", 1, promised_stream=2),
            frame("send", "HEADERS", 2),
            frame("send", "PUSH_PROMISE", 1, promised_stream=4),
            frame("send", "HEADERS", 4),
        ]
        rep = replay(replay_frames, role="server", settings={"peer": {"max_concurrent_streams": 1}})
        self.assertEqual([r["status"] for r in rep["results"]],
                         ["accepted", "accepted", "accepted", "accepted", "stream_error"])
        self.assertEqual(rep["results"][-1]["error_code"], "REFUSED_STREAM")
        self.assertEqual(stream_map(rep)[2]["state"], "half_closed_remote")
        self.assertEqual(stream_map(rep)[4]["state"], "closed")


class ReservedTransitionTest(unittest.TestCase):
    def test_received_reserved_stream_opens_into_half_closed_local(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("recv", "HEADERS", 2, end_stream=True)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None), ("accepted", None)])
        self.assertEqual(stream_map(rep)[2]["state"], "closed")
        self.assertEqual(rep["results"][1]["stream_state"], "reserved_remote")

    def test_sent_reserved_stream_opens_into_half_closed_remote(self):
        rep = replay([frame("recv", "HEADERS", 1),
                      frame("send", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("send", "HEADERS", 2)], role="server")
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None), ("accepted", None)])
        self.assertEqual(rep["results"][1]["stream_state"], "reserved_local")
        self.assertEqual(stream_map(rep)[2]["state"], "half_closed_remote")

    def test_wrong_direction_headers_on_reserved_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("send", "HEADERS", 2)])
        self.assertEqual(statuses(rep)[-1], ("connection_error", "PROTOCOL_ERROR"))

    def test_data_on_reserved_stream_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("recv", "DATA", 2, length=1)])
        self.assertEqual(statuses(rep)[-1], ("connection_error", "PROTOCOL_ERROR"))

    def test_push_promise_requires_increasing_promised_identifier(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2)])
        self.assertEqual(statuses(rep)[-1], ("connection_error", "PROTOCOL_ERROR"))

    def test_push_promise_on_server_initiated_stream_is_connection_error(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("recv", "PUSH_PROMISE", 2, promised_stream=4)])
        self.assertEqual(statuses(rep)[-1], ("connection_error", "PROTOCOL_ERROR"))

    def test_push_promise_emit_promised_stream_state(self):
        rep = replay([frame("recv", "HEADERS", 1),
                      frame("send", "PUSH_PROMISE", 1, promised_stream=2)], role="server")
        self.assertEqual(rep["results"][1]["stream_state"], "reserved_local")


class GoawayTest(unittest.TestCase):
    def test_received_goaway_closes_larger_local_streams(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "HEADERS", 3),
                      frame("recv", "GOAWAY", 0, last_stream_id=1)])
        self.assertEqual(statuses(rep), [("accepted", None), ("accepted", None), ("accepted", None)])
        self.assertEqual(stream_map(rep)[1]["state"], "open")
        self.assertEqual(stream_map(rep)[3]["state"], "closed")

    def test_new_stream_above_goaway_last_is_refused(self):
        rep = replay([frame("send", "HEADERS", 1), frame("recv", "GOAWAY", 0, last_stream_id=1),
                      frame("send", "HEADERS", 3)])
        self.assertEqual(statuses(rep)[-1], ("stream_error", "REFUSED_STREAM"))
        self.assertEqual(stream_map(rep)[3]["state"], "closed")

    def test_multiple_goaway_uses_minimum_last_stream(self):
        rep = replay([frame("send", "HEADERS", 1), frame("send", "HEADERS", 3),
                      frame("recv", "GOAWAY", 0, last_stream_id=3),
                      frame("recv", "GOAWAY", 0, last_stream_id=1)])
        self.assertEqual(stream_map(rep)[3]["state"], "closed")
        self.assertEqual(stream_map(rep)[1]["state"], "open")

    def test_sent_goaway_closes_larger_peer_streams_and_refuses_promises(self):
        rep = replay([frame("send", "HEADERS", 1),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=2),
                      frame("send", "GOAWAY", 0, last_stream_id=0),
                      frame("recv", "PUSH_PROMISE", 1, promised_stream=4)])
        self.assertEqual(stream_map(rep)[2]["state"], "closed")
        self.assertEqual(statuses(rep)[-1], ("stream_error", "REFUSED_STREAM"))
        self.assertEqual(stream_map(rep)[4]["state"], "closed")

    def test_frames_after_connection_error_are_ignored(self):
        rep = replay([frame("recv", "DATA", 1, length=1), frame("send", "HEADERS", 1)])
        self.assertEqual(statuses(rep), [("connection_error", "PROTOCOL_ERROR"), ("ignored", None)])
        self.assertIsNone(rep["results"][1]["stream_state"])


class StrictFixtureTest(unittest.TestCase):
    def test_strict_fixture(self):
        rep = load("strict_h2stream.json")
        self.assertEqual(rep["results"][3]["status"], "accepted")  # padded DATA accepted
        self.assertEqual(rep["results"][7]["error_code"], "PROTOCOL_ERROR")  # zero increment
        self.assertEqual(rep["results"][7]["status"], "stream_error")
        self.assertEqual(rep["results"][9]["status"], "accepted")  # exactly 2^31-1
        self.assertEqual(rep["results"][12]["status"], "stream_error")
        self.assertEqual(rep["results"][12]["error_code"], "STREAM_CLOSED")
        self.assertEqual(rep["connection"]["send_window"], 55535)  # SETTINGS did not shrink it
        self.assertIsNone(rep["connection"]["error_code"])
        self.assertEqual(stream_map(rep)[7]["send_window"], MAX_WINDOW)

    def test_strict_fixture_concurrency_refusal(self):
        rep = load("strict_h2stream.json")
        self.assertEqual(statuses(rep)[2], ("stream_error", "REFUSED_STREAM"))


if __name__ == "__main__":
    unittest.main()


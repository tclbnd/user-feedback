"""Unit tests for the RFC 4254 section 5 replay rules.

Each test exercises one disputed rule: channel open and confirmation, data
transfer bounded by packet size and window, window adjustment accounting,
EOF, and the two-sided close handshake.
"""

import unittest

from sshchan import ChannelError, evaluate_case


def replay(events, **kwargs):
    doc = {"name": "case", "events": events}
    doc.update(kwargs)
    return evaluate_case(doc)


def opened(window=10, max_packet=10, peer_window=10, peer_max_packet=10):
    return [
        {"op": "open", "window": window, "max_packet": max_packet},
        {"op": "confirm", "channel": 0, "sender": 7,
         "window": peer_window, "max_packet": peer_max_packet},
    ]


def codes(report):
    return [row["code"] for row in report["results"]]


class OpenLifecycleTest(unittest.TestCase):
    def test_channel_allocated_opening_then_open(self):
        report = replay([
            {"op": "open", "window": 4096, "max_packet": 1024},
            {"op": "confirm", "channel": 0, "sender": 7,
             "window": 8192, "max_packet": 2048},
        ])
        self.assertEqual(codes(report), ["OK", "OK"])
        self.assertEqual(report["results"][0]["send_window"], None)
        self.assertEqual(report["results"][1]["send_window"], 8192)
        self.assertEqual(report["channels"][0]["state"], "open")
        self.assertEqual(report["channels"][0]["peer_id"], 7)

    def test_data_before_confirm_is_not_open(self):
        report = replay([
            {"op": "open", "window": 4096, "max_packet": 1024},
            {"op": "send_data", "channel": 0, "length": 10},
            {"op": "recv_data", "channel": 0, "length": 10},
            {"op": "send_adjust", "channel": 0, "bytes": 10},
            {"op": "send_eof", "channel": 0},
            {"op": "send_close", "channel": 0},
        ])
        self.assertEqual(codes(report), ["OK"] + ["NOT_OPEN"] * 5)
        self.assertEqual(report["totals"], {"bytes_sent": 0, "bytes_received": 0})

    def test_failed_open_frees_the_id_for_reuse(self):
        report = replay([
            {"op": "open", "window": 10, "max_packet": 10},
            {"op": "open", "window": 10, "max_packet": 10},
            {"op": "failure", "channel": 0, "reason": 2},
            {"op": "open", "window": 10, "max_packet": 10},
        ])
        self.assertEqual(codes(report), ["OK", "OK", "OK", "OK"])
        self.assertEqual(report["results"][-1]["channel"], 0)
        self.assertEqual([c["id"] for c in report["channels"]], [0, 1])

    def test_resource_shortage_only_when_all_ids_are_live(self):
        report = replay([{"op": "open", "window": 10, "max_packet": 10}] * 4
                        + [{"op": "open", "window": 10, "max_packet": 10}])
        self.assertEqual(codes(report), ["OK"] * 4 + ["RESOURCE_SHORTAGE"])
        self.assertIsNone(report["results"][-1]["channel"])

    def test_confirm_and_failure_after_open_are_protocol_errors(self):
        report = replay(opened() + [
            {"op": "confirm", "channel": 0, "sender": 8,
             "window": 10, "max_packet": 10},
            {"op": "failure", "channel": 0, "reason": 3},
        ])
        self.assertEqual(codes(report),
                         ["OK", "OK", "PROTOCOL_ERROR", "PROTOCOL_ERROR"])
        self.assertEqual(report["channels"][0]["peer_id"], 7)


class DataTransferTest(unittest.TestCase):
    def test_send_data_beyond_peer_packet_is_rejected(self):
        report = replay(opened(peer_window=100, peer_max_packet=10)
                        + [{"op": "send_data", "channel": 0, "length": 11}])
        self.assertEqual(report["results"][-1]["code"], "PACKET_TOO_LARGE")
        self.assertEqual(report["totals"]["bytes_sent"], 0)
        self.assertEqual(report["results"][-1]["send_window"], 100)

    def test_send_data_beyond_peer_window_is_rejected(self):
        report = replay(opened(peer_window=5, peer_max_packet=10)
                        + [{"op": "send_data", "channel": 0, "length": 6}])
        self.assertEqual(report["results"][-1]["code"], "WINDOW_EXCEEDED")
        self.assertEqual(report["totals"]["bytes_sent"], 0)
        self.assertEqual(report["results"][-1]["send_window"], 5)

    def test_send_data_exactly_at_window_is_accepted(self):
        report = replay(opened(peer_window=5, peer_max_packet=10)
                        + [{"op": "send_data", "channel": 0, "length": 5}])
        self.assertEqual(report["results"][-1]["code"], "OK")
        self.assertEqual(report["results"][-1]["send_window"], 0)
        self.assertEqual(report["totals"]["bytes_sent"], 5)

    def test_recv_data_beyond_local_window_or_packet_is_rejected(self):
        report = replay(opened(window=5, max_packet=10) + [
            {"op": "recv_data", "channel": 0, "length": 11},
            {"op": "recv_data", "channel": 0, "length": 6},
        ])
        self.assertEqual(codes(report)[-2:], ["PACKET_TOO_LARGE", "WINDOW_EXCEEDED"])
        self.assertEqual(report["totals"]["bytes_received"], 0)
        self.assertEqual(report["channels"][0]["recv_window"], 5)

    def test_extended_data_counts_like_normal_data(self):
        report = replay(opened(peer_window=10, peer_max_packet=10) + [
            {"op": "send_data", "channel": 0, "length": 4, "ext": 1},
            {"op": "recv_data", "channel": 0, "length": 3, "ext": 1},
        ])
        self.assertEqual(codes(report), ["OK"] * 4)
        self.assertEqual(report["totals"], {"bytes_sent": 4, "bytes_received": 3})
        self.assertEqual(report["results"][-1]["send_window"], 6)
        self.assertEqual(report["results"][-1]["recv_window"], 7)


class WindowAdjustTest(unittest.TestCase):
    def test_zero_adjustment_is_invalid_and_does_not_change_window(self):
        report = replay(opened(peer_window=5, peer_max_packet=10) + [
            {"op": "recv_adjust", "channel": 0, "bytes": 0},
            {"op": "send_adjust", "channel": 0, "bytes": 0},
        ])
        self.assertEqual(codes(report)[-2:], ["INVALID_ADJUST", "INVALID_ADJUST"])
        self.assertEqual(report["results"][-1]["send_window"], 5)
        self.assertEqual(report["results"][-1]["recv_window"], 10)

    def test_adjustment_larger_than_uint32_is_window_overflow(self):
        report = replay(opened(peer_window=2 ** 32 - 2, peer_max_packet=8) + [
            {"op": "recv_adjust", "channel": 0, "bytes": 2},
            {"op": "recv_adjust", "channel": 0, "bytes": 1},
        ])
        self.assertEqual(codes(report)[-2:], ["WINDOW_OVERFLOW", "OK"])
        self.assertEqual(report["results"][-1]["send_window"], 2 ** 32 - 1)

    def test_local_window_overflow_is_rejected(self):
        report = replay(opened(window=2 ** 32 - 6, max_packet=8) + [
            {"op": "send_adjust", "channel": 0, "bytes": 5},
            {"op": "send_adjust", "channel": 0, "bytes": 2},
        ])
        self.assertEqual(codes(report)[-2:], ["OK", "WINDOW_OVERFLOW"])
        self.assertEqual(report["channels"][0]["recv_window"], 2 ** 32 - 1)

    def test_adjustment_does_not_bypass_packet_limit(self):
        report = replay(opened(peer_window=0, peer_max_packet=4) + [
            {"op": "recv_adjust", "channel": 0, "bytes": 100},
            {"op": "send_data", "channel": 0, "length": 5},
            {"op": "send_data", "channel": 0, "length": 4},
        ])
        self.assertEqual(codes(report)[-2:], ["PACKET_TOO_LARGE", "OK"])
        self.assertEqual(report["results"][-1]["send_window"], 96)


class EofAndCloseTest(unittest.TestCase):
    def test_send_after_send_eof_is_eof_sent(self):
        report = replay(opened() + [
            {"op": "send_eof", "channel": 0},
            {"op": "send_data", "channel": 0, "length": 1},
            {"op": "send_eof", "channel": 0},
        ])
        self.assertEqual(codes(report)[-2:], ["EOF_SENT", "EOF_SENT"])
        self.assertTrue(report["channels"][0]["local_eof"])
        self.assertFalse(report["channels"][0]["remote_eof"])
        self.assertEqual(report["totals"]["bytes_sent"], 0)

    def test_receive_after_receive_eof_is_protocol_error(self):
        report = replay(opened() + [
            {"op": "recv_eof", "channel": 0},
            {"op": "recv_data", "channel": 0, "length": 1},
            {"op": "recv_eof", "channel": 0},
        ])
        self.assertEqual(codes(report)[-2:], ["PROTOCOL_ERROR", "PROTOCOL_ERROR"])
        self.assertTrue(report["channels"][0]["remote_eof"])

    def test_failure_only_applies_before_open(self):
        report = replay(opened() + [
            {"op": "failure", "channel": 0, "reason": 2},
            {"op": "send_data", "channel": 0, "length": 1},
        ])
        self.assertEqual(codes(report)[-2:], ["PROTOCOL_ERROR", "OK"])
        self.assertEqual(report["channels"][0]["state"], "open")

    def test_eof_does_not_free_the_id(self):
        report = replay(opened() + [{"op": "send_eof", "channel": 0}]
                        + [{"op": "open", "window": 10, "max_packet": 10}])
        self.assertEqual(report["results"][-1]["channel"], 1)

    def test_half_close_is_tracked_and_released_only_after_both_sides(self):
        report = replay(opened() + [{"op": "send_close", "channel": 0}])
        self.assertEqual(report["channels"][0]["state"], "close_sent")
        report = replay(opened() + [{"op": "recv_close", "channel": 0}])
        self.assertEqual(report["channels"][0]["state"], "close_received")
        report = replay(opened() + [
            {"op": "send_close", "channel": 0},
            {"op": "recv_close", "channel": 0},
        ])
        self.assertEqual(report["channels"], [])
        self.assertTrue(report["results"][-1]["ok"])

    def test_no_events_after_close_except_complementary_close(self):
        report = replay(opened() + [
            {"op": "send_close", "channel": 0},
            {"op": "send_data", "channel": 0, "length": 1},
            {"op": "recv_data", "channel": 0, "length": 1},
            {"op": "recv_adjust", "channel": 0, "bytes": 10},
            {"op": "send_eof", "channel": 0},
            {"op": "send_close", "channel": 0},
            {"op": "recv_close", "channel": 0},
        ])
        self.assertEqual(codes(report)[-6:], ["CLOSED"] * 5 + ["OK"])
        self.assertEqual(report["channels"], [])

    def test_remote_close_first_then_local_close(self):
        report = replay(opened() + [
            {"op": "recv_close", "channel": 0},
            {"op": "send_close", "channel": 0},
            {"op": "open", "window": 10, "max_packet": 10},
        ])
        self.assertEqual(codes(report), ["OK"] * 5)
        self.assertEqual(report["results"][-1]["channel"], 0)
        self.assertEqual([c["id"] for c in report["channels"]], [0])


class FlowControlTest(unittest.TestCase):
    def test_window_adjustment_resumes_a_stalled_transfer(self):
        report = replay(opened(peer_window=5, peer_max_packet=5) + [
            {"op": "send_data", "channel": 0, "length": 5},
            {"op": "send_data", "channel": 0, "length": 5},
            {"op": "recv_adjust", "channel": 0, "bytes": 10},
            {"op": "send_data", "channel": 0, "length": 5},
            {"op": "send_data", "channel": 0, "length": 5},
        ])
        self.assertEqual(codes(report)[2:],
                         ["OK", "WINDOW_EXCEEDED", "OK", "OK", "OK"])
        self.assertEqual(report["totals"]["bytes_sent"], 15)
        self.assertEqual(report["channels"][0]["send_window"], 0)

    def test_repeated_open_close_cycles_do_not_exhaust_ids(self):
        events = []
        for _ in range(6):
            events.extend([
                {"op": "open", "window": 10, "max_packet": 10},
                {"op": "confirm", "channel": 0, "sender": 7,
                 "window": 10, "max_packet": 10},
                {"op": "send_close", "channel": 0},
                {"op": "recv_close", "channel": 0},
            ])
        report = replay(events, max_channels=1)
        self.assertEqual(codes(report), ["OK"] * len(events))
        self.assertEqual(report["channels"], [])

    def test_failed_opens_do_not_leak_ids(self):
        events = []
        for _ in range(6):
            events.extend([
                {"op": "open", "window": 10, "max_packet": 10},
                {"op": "failure", "channel": 0, "reason": 2},
            ])
        report = replay(events, max_channels=1)
        self.assertEqual(codes(report), ["OK"] * len(events))
        self.assertEqual(report["channels"], [])

    def test_channels_are_reported_in_id_order(self):
        report = replay([
            {"op": "open", "window": 10, "max_packet": 10},
            {"op": "open", "window": 10, "max_packet": 10},
            {"op": "confirm", "channel": 0, "sender": 7,
             "window": 10, "max_packet": 10},
            {"op": "send_close", "channel": 0},
            {"op": "recv_close", "channel": 0},
            {"op": "open", "window": 10, "max_packet": 10},
            {"op": "confirm", "channel": 0, "sender": 8,
             "window": 10, "max_packet": 10},
        ])
        self.assertEqual([c["id"] for c in report["channels"]], [0, 1])
        self.assertEqual(report["channels"][0]["peer_id"], 8)


class SchemaValidationTest(unittest.TestCase):
    def test_boolean_is_not_accepted_as_uint32(self):
        for field in ("length", "bytes"):
            op = "send_data" if field == "length" else "send_adjust"
            with self.subTest(op=op), self.assertRaises(ChannelError):
                replay([{"op": op, "channel": 0, field: True}])

    def test_values_above_uint32_are_rejected(self):
        with self.assertRaises(ChannelError):
            replay([{"op": "open", "window": 2 ** 32, "max_packet": 1}])

    def test_max_packet_must_be_positive(self):
        with self.assertRaises(ChannelError):
            replay([{"op": "open", "window": 10, "max_packet": 0}])

    def test_failure_reason_is_limited_to_four(self):
        with self.assertRaises(ChannelError):
            replay([{"op": "open", "window": 10, "max_packet": 10},
                    {"op": "failure", "channel": 0, "reason": 5}])

    def test_max_channels_is_bounded(self):
        for value in (0, 257, True):
            with self.subTest(value=value), self.assertRaises(ChannelError):
                replay([{"op": "open", "window": 1, "max_packet": 1}],
                       max_channels=value)


if __name__ == "__main__":
    unittest.main()

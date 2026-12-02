import base64
import json
import unittest
from pathlib import Path

from fixrouter import FixError, inspect_session, parse_message

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SOH = b"\x01"


def build_raw(body: bytes, body_length=None, checksum=None) -> bytes:
    """Assemble a wire frame, optionally with tampered 9/10 values."""
    head = b"8=FIX.4.4" + SOH
    blen = str(len(body) if body_length is None else body_length).encode()
    frame_wo_ck = head + b"9=" + blen + SOH + body
    ck = sum(frame_wo_ck) % 256 if checksum is None else checksum
    return frame_wo_ck + b"10=%03d" % ck + SOH


def make_msg(msg_type="0", seq=1, extra=b""):
    body = (b"35=" + msg_type.encode() + SOH + b"49=CLIENT1" + SOH
            + b"56=GW1" + SOH + b"34=" + str(seq).encode() + SOH
            + b"52=20261202-09:30:00.000" + SOH + extra)
    return base64.b64encode(build_raw(body)).decode()


def session(*msgs, **kw):
    spec = {"name": "t", "messages": [
        {"id": f"m{i + 1}", "raw_b64": m} for i, m in enumerate(msgs)]}
    spec.update(kw)
    return inspect_session(spec)


class BasicFixRouterTest(unittest.TestCase):
    def test_basic_order_flow_fixture(self):
        spec = json.loads((FIXTURES / "basic_order_flow.json").read_text(encoding="utf-8"))
        out = inspect_session(spec)
        self.assertTrue(out["valid"])
        self.assertEqual(out["final_expected_seq"], 3)
        self.assertEqual([r["msg_type"] for r in out["results"]], ["A", "D"])
        self.assertEqual(out["results"][1]["fields"]["55"], "AAPL")

    def test_rejects_empty_payload(self):
        out = inspect_session({"name": "empty", "messages": [{"id": "m1", "raw_hex": ""}]})
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"][0]["action"], "reject")


class GatewaySessionEdgeFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = json.loads((FIXTURES / "gateway_session_edge.json").read_text(encoding="utf-8"))
        cls.out = inspect_session(spec)

    def test_action_chain(self):
        self.assertEqual(
            [r["action"] for r in self.out["results"]],
            ["accept", "accept", "resend_request", "ignore_dup", "reject", "disconnect"])

    def test_session_terminal_state(self):
        self.assertFalse(self.out["valid"])
        self.assertTrue(self.out["disconnected"])
        self.assertEqual(self.out["final_expected_seq"], 3)

    def test_binary_payload_with_embedded_delimiters(self):
        fields = self.out["results"][0]["fields"]
        # RawData(96) carries 24 raw bytes incl. SOH, "10=999" and \x00\xff.
        self.assertEqual(
            fields["96"],
            (b"auth\x01token=xyz\x0110=999\x01\x00\xff").hex())
        self.assertEqual(fields["95"], "24")
        # The real CheckSum trailer survived; the embedded "10=999" did not
        # clobber it.
        self.assertEqual(fields["10"], "055")

    def test_nested_repeating_groups(self):
        groups = self.out["results"][1]["groups"]
        parties = groups["453"]
        self.assertEqual(len(parties), 2)
        self.assertEqual(parties[0]["448"], "FIRM_A")
        self.assertEqual(parties[0]["452"], "1")
        subs = parties[0]["802"]
        self.assertEqual([s["523"] for s in subs], ["DESK1", "TRADER9"])
        self.assertEqual(subs[1]["803"], "24")
        self.assertEqual(parties[1]["448"], "CLR_B")
        self.assertNotIn("802", parties[1])
        # Group members must not leak into the top-level scalar map.
        fields = self.out["results"][1]["fields"]
        for leaked in ("448", "452", "523", "803"):
            self.assertNotIn(leaked, fields)

    def test_gap_triggers_resend_request(self):
        r = self.out["results"][2]
        self.assertEqual(r["action"], "resend_request")
        self.assertEqual(r["resend_range"], [3, 4])

    def test_possdup_retransmit_ignored(self):
        r = self.out["results"][3]
        self.assertEqual(r["action"], "ignore_dup")
        self.assertTrue(r["valid"])

    def test_bad_checksum_rejected(self):
        r = self.out["results"][4]
        self.assertEqual(r["action"], "reject")
        self.assertIn("CheckSum", r["error"])

    def test_seq_too_low_disconnects(self):
        r = self.out["results"][5]
        self.assertEqual(r["action"], "disconnect")
        self.assertFalse(r["valid"])


class FramingTest(unittest.TestCase):
    def test_body_length_mismatch_rejected(self):
        body = (b"35=0" + SOH + b"49=C" + SOH + b"56=G" + SOH + b"34=1" + SOH
                + b"52=20261202-09:30:00.000" + SOH)
        raw = build_raw(body, body_length=len(body) + 1)
        with self.assertRaises(FixError):
            parse_message(raw)

    def test_checksum_mismatch_rejected(self):
        body = (b"35=0" + SOH + b"49=C" + SOH + b"56=G" + SOH + b"34=1" + SOH
                + b"52=20261202-09:30:00.000" + SOH)
        raw = build_raw(body, checksum=(sum(b"8=FIX.4.4" + SOH) % 256 + 1) % 256)
        with self.assertRaises(FixError):
            parse_message(raw)

    def test_data_length_overrun_rejected(self):
        # Declares 95=10 but only 4 payload bytes follow before SOH.
        payload = b"ab\x01cd"
        body = (b"35=A" + SOH + b"49=C" + SOH + b"56=G" + SOH + b"34=1" + SOH
                + b"52=20261202-09:30:00.000" + SOH
                + b"95=" + str(len(payload) + 3).encode() + SOH
                + b"96=" + payload + SOH)
        with self.assertRaises(FixError):
            parse_message(build_raw(body))

    def test_duplicate_scalar_tag_rejected(self):
        body = (b"35=0" + SOH + b"49=C" + SOH + b"56=G" + SOH + b"34=1" + SOH
                + b"52=20261202-09:30:00.000" + SOH + b"49=C2" + SOH)
        with self.assertRaises(FixError):
            parse_message(build_raw(body))

    def test_group_count_mismatch_rejected(self):
        body = (b"35=D" + SOH + b"49=C" + SOH + b"56=G" + SOH + b"34=1" + SOH
                + b"52=20261202-09:30:00.000" + SOH
                + b"453=2" + SOH + b"448=ONLY_ONE" + SOH + b"447=D" + SOH
                + b"452=1" + SOH + b"55=MSFT" + SOH)
        with self.assertRaises(FixError):
            parse_message(build_raw(body))

    def test_header_fields_exposed(self):
        parsed = parse_message(base64.b64decode(make_msg(seq=7)))
        self.assertEqual(parsed["fields"]["8"], "FIX.4.4")
        self.assertIn("9", parsed["fields"])
        self.assertEqual(parsed["seq_num"], 7)


class SessionStateMachineTest(unittest.TestCase):
    def test_gap_does_not_advance_expected_seq(self):
        out = session(make_msg(seq=1), make_msg(seq=4), make_msg(seq=2))
        # The gap freezes the expected sequence at 2; the retransmitted
        # seq=2 message then fills the gap and is accepted in order.
        self.assertEqual([r["action"] for r in out["results"]],
                         ["accept", "resend_request", "accept"])
        self.assertEqual(out["results"][1]["resend_range"], [2, 3])
        self.assertEqual(out["final_expected_seq"], 3)

    def test_disconnect_drops_remaining_messages(self):
        out = session(make_msg(seq=1), make_msg(seq=1), make_msg(seq=2))
        self.assertEqual([r["action"] for r in out["results"]],
                         ["accept", "disconnect", "disconnected"])
        self.assertTrue(out["disconnected"])
        self.assertFalse(out["valid"])

    def test_possdup_missing_orig_sending_time_rejected(self):
        dup = make_msg(msg_type="D", seq=1, extra=b"43=Y" + SOH)
        out = session(make_msg(seq=1), dup)
        self.assertEqual(out["results"][1]["action"], "reject")
        self.assertIn("122", out["results"][1]["error"])

    def test_possdup_orig_after_sending_time_rejected(self):
        dup = make_msg(msg_type="D", seq=1,
                       extra=(b"43=Y" + SOH
                              + b"122=20261202-09:31:00.000" + SOH))
        out = session(make_msg(seq=1), dup)
        self.assertEqual(out["results"][1]["action"], "reject")
        self.assertIn("OrigSendingTime", out["results"][1]["error"])

    def test_sequence_reset_gap_fill_advances_expected(self):
        gap_fill = make_msg(msg_type="4", seq=2,
                            extra=b"123=Y" + SOH + b"36=5" + SOH)
        out = session(make_msg(seq=1), gap_fill, make_msg(seq=5))
        self.assertEqual([r["action"] for r in out["results"]],
                         ["accept", "accept", "accept"])
        self.assertEqual(out["final_expected_seq"], 6)
        self.assertTrue(out["valid"])

    def test_invalid_new_seq_no_rejected(self):
        gap_fill = make_msg(msg_type="4", seq=2,
                            extra=b"123=Y" + SOH + b"36=2" + SOH)
        out = session(make_msg(seq=1), gap_fill)
        self.assertEqual(out["results"][1]["action"], "reject")


if __name__ == "__main__":
    unittest.main()


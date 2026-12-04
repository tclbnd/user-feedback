import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from socks5x import parse_udp, run_session  # noqa: E402


class TestSocks5xBaseline(unittest.TestCase):
    def test_basic_session(self):
        proc = subprocess.run(
            [sys.executable, "-B", "socks5x_check.py", "fixtures/basic_socks5x.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["final_state"], "ESTABLISHED")
        self.assertEqual(r0["steps"][1]["dst_addr"], "192.0.2.1")
        self.assertEqual(r0["steps"][1]["dst_port"], 443)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "socks5x_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


class TestGreeting(unittest.TestCase):
    def test_method_preference_order(self):
        # Server prefers 0x02 over 0x00 even though client lists 0x00 first.
        r = run_session([2, 0], ["05020002"], credentials={"u": "p"})
        self.assertEqual(r["steps"][0]["selected_method"], 2)
        self.assertEqual(r["steps"][0]["reply_hex"], "0502")
        self.assertEqual(r["final_state"], "AUTH")

    def test_no_auth_goes_straight_to_request(self):
        r = run_session([0], ["050100"])
        self.assertEqual(r["steps"][0]["selected_method"], 0)
        self.assertEqual(r["final_state"], "REQUEST")

    def test_no_acceptable_method(self):
        r = run_session([2], ["050100"])
        s = r["steps"][0]
        self.assertFalse(s["ok"])
        self.assertEqual(s["error_code"], "NO_ACCEPTABLE_METHOD")
        self.assertEqual(s["reply_hex"], "05ff")
        self.assertEqual(r["final_state"], "CLOSED")

    def test_greeting_bad_version(self):
        r = run_session([0], ["040100"])
        self.assertEqual(r["steps"][0]["error_code"], "INVALID_VERSION")
        self.assertEqual(r["final_state"], "CLOSED")

    def test_greeting_truncated(self):
        r = run_session([0], ["0502"])
        self.assertEqual(r["steps"][0]["error_code"], "TRUNCATED")

    def test_greeting_trailing_bytes(self):
        r = run_session([0], ["050100ff"])
        self.assertEqual(r["steps"][0]["error_code"], "TRAILING_BYTES")

    def test_invalid_hex(self):
        r = run_session([0], ["zz"])
        self.assertEqual(r["steps"][0]["error_code"], "INVALID_HEX")
        self.assertEqual(r["final_state"], "CLOSED")


class TestAuth(unittest.TestCase):
    def _session(self, auth_frame, credentials=None):
        return run_session([2], ["050102", auth_frame],
                           credentials=credentials or {"alice": "s3cr3t"})

    def test_auth_success(self):
        r = self._session("0105616c69636506733363723374")
        s = r["steps"][1]
        self.assertTrue(s["ok"])
        self.assertEqual(s["stage"], "AUTH")
        self.assertEqual(s["reply_hex"], "0100")
        self.assertEqual(s["authenticated_user"], "alice")
        self.assertEqual(r["final_state"], "REQUEST")

    def test_auth_wrong_password(self):
        r = self._session("0105616c69636503626164")
        s = r["steps"][1]
        self.assertFalse(s["ok"])
        self.assertEqual(s["error_code"], "AUTH_FAILED")
        self.assertEqual(s["reply_hex"], "0101")
        self.assertEqual(r["final_state"], "CLOSED")

    def test_auth_unknown_user(self):
        r = self._session("0103626f620178")
        self.assertEqual(r["steps"][1]["error_code"], "AUTH_FAILED")

    def test_auth_bad_subneg_version(self):
        r = self._session("0205616c69636506733363723374")
        self.assertEqual(r["steps"][1]["error_code"], "INVALID_VERSION")

    def test_auth_truncated(self):
        r = self._session("0105616c")
        self.assertEqual(r["steps"][1]["error_code"], "TRUNCATED")

    def test_auth_trailing_bytes(self):
        r = self._session("0105616c6963650673336372337400")
        self.assertEqual(r["steps"][1]["error_code"], "TRAILING_BYTES")


class TestRequest(unittest.TestCase):
    GREETING = "050100"

    def _session(self, request_frame, methods=(0,)):
        return run_session(list(methods), [self.GREETING, request_frame])

    def test_connect_ipv4(self):
        r = self._session("05010001c000020101bb")
        s = r["steps"][1]
        self.assertTrue(s["ok"])
        self.assertEqual(s["command"], "CONNECT")
        self.assertEqual(s["atyp"], "ipv4")
        self.assertEqual(s["dst_addr"], "192.0.2.1")
        self.assertEqual(s["dst_port"], 443)
        self.assertEqual(s["reply_hex"], "05000001000000000000")
        self.assertEqual(r["final_state"], "ESTABLISHED")

    def test_connect_domain(self):
        r = self._session("050100030b6578616d706c652e636f6d01bb")
        s = r["steps"][1]
        self.assertEqual(s["atyp"], "domain")
        self.assertEqual(s["dst_addr"], "example.com")
        self.assertEqual(s["dst_port"], 443)

    def test_connect_ipv6(self):
        r = self._session("0501000420010db80000000000000000000000010050")
        s = r["steps"][1]
        self.assertEqual(s["atyp"], "ipv6")
        self.assertEqual(s["dst_addr"], "2001:db8::1")
        self.assertEqual(s["dst_port"], 80)

    def test_bind_command(self):
        r = self._session("050200017f0000011f90")
        s = r["steps"][1]
        self.assertTrue(s["ok"])
        self.assertEqual(s["command"], "BIND")
        self.assertEqual(r["final_state"], "ESTABLISHED")

    def test_udp_associate_command(self):
        r = self._session("05030001000000000000")
        s = r["steps"][1]
        self.assertTrue(s["ok"])
        self.assertEqual(s["command"], "UDP_ASSOCIATE")

    def test_unsupported_command_rep07(self):
        r = self._session("05090001c000020101bb")
        s = r["steps"][1]
        self.assertFalse(s["ok"])
        self.assertEqual(s["error_code"], "UNSUPPORTED_COMMAND")
        self.assertEqual(s["reply_hex"], "05070001000000000000")
        self.assertEqual(r["final_state"], "CLOSED")

    def test_unsupported_atyp_rep08(self):
        r = self._session("05010005c000020101bb")
        s = r["steps"][1]
        self.assertFalse(s["ok"])
        self.assertEqual(s["error_code"], "UNSUPPORTED_ATYP")
        self.assertEqual(s["reply_hex"], "05080001000000000000")

    def test_request_bad_version(self):
        r = self._session("04010001c000020101bb")
        self.assertEqual(r["steps"][1]["error_code"], "INVALID_VERSION")

    def test_request_bad_reserved(self):
        r = self._session("05010101c000020101bb")
        self.assertEqual(r["steps"][1]["error_code"], "INVALID_RESERVED")

    def test_request_truncated(self):
        r = self._session("05010001c000")
        self.assertEqual(r["steps"][1]["error_code"], "TRUNCATED")

    def test_request_trailing_bytes(self):
        r = self._session("05010001c000020101bbff")
        self.assertEqual(r["steps"][1]["error_code"], "TRAILING_BYTES")

    def test_request_invalid_domain(self):
        # Empty label ("example..com") is not a valid domain.
        r = self._session("050100030d6578616d706c652e2e636f6d01bb")
        self.assertEqual(r["steps"][1]["error_code"], "INVALID_DOMAIN")

    def test_frame_after_established_is_invalid_state(self):
        r = run_session([0], [self.GREETING, "05010001c000020101bb", "05010001c000020101bb"])
        s = r["steps"][2]
        self.assertFalse(s["ok"])
        self.assertEqual(s["error_code"], "INVALID_STATE")
        self.assertEqual(r["final_state"], "ESTABLISHED")

    def test_frame_after_close_is_invalid_state(self):
        r = run_session([2], ["050100", "050100"])
        self.assertEqual(r["steps"][0]["error_code"], "NO_ACCEPTABLE_METHOD")
        self.assertEqual(r["steps"][1]["error_code"], "INVALID_STATE")
        self.assertEqual(r["final_state"], "CLOSED")


class TestParseUdp(unittest.TestCase):
    def test_udp_ipv4(self):
        r = parse_udp("00000001c000020101bb6869")
        self.assertTrue(r["ok"])
        self.assertEqual(r["atyp"], "ipv4")
        self.assertEqual(r["dst_addr"], "192.0.2.1")
        self.assertEqual(r["dst_port"], 443)
        self.assertEqual(r["payload_len"], 2)
        self.assertEqual(r["payload_hex"], "6869")

    def test_udp_ipv6(self):
        r = parse_udp("0000000420010db800000000000000000000000100356869")
        self.assertTrue(r["ok"])
        self.assertEqual(r["atyp"], "ipv6")
        self.assertEqual(r["dst_addr"], "2001:db8::1")
        self.assertEqual(r["dst_port"], 53)
        self.assertEqual(r["payload_hex"], "6869")

    def test_udp_domain(self):
        r = parse_udp("000000030b6578616d706c652e636f6d01bb00")
        self.assertTrue(r["ok"])
        self.assertEqual(r["atyp"], "domain")
        self.assertEqual(r["dst_addr"], "example.com")
        self.assertEqual(r["dst_port"], 443)
        self.assertEqual(r["payload_len"], 1)

    def test_udp_fragment_rejected(self):
        r = parse_udp("000001010101010100356869")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "FRAGMENTATION_UNSUPPORTED")

    def test_udp_bad_reserved(self):
        r = parse_udp("00010001c000020101bb")
        self.assertEqual(r["error_code"], "INVALID_RESERVED")

    def test_udp_truncated(self):
        r = parse_udp("0000")
        self.assertEqual(r["error_code"], "TRUNCATED")

    def test_udp_unsupported_atyp(self):
        r = parse_udp("00000007c000020101bb")
        self.assertEqual(r["error_code"], "UNSUPPORTED_ATYP")

    def test_udp_invalid_hex(self):
        r = parse_udp("00zz")
        self.assertEqual(r["error_code"], "INVALID_HEX")


class TestStrictFixture(unittest.TestCase):
    def test_strict_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "socks5x_check.py", "fixtures/strict_socks5x.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        results = rep["results"]

        # Session 1: auth + domain CONNECT succeeds end to end.
        r0 = results[0]
        self.assertEqual(r0["final_state"], "ESTABLISHED")
        self.assertEqual(r0["steps"][0]["selected_method"], 2)
        self.assertEqual(r0["steps"][1]["authenticated_user"], "alice")
        self.assertEqual(r0["steps"][2]["atyp"], "domain")
        self.assertEqual(r0["steps"][2]["dst_addr"], "example.com")
        self.assertEqual(r0["steps"][2]["dst_port"], 443)

        # Session 2: no common method -> 05ff and closed.
        r1 = results[1]
        self.assertEqual(r1["steps"][0]["error_code"], "NO_ACCEPTABLE_METHOD")
        self.assertEqual(r1["steps"][0]["reply_hex"], "05ff")
        self.assertEqual(r1["final_state"], "CLOSED")

        # UDP datagram with IPv6 destination parses cleanly.
        r2 = results[2]
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["atyp"], "ipv6")
        self.assertEqual(r2["dst_addr"], "2001:db8::1")
        self.assertEqual(r2["dst_port"], 53)
        self.assertEqual(r2["payload_hex"], "6869")

        # Fragmented datagram is rejected.
        r3 = results[3]
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["error_code"], "FRAGMENTATION_UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()

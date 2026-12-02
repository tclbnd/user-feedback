import json
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from pgwireproxy import inspect_session

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def cstr(text):
    return text.encode("utf-8") + b"\x00"


def frame(mtype, body=b""):
    return (mtype.encode("latin1") + struct.pack(">i", len(body) + 4) + body).hex()


def startup_frame(params, code=0x00030000):
    body = b"".join(cstr(k) + cstr(v) for k, v in params.items()) + b"\x00"
    return (struct.pack(">iI", len(body) + 8, code) + body).hex()


def session(*segments):
    return {"name": "synthetic", "segments": [{"dir": d, "hex": h} for d, h in segments]}


AUTH_OK = frame("R", struct.pack(">i", 0))
READY_IDLE = frame("Z", b"I")
STARTUP = startup_frame({"user": "app", "database": "orders"})


class FixtureTest(unittest.TestCase):
    def test_basic_simple_query_fixture(self):
        spec = json.loads((FIXTURES / "basic_simple_query.json").read_text(encoding="utf-8"))
        out = inspect_session(spec)
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["summary"]["protocol_version"], "3.0")
        self.assertEqual(out["summary"]["query_count"], 1)
        self.assertEqual(out["summary"]["tx_status"], "I")
        self.assertEqual(out["summary"]["auth_methods"], ["AuthenticationOk"])
        types = [m["type"] for m in out["messages"]]
        self.assertEqual(
            types,
            ["StartupMessage", "AuthenticationOk", "ParameterStatus",
             "ReadyForQuery", "Query", "CommandComplete", "ReadyForQuery",
             "Terminate"],
        )

    def test_extended_tx_audit_fixture(self):
        spec = json.loads((FIXTURES / "extended_tx_audit.json").read_text(encoding="utf-8"))
        out = inspect_session(spec)
        self.assertTrue(out["valid"], out["error"])
        summary = out["summary"]
        self.assertEqual(summary["protocol_version"], "3.0")
        self.assertEqual(
            summary["startup_params"],
            {"user": "ledger", "database": "core", "application_name": "audit"},
        )
        self.assertTrue(summary["ssl_requested"])
        self.assertIsNone(summary["cancel_request"])
        self.assertEqual(
            summary["auth_methods"],
            ["AuthenticationSASL", "AuthenticationSASLContinue",
             "AuthenticationSASLFinal", "AuthenticationOk"],
        )
        self.assertEqual(summary["backend_pid"], 8120)
        self.assertEqual(summary["tx_status"], "E")
        self.assertEqual(summary["query_count"], 1)
        self.assertEqual(summary["error_codes"], ["23505"])

        by_type = {}
        for msg in out["messages"]:
            by_type.setdefault(msg["type"], []).append(msg)

        self.assertEqual(by_type["SSLRequest"], [{"dir": "F", "type": "SSLRequest"}])
        sasl = by_type["AuthenticationSASL"][0]
        self.assertEqual(sasl["mechanisms"], ["SCRAM-SHA-256"])
        self.assertEqual(by_type["AuthenticationSASLContinue"][0]["data"],
                         "r=nonce1,s=c2FsdA==,i=4096")
        self.assertEqual(by_type["AuthenticationSASLFinal"][0]["data"], "v=proof==")
        key = by_type["BackendKeyData"][0]
        self.assertEqual((key["pid"], key["secret_key_hex"]), (8120, "deadbeef"))

        parse = by_type["Parse"][0]
        self.assertEqual(parse["name"], "st_order")
        self.assertEqual(parse["param_type_oids"], [23, 25, 17])

        bind = by_type["Bind"][0]
        self.assertEqual(bind["portal"], "p1")
        self.assertEqual(bind["result_formats"], ["text", "text", "binary"])
        p1, p2, p3 = bind["params"]
        self.assertEqual((p1["format"], p1["is_null"], p1["value"]), ("text", False, "1001"))
        self.assertTrue(p2["is_null"])
        self.assertIsNone(p2["value"])
        self.assertEqual((p3["format"], p3["value_hex"]), ("binary", "0102ff"))

        row1, row2 = by_type["DataRow"]
        # NULL vs empty string must stay distinguishable.
        self.assertFalse(row1["columns"][1]["is_null"])
        self.assertEqual(row1["columns"][1]["value"], "")
        self.assertTrue(row2["columns"][1]["is_null"])
        self.assertEqual(row1["columns"][2]["value_hex"], "0102ff")
        self.assertEqual(row1["columns"][2]["format"], "binary")

        err = by_type["ErrorResponse"][0]
        self.assertEqual(err["fields"]["C"], "23505")
        self.assertEqual(err["fields"]["S"], "ERROR")
        self.assertEqual(err["fields"]["M"], "duplicate key value")

        desc = by_type["RowDescription"][0]
        self.assertEqual([f["name"] for f in desc["fields"]], ["id", "note", "raw"])
        self.assertEqual(desc["fields"][2]["format"], "binary")


class NegotiationTest(unittest.TestCase):
    def test_ssl_request_accepted(self):
        out = inspect_session(session(
            ("F", "0000000804d2162f"),
            ("B", "53"),
            ("F", STARTUP),
            ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertTrue(out["summary"]["ssl_requested"])
        resp = out["messages"][1]
        self.assertEqual(resp, {"dir": "B", "type": "SSLResponse", "accepted": True})

    def test_ssl_request_refused(self):
        out = inspect_session(session(
            ("F", "0000000804d2162f"),
            ("B", "4e"),
            ("F", STARTUP),
            ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["messages"][1]["type"], "SSLResponse")
        self.assertFalse(out["messages"][1]["accepted"])

    def test_gssenc_request(self):
        out = inspect_session(session(
            ("F", "0000000804d21630"),
            ("B", "47"),
            ("F", STARTUP),
            ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertFalse(out["summary"]["ssl_requested"])
        self.assertEqual(out["messages"][0]["type"], "GSSENCRequest")
        self.assertEqual(out["messages"][1],
                         {"dir": "B", "type": "GSSENCResponse", "accepted": True})

    def test_cancel_request(self):
        cancel = struct.pack(">iIiI", 16, 80877102, 4242, 0xDEADBEEF).hex()
        out = inspect_session(session(("F", cancel)))
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["summary"]["cancel_request"],
                         {"pid": 4242, "secret_key_hex": "deadbeef"})
        self.assertEqual(out["messages"][0]["type"], "CancelRequest")
        self.assertEqual(out["messages"][0]["secret_key_hex"], "deadbeef")

    def test_cancel_request_bad_length_rejected(self):
        cancel = struct.pack(">iIi", 12, 80877102, 1).hex()
        out = inspect_session(session(("F", cancel)))
        self.assertFalse(out["valid"])
        self.assertIn("CancelRequest", out["error"])


class AuthenticationTest(unittest.TestCase):
    def test_md5_password_exchange(self):
        md5_req = frame("R", struct.pack(">i", 5) + bytes.fromhex("01020304"))
        passwd = frame("p", cstr("md5secret"))
        out = inspect_session(session(
            ("F", STARTUP), ("B", md5_req), ("F", passwd), ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["summary"]["auth_methods"],
                         ["AuthenticationMD5Password", "AuthenticationOk"])
        self.assertEqual(out["messages"][1]["salt_hex"], "01020304")
        self.assertEqual(out["messages"][2],
                         {"dir": "F", "type": "PasswordMessage", "password": "md5secret"})

    def test_cleartext_password_exchange(self):
        clear_req = frame("R", struct.pack(">i", 3))
        passwd = frame("p", cstr("hunter2"))
        out = inspect_session(session(
            ("F", STARTUP), ("B", clear_req), ("F", passwd), ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["messages"][1]["type"], "AuthenticationCleartextPassword")
        self.assertEqual(out["messages"][2]["type"], "PasswordMessage")

    def test_full_sasl_exchange(self):
        sasl_req = frame("R", struct.pack(">i", 10) + cstr("SCRAM-SHA-256") + b"\x00")
        client_first = "n,,n=app,r=abc"
        sasl_initial = frame(
            "p", cstr("SCRAM-SHA-256") + struct.pack(">i", len(client_first)) + client_first.encode()
        )
        sasl_cont = frame("R", struct.pack(">i", 11) + b"r=abcdef,s=c2FsdA==,i=4096")
        client_final = frame("p", b"c=biws,r=abcdef,p=proof")
        sasl_final = frame("R", struct.pack(">i", 12) + b"v=serverproof")
        out = inspect_session(session(
            ("F", STARTUP),
            ("B", sasl_req),
            ("F", sasl_initial),
            ("B", sasl_cont),
            ("F", client_final),
            ("B", sasl_final + AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        types = [m["type"] for m in out["messages"]]
        self.assertEqual(
            types,
            ["StartupMessage", "AuthenticationSASL", "SASLInitialResponse",
             "AuthenticationSASLContinue", "SASLResponse",
             "AuthenticationSASLFinal", "AuthenticationOk", "ReadyForQuery"],
        )
        initial = out["messages"][2]
        self.assertEqual(initial["mechanism"], "SCRAM-SHA-256")
        self.assertEqual(initial["data"], client_first)
        self.assertEqual(out["messages"][4]["data"], "c=biws,r=abcdef,p=proof")

    def test_gss_response(self):
        gss_req = frame("R", struct.pack(">i", 7))
        gss_token = frame("p", bytes.fromhex("de ad be ef".replace(" ", "")))
        out = inspect_session(session(
            ("F", STARTUP), ("B", gss_req), ("F", gss_token), ("B", AUTH_OK + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        self.assertEqual(out["messages"][2],
                         {"dir": "F", "type": "GSSResponse", "data_hex": "deadbeef"})

    def test_unsupported_auth_code_rejected(self):
        bogus = frame("R", struct.pack(">i", 99))
        out = inspect_session(session(("F", STARTUP), ("B", bogus)))
        self.assertFalse(out["valid"])
        self.assertIn("authentication", out["error"])


class ExtendedPipelineTest(unittest.TestCase):
    def test_describe_close_flush_and_completions(self):
        parse = frame("P", cstr("s1") + cstr("SELECT $1") + struct.pack(">hI", 1, 23))
        describe = frame("D", b"S" + cstr("s1"))
        bind = frame(
            "B",
            cstr("") + cstr("s1")
            + struct.pack(">h", 0)
            + struct.pack(">h", 1) + struct.pack(">i", 3) + b"abc"
            + struct.pack(">h", 0),
        )
        execute = frame("E", cstr("") + struct.pack(">i", 0))
        close = frame("C", b"P" + cstr(""))
        flush = frame("H")
        sync = frame("S")
        backend = (
            frame("1")
            + frame("t", struct.pack(">hI", 1, 23))
            + frame("n")
            + frame("2")
            + frame("D", struct.pack(">h", 1) + struct.pack(">i", 3) + b"abc")
            + frame("s")
            + frame("3")
            + frame("C", cstr("SELECT 1"))
            + READY_IDLE
        )
        out = inspect_session(session(
            ("F", STARTUP),
            ("B", AUTH_OK + READY_IDLE),
            ("F", parse + describe + bind + execute + close + flush + sync),
            ("B", backend),
        ))
        self.assertTrue(out["valid"], out["error"])
        types = [m["type"] for m in out["messages"]]
        for expected in ("Parse", "Describe", "Bind", "Execute", "Close", "Flush",
                         "Sync", "ParseComplete", "ParameterDescription", "NoData",
                         "BindComplete", "DataRow", "PortalSuspended", "CloseComplete",
                         "CommandComplete"):
            self.assertIn(expected, types)
        self.assertEqual(out["summary"]["query_count"], 1)
        describe_msg = next(m for m in out["messages"] if m["type"] == "Describe")
        self.assertEqual((describe_msg["kind"], describe_msg["name"]), ("S", "s1"))
        row = next(m for m in out["messages"] if m["type"] == "DataRow")
        self.assertEqual(row["columns"][0]["value"], "abc")

    def test_bind_format_broadcast_and_null(self):
        # One format code applies to every parameter; -1 length marks NULL.
        bind = frame(
            "B",
            cstr("p") + cstr("s")
            + struct.pack(">h", 1) + struct.pack(">h", 1)      # 1 fmt code: binary
            + struct.pack(">h", 2)                              # 2 params
            + struct.pack(">i", 2) + b"\x00\x01"
            + struct.pack(">i", -1)                             # NULL
            + struct.pack(">h", 0),
        )
        out = inspect_session(session(
            ("F", STARTUP), ("B", AUTH_OK + READY_IDLE), ("F", bind),
        ))
        self.assertTrue(out["valid"], out["error"])
        params = out["messages"][-1]["params"]
        self.assertEqual(params[0]["format"], "binary")
        self.assertEqual(params[0]["value_hex"], "0001")
        self.assertEqual(params[1]["format"], "binary")
        self.assertTrue(params[1]["is_null"])

    def test_bind_format_count_mismatch_rejected(self):
        bind = frame(
            "B",
            cstr("") + cstr("")
            + struct.pack(">h", 2) + struct.pack(">hh", 0, 1)   # 2 fmt codes
            + struct.pack(">h", 3)                              # but 3 params
            + struct.pack(">i", 0) * 3
            + struct.pack(">h", 0),
        )
        out = inspect_session(session(
            ("F", STARTUP), ("B", AUTH_OK + READY_IDLE), ("F", bind),
        ))
        self.assertFalse(out["valid"])
        self.assertIn("format code", out["error"])

    def test_notice_and_empty_query(self):
        notice = frame("N", b"SNOTICE\x00C00000\x00Mheads up\x00\x00")
        out = inspect_session(session(
            ("F", STARTUP),
            ("B", AUTH_OK + READY_IDLE),
            ("F", frame("Q", cstr(""))),
            ("B", notice + frame("I") + READY_IDLE),
        ))
        self.assertTrue(out["valid"], out["error"])
        types = [m["type"] for m in out["messages"]]
        self.assertIn("NoticeResponse", types)
        self.assertIn("EmptyQueryResponse", types)
        note = next(m for m in out["messages"] if m["type"] == "NoticeResponse")
        self.assertEqual(note["fields"]["M"], "heads up")
        self.assertEqual(out["summary"]["error_codes"], [])


class FrameBoundaryTest(unittest.TestCase):
    def test_rejects_empty_segments(self):
        out = inspect_session({"name": "empty", "segments": []})
        self.assertFalse(out["valid"])
        self.assertTrue(out["error"])

    def test_rejects_bad_direction(self):
        out = inspect_session({"segments": [{"dir": "X", "hex": "00"}]})
        self.assertFalse(out["valid"])
        self.assertIn("direction", out["error"])

    def test_rejects_bad_hex(self):
        out = inspect_session({"segments": [{"dir": "F", "hex": "zz"}]})
        self.assertFalse(out["valid"])

    def test_rejects_truncated_startup(self):
        out = inspect_session(session(("F", "000000210003")))
        self.assertFalse(out["valid"])
        self.assertIn("startup", out["error"])

    def test_rejects_truncated_frame_header(self):
        out = inspect_session(session(("F", STARTUP), ("F", "5100")))
        self.assertFalse(out["valid"])
        self.assertIn("truncated frame header", out["error"])

    def test_rejects_invalid_frame_length(self):
        out = inspect_session(session(("F", STARTUP), ("F", "5100000003")))
        self.assertFalse(out["valid"])
        self.assertIn("invalid frame length", out["error"])

    def test_rejects_truncated_frame_body(self):
        out = inspect_session(session(("F", STARTUP), ("F", "5100000064" + "00" * 4)))
        self.assertFalse(out["valid"])
        self.assertIn("truncated", out["error"])

    def test_rejects_unknown_message_type(self):
        out = inspect_session(session(("F", STARTUP), ("F", frame("?"))))
        self.assertFalse(out["valid"])
        self.assertIn("unsupported frontend message", out["error"])

    def test_rejects_trailing_bytes_in_frame(self):
        out = inspect_session(session(("F", STARTUP), ("F", frame("Q", cstr("SELECT 1") + b"XX"))))
        self.assertFalse(out["valid"])
        self.assertIn("trailing", out["error"])

    def test_rejects_unterminated_string(self):
        out = inspect_session(session(("F", STARTUP), ("F", frame("Q", b"SELECT 1"))))
        self.assertFalse(out["valid"])
        self.assertIn("unterminated", out["error"])

    def test_rejects_invalid_ready_status(self):
        out = inspect_session(session(("F", STARTUP), ("B", AUTH_OK + frame("Z", b"Q"))))
        self.assertFalse(out["valid"])
        self.assertIn("transaction status", out["error"])

    def test_failed_session_reports_empty_messages(self):
        out = inspect_session(session(("F", STARTUP), ("F", frame("Q", cstr("SELECT 1") + b"XX"))))
        self.assertEqual(out["messages"], [])
        self.assertEqual(out["summary"]["protocol_version"], "3.0")


class CliTest(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "pgwire_cli.py", *args],
            cwd=ROOT, capture_output=True, text=True,
        )

    def test_cli_processes_all_fixtures(self):
        proc = self._run_cli(
            "fixtures/basic_simple_query.json", "fixtures/extended_tx_audit.json"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        results = json.loads(proc.stdout)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item["valid"] for item in results))
        self.assertEqual(results[1]["summary"]["error_codes"], ["23505"])

    def test_cli_without_args_exits_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()


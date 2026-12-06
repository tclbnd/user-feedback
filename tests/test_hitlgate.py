import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hitlgate import GateError, args_hash, evaluate_case, normalize_path  # noqa: E402

TOOLS = {
    "read_file": {"risk": "low", "path_arg": "path"},
    "write_file": {"risk": "high", "path_arg": "path"},
    "http_post": {"risk": "high", "url_arg": "url"},
}
POLICIES = [
    {"id": "deny-secrets", "tool": "*", "path_prefix": "/workspace/secrets", "action": "deny"},
    {"id": "internal", "tool": "http_post", "domain": "corp.example", "action": "allow"},
]
REFUND = json.loads((ROOT / "fixtures/refund_hitlgate.json").read_text(encoding="utf-8"))


def run(events, policies=POLICIES):
    return evaluate_case({"name": "t", "tools": TOOLS, "policies": policies, "events": events})


def call(t, cid, tool, args, ticket=None, session="s1"):
    ev = {"t": t, "type": "call", "id": cid, "session": session, "tool": tool, "args": args}
    if ticket:
        ev["ticket"] = ticket
    return ev


def approve(t, tid, cid, scope="once", ttl=100, **extra):
    ev = {"t": t, "type": "approve", "ticket": tid, "call": cid, "scope": scope, "ttl_s": ttl}
    ev.update(extra)
    return ev


class GateTests(unittest.TestCase):
    def test_default_actions_by_risk(self):
        rep = run([call(0, "a", "read_file", {"path": "/w/a.txt"}), call(1, "b", "write_file", {"path": "/w/a.txt"})])
        self.assertEqual([r["decision"] for r in rep["results"]], ["ALLOW", "PENDING"])
        self.assertEqual(rep["results"][1]["code"], "APPROVAL_REQUIRED")

    def test_once_ticket_used_once(self):
        args = {"path": "/w/out.md", "content": "v1"}
        rep = run([call(0, "a", "write_file", args), approve(1, "T1", "a"),
                   call(2, "b", "write_file", args, "T1"), call(3, "c", "write_file", args, "T1")])
        self.assertEqual(rep["results"][1]["args_hash"], args_hash(args))
        self.assertEqual(rep["results"][1]["expires_at"], 101)
        self.assertEqual([r.get("code") for r in rep["results"][2:]], [None, "TICKET_CONSUMED"])
        self.assertEqual(rep["tickets"][0]["status"], "consumed")


class CliTests(unittest.TestCase):
    def test_fixtures_and_exit_codes(self):
        cli = [sys.executable, "-B", str(ROOT / "hitlgate_check.py")]
        self.assertEqual(subprocess.run(cli, capture_output=True).returncode, 2)
        proc = subprocess.run(cli + [str(ROOT / "fixtures/basic_hitlgate.json")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        rep = json.loads(proc.stdout)[0]
        self.assertEqual([r.get("decision") for r in rep["results"] if r["event"] == "call"],
                         ["ALLOW", "PENDING", "ALLOW", "DENY", "DENY", "ALLOW", "DENY", "ALLOW"])
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text(json.dumps({"name": "bad", "tools": {}, "events": []}), encoding="utf-8")
            proc = subprocess.run(cli + [str(bad)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIs(json.loads(proc.stdout)[0]["valid"], False)


class ReplayShapeTests(unittest.TestCase):
    def test_documented_fixtures_are_valid_and_ordered(self):
        cli = [sys.executable, "-B", str(ROOT / "hitlgate_check.py")]
        proc = subprocess.run(cli + [str(ROOT / "fixtures/strict_hitlgate.json"),
                                     str(ROOT / "fixtures/refund_hitlgate.json")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        strict, refund = json.loads(proc.stdout)
        self.assertTrue(strict["valid"] and refund["valid"])
        self.assertEqual([r["decision"] for r in strict["results"] if r["event"] == "call"],
                         ["DENY", "ALLOW", "DENY", "PENDING", "PENDING", "ALLOW", "DENY",
                          "ALLOW", "DENY", "PENDING", "ALLOW", "DENY", "ALLOW"])
        self.assertEqual([t["status"] for t in strict["tickets"]],
                         ["revoked", "revoked", "consumed", "revoked", "active"])
        self.assertEqual([r["revoked"] for r in strict["results"] if r["event"] == "revoke"],
                         [["T1", "T2", "T3"]])

    def test_scope_semantics(self):
        rep = run([call(0, "a", "write_file", {"path": "/w/a", "content": "x"}),
                   approve(1, "T1", "a", scope="session"),
                   call(2, "b", "write_file", {"path": "/w/a", "content": "x"}, "T1"),
                   call(3, "c", "write_file", {"path": "/w/a", "content": "y"}, "T1"),
                   call(4, "d", "write_file", {"path": "/w/a", "content": "x"}, "T1", session="s2")])
        self.assertEqual(rep["tickets"][0]["scope"], "session")
        codes = [r.get("code") for r in rep["results"] if r["event"] == "call"]
        self.assertEqual(codes, ["APPROVAL_REQUIRED", None, "ARG_TAMPERED", "TICKET_SCOPE_MISMATCH"])
        self.assertEqual(rep["tickets"][0]["status"], "active")

    def test_path_prefix_and_normalization(self):
        rep = run([call(0, "a", "write_file", {"path": "/w/out/a.md", "content": "v1"}),
                   approve(1, "T1", "a", scope="path_prefix", path_prefix="/w/out"),
                   call(2, "b", "write_file", {"path": "/w/out/./sub/b.md", "content": "v2"}, "T1"),
                   call(3, "c", "write_file", {"path": "/w/outbox/c.md", "content": "v3"}, "T1"),
                   call(4, "d", "write_file", {"path": "/w/out/../../escape.md", "content": "v4"}, "T1")])
        codes = [r.get("code") for r in rep["results"] if r["event"] == "call"]
        self.assertEqual(codes, ["APPROVAL_REQUIRED", None, "TICKET_SCOPE_MISMATCH", "PATH_TRAVERSAL"])
        self.assertEqual(normalize_path("/w/out/./sub/b.md"), "/w/out/sub/b.md")

    def test_batch_is_all_or_nothing(self):
        args = {"path": "/w/out/b.md", "content": "rows"}
        events = [call(0, "a", "write_file", args), approve(1, "T1", "a"),
                  {"t": 2, "type": "batch", "session": "s1", "calls": [
                      {"id": "bA", "tool": "read_file", "args": {"path": "/w/r.md"}},
                      {"id": "bB", "tool": "write_file", "args": args, "ticket": "T1"},
                      {"id": "bC", "tool": "http_post", "args": {"url": "https://paste.example/u"}}]},
                  call(3, "c", "write_file", args, "T1")]
        rep = run(events, POLICIES + [{"id": "block-paste", "tool": "*",
                                       "domain": "paste.example", "action": "deny"}])
        batch = [r for r in rep["results"] if r["event"] == "batch"][0]
        self.assertTrue(batch["blocked"])
        self.assertEqual([r["code"] for r in batch["results"]],
                         ["BATCH_BLOCKED", "BATCH_BLOCKED", "POLICY_DENIED"])
        self.assertEqual([r.get("decision") for r in rep["results"] if r["event"] == "call"][-1], "ALLOW")
        self.assertEqual(rep["tickets"][0]["status"], "consumed")


class RefundTicketReplayTests(unittest.TestCase):
    """The work order a reviewer sees before and after the supervisor signs off."""

    def test_before_and_after_the_same_refund_call(self):
        rep = evaluate_case(REFUND)
        calls = {r["id"]: r for r in rep["results"] if r["event"] == "call"}
        self.assertEqual((calls["s1"]["decision"], calls["s1"]["code"]), ("PENDING", "APPROVAL_REQUIRED"))
        self.assertEqual((calls["s3"]["decision"], calls["s3"]["code"]), ("ALLOW", None))
        self.assertEqual(calls["s3"]["ticket"], "R1")
        self.assertEqual((calls["s2"]["decision"], calls["s2"]["code"]), ("DENY", "ARG_TAMPERED"))
        self.assertEqual((calls["s4"]["decision"], calls["s4"]["code"]), ("DENY", "TICKET_CONSUMED"))
        self.assertEqual(calls["q1"]["decision"], "ALLOW")
        self.assertEqual((calls["q2"]["decision"], calls["q2"]["code"]), ("DENY", "POLICY_DENIED"))
        self.assertEqual(calls["q2"]["policy"], "deny-vault")
        self.assertEqual((calls["s5"]["decision"], calls["s5"]["code"]), ("PENDING", "APPROVAL_REQUIRED"))
        self.assertEqual(calls["s6"]["decision"], "ALLOW")
        self.assertEqual([t["status"] for t in rep["tickets"]],
                         ["consumed", "consumed", "consumed", "revoked", "revoked", "consumed"])

    def test_amended_material_needs_a_fresh_sign_off(self):
        rep = evaluate_case(REFUND)
        calls = {r["id"]: r for r in rep["results"] if r["event"] == "call"}
        self.assertEqual((calls["u2"]["decision"], calls["u2"]["code"]), ("DENY", "ARG_TAMPERED"))
        self.assertEqual(calls["u3"]["decision"], "ALLOW")
        self.assertEqual(calls["u4"]["code"], "TICKET_CONSUMED")
        self.assertEqual(calls["u5"]["decision"], "ALLOW")
        self.assertEqual(calls["u6"]["code"], "ARG_TAMPERED")

    def test_revocation_stops_the_work_order(self):
        rep = evaluate_case(REFUND)
        revoked = [r["revoked"] for r in rep["results"] if r["event"] == "revoke"]
        self.assertEqual(revoked, [["R6", "R5"]])
        calls = {r["id"]: r for r in rep["results"] if r["event"] == "call"}
        self.assertEqual((calls["v2"]["decision"], calls["v2"]["code"]), ("DENY", "TICKET_REVOKED"))

    def test_failed_batch_keeps_the_ticket_for_a_retry(self):
        rep = evaluate_case(REFUND)
        batch = [r for r in rep["results"] if r["event"] == "batch"][0]
        self.assertTrue(batch["blocked"])
        self.assertEqual([r["code"] for r in batch["results"]],
                         ["BATCH_BLOCKED", "BATCH_BLOCKED", "POLICY_DENIED"])
        calls = {r["id"]: r for r in rep["results"] if r["event"] == "call"}
        self.assertEqual((calls["b1"]["decision"], calls["b1"]["code"]), ("ALLOW", None))
        self.assertEqual(calls["b1"]["ticket"], "R4")

    def test_cross_order_tampering_is_rejected(self):
        rep = evaluate_case(REFUND)
        calls = {r["id"]: r for r in rep["results"] if r["event"] == "call"}
        self.assertEqual((calls["s2"]["decision"], calls["s2"]["code"]), ("DENY", "ARG_TAMPERED"))
        self.assertEqual((calls["s3"]["decision"], calls["s3"]["code"]), ("ALLOW", None))

    def test_ruling_report_supports_ticket_state_checks(self):
        rep = evaluate_case(REFUND)
        self.assertIs(rep["valid"], True)
        self.assertIsNone(rep["error"])
        self.assertEqual([t["ticket"] for t in rep["tickets"]], ["R1", "R2", "R3", "R6", "R5", "R4"])
        self.assertEqual(set(t["status"] for t in rep["tickets"]), {"consumed", "revoked"})


class ValidationTests(unittest.TestCase):
    def test_unknown_tool_reports_code(self):
        rep = run([call(0, "a", "nope", {"path": "/w/a"})])
        self.assertEqual(rep["results"][0]["code"], "UNKNOWN_TOOL")

    def test_approval_must_look_like_its_call(self):
        for events in (
            [call(0, "a", "write_file", {"path": "/w/a", "content": "x"}),
             approve(1, "T1", "missing")],
            [call(0, "a", "write_file", {"path": "/w/a", "content": "x"}),
             approve(1, "T1", "a", path_prefix=None, scope="path_prefix")],
            [call(0, "a", "write_file", {"path": "/w/out/a", "content": "x"}),
             approve(1, "T1", "a", scope="path_prefix", path_prefix="/elsewhere")],
            [call(0, "a", "write_file", {"path": "/w/a", "content": "x"}),
             approve(1, "T1", "a", parent="T0")],
        ):
            with self.assertRaises(GateError):
                run(events)


if __name__ == "__main__":
    unittest.main()

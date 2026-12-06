import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hitlgate import args_hash, evaluate_case  # noqa: E402

TOOLS = {
    "read_file": {"risk": "low", "path_arg": "path"},
    "write_file": {"risk": "high", "path_arg": "path"},
    "http_post": {"risk": "high", "url_arg": "url"},
}
POLICIES = [
    {"id": "deny-secrets", "tool": "*", "path_prefix": "/workspace/secrets", "action": "deny"},
    {"id": "internal", "tool": "http_post", "domain": "corp.example", "action": "allow"},
]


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


if __name__ == "__main__":
    unittest.main()

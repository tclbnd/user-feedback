"""Repeatable regression for the multi-person shared-drive editing incident.

The scenario replays two editors working on the same material while two
operators reorganise a shared directory.  It pins the RFC 4918 behaviour
implemented by ``webdavlock``:

* depth-infinity ancestor locks protect child resources (the exact gap that
  let two saves succeed in the field);
* exclusive locks reject untokenised writes with 423 and accept the owner
  token carried in ``If``;
* stale entity tags fail with 412 even when a lock also applies;
* compatible shared locks coexist and any holder token authorises a write;
* REFRESH extends a lock and expiry is honoured at the ``expires`` second;
* MOVE rewrites directory content and keeps the replay state consistent.

The same fixture is exercised through the repository CLI entry
(``webdavlock_check.py``), including a real subprocess invocation.
"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import webdavlock_check
from webdavlock import evaluate_case
from webdavlock.engine import STATUS, IfSyntaxError, parse_if

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "multiuser_webdavlock.json"
CHECK = ROOT / "webdavlock_check.py"

T1 = "urn:uuid:00000000-0000-4000-8000-000000000001"
T2 = "urn:uuid:00000000-0000-4000-8000-000000000002"
T3 = "urn:uuid:00000000-0000-4000-8000-000000000003"
T4 = "urn:uuid:00000000-0000-4000-8000-000000000004"

EXPECTED_STATUSES = [
    200, 423, 204, 412, 423, 204, 204,
    200, 200, 201, 204, 423, 412,
    200, 200, 423, 204,
]
EXPECTED_CODES = [STATUS[status] for status in EXPECTED_STATUSES]


def load_fixture_report():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return evaluate_case(payload)


class MultiUserScenarioTest(unittest.TestCase):
    """Full multi-user replay checked against the documented report shape."""

    def test_status_and_code_sequence(self):
        rep = load_fixture_report()
        self.assertTrue(rep["valid"])
        self.assertIsNone(rep["error"])
        statuses = [result["status"] for result in rep["results"]]
        self.assertEqual(statuses, EXPECTED_STATUSES)
        self.assertEqual([result["code"] for result in rep["results"]], EXPECTED_CODES)
        self.assertTrue(all(result["ok"] == (result["status"] < 400)
                            for result in rep["results"]))

    def test_token_issuance_refresh_and_expiry(self):
        rep = load_fixture_report()
        results = rep["results"]
        self.assertEqual(results[0]["token"], T1)
        self.assertEqual(results[0]["expires"], 120)
        self.assertEqual(results[7]["token"], T2)
        self.assertEqual(results[7]["expires"], 610)
        self.assertEqual(results[8]["token"], T3)
        self.assertEqual(results[8]["expires"], 611)
        self.assertEqual(results[13]["token"], T4)
        self.assertEqual(results[13]["expires"], 120)
        # REFRESH returns the same token with the extended expiry second.
        self.assertEqual(results[14]["op"], "REFRESH")
        self.assertEqual((results[14]["token"], results[14]["expires"]), (T4, 71))
        # Token/expires are only returned for successful LOCK/REFRESH.
        for index, result in enumerate(results):
            if result["op"] not in ("LOCK", "REFRESH"):
                self.assertIsNone(result["token"], f"op {index} leaked token")
                self.assertIsNone(result["expires"], f"op {index} leaked expires")

    def test_final_valid_locks_sorted_by_root_token(self):
        rep = load_fixture_report()
        locks = rep["locks"]
        self.assertEqual([lock["token"] for lock in locks], [T2, T3])
        self.assertEqual(
            [(lock["root"], lock["scope"], lock["depth"], lock["owner"], lock["expires"])
             for lock in locks],
            [("/team", "shared", "infinity", "carol", 610),
             ("/team", "shared", "infinity", "dave", 611)],
        )
        keys = [(lock["root"], lock["token"]) for lock in locks]
        self.assertEqual(keys, sorted(keys))
        # Unlocked T1 and expired T4 are not part of the final valid locks.
        tokens = [lock["token"] for lock in locks]
        self.assertNotIn(T1, tokens)
        self.assertNotIn(T4, tokens)

    def test_final_directory_content_is_consistent(self):
        rep = load_fixture_report()
        resources = {item["path"]: item["etag"] for item in rep["resources"]}
        # Alice and Bob serialised their edits through the lock/If gates.
        self.assertEqual(resources["/team/doc.md"], '"bob-v2"')
        # Carol's tokenised write lands; Eve's token-less etag-only write fails.
        self.assertEqual(resources["/team/notes.txt"], '"n2"')
        # Dave's authorised MOVE relocated the draft; the overwrite=false
        # attempt onto an existing destination was rejected and changed nothing.
        self.assertEqual(resources["/team/archive/draft.md"], '"draft1"')
        self.assertNotIn("/team/draft.md", resources)
        # The short exclusive lock expired at its expiry second, so the replay
        # clock allows the final write and records the new etag.
        self.assertEqual(resources["/scratch/tmp.txt"], '"t2"')
        # Root is implicit and omitted; resource paths are ascending.
        self.assertNotIn("/", resources)
        paths = [item["path"] for item in rep["resources"]]
        self.assertEqual(paths, sorted(paths))

    def test_incident_save_attempts_return_consistent_statuses(self):
        results = load_fixture_report()["results"]
        # Bob's bare save on Alice's exclusively locked file is LOCKED.
        self.assertEqual(results[1]["status"], 423)
        # Stale entity tag fails the If precondition.
        self.assertEqual(results[3]["status"], 412)
        # Fresh entity tag but no lock token is still LOCKED.
        self.assertEqual(results[4]["status"], 423)
        # An etag-only conditional cannot authorise a write under shared locks.
        self.assertEqual(results[11]["status"], 423)
        # MOVE with overwrite=false onto an existing destination is 412.
        self.assertEqual(results[12]["status"], 412)
        # While the refreshed exclusive lock is live, a bare PUT is LOCKED.
        self.assertEqual(results[15]["status"], 423)
        # At the expiry second the lock no longer blocks the write.
        self.assertEqual(results[16]["status"], 204)


class IncidentReproductionTest(unittest.TestCase):
    """Minimal case that reproduces the original double-save symptom."""

    def test_ancestor_infinity_lock_covers_child(self):
        case = {
            "name": "inline_two_editors",
            "resources": {"/shared": None, "/shared/report.docx": '"v1"'},
            "operations": [
                {"op": "LOCK", "path": "/shared", "owner": "alice",
                 "scope": "exclusive", "depth": "infinity", "timeout": 600, "now": 0},
                # The stub only looked up the exact request path, so this child
                # save used to succeed while Alice held the directory lock.
                {"op": "PUT", "path": "/shared/report.docx", "etag": '"bob"', "now": 1},
                {"op": "PUT", "path": "/shared/report.docx", "etag": '"alice"',
                 "if": "(<" + T1 + ">)", "now": 2},
                {"op": "PUT", "path": "/shared/report.docx", "etag": '"bob-late"',
                 "if": '(["v1"])', "now": 3},
            ],
        }
        rep = evaluate_case(case)
        self.assertEqual([r["status"] for r in rep["results"]], [200, 423, 204, 412])
        resources = {item["path"]: item["etag"] for item in rep["resources"]}
        self.assertEqual(resources["/shared/report.docx"], '"alice"')
        self.assertEqual(rep["locks"][0]["root"], "/shared")
        self.assertEqual(rep["locks"][0]["token"], T1)

    def test_segment_boundary_does_not_match_sibling_prefix(self):
        # /proj/b must not cover /proj/bc even though the strings share a prefix.
        case = {
            "name": "prefix_boundary",
            "resources": {
                "/proj": None,
                "/proj/b": None,
                "/proj/bc": None,
                "/proj/bc/y.md": '"y1"',
            },
            "operations": [
                {"op": "LOCK", "path": "/proj/b", "owner": "alice",
                 "depth": "infinity", "now": 0},
                {"op": "PUT", "path": "/proj/bc/y.md", "etag": '"y2"', "now": 1},
            ],
        }
        rep = evaluate_case(case)
        self.assertEqual([r["status"] for r in rep["results"]], [200, 204])
        resources = {item["path"]: item["etag"] for item in rep["resources"]}
        self.assertEqual(resources["/proj/bc/y.md"], '"y2"')


class IfParserTest(unittest.TestCase):
    def test_compound_tagged_and_negated_conditions(self):
        conditions = parse_if('</proj/b/x.md> (["x1"]) (<urn:uuid:abc>) (Not <DAV:no-lock>)')
        self.assertEqual(len(conditions), 3)
        self.assertEqual(conditions[0]["tag"], "/proj/b/x.md")
        self.assertEqual(conditions[0]["clauses"], [("etag", '"x1"')])
        self.assertIsNone(conditions[1]["tag"])
        self.assertEqual(conditions[1]["clauses"], [("lock", "urn:uuid:abc")])
        self.assertTrue(conditions[2]["negated"])
        self.assertEqual(conditions[2]["clauses"], [("lock", "DAV:no-lock")])

    def test_legacy_single_token_form(self):
        conditions = parse_if("(<urn:uuid:00000000-0000-4000-8000-000000000001>)")
        self.assertEqual(conditions, [
            {"tag": None, "negated": False,
             "clauses": [("lock", "urn:uuid:00000000-0000-4000-8000-000000000001")]},
        ])

    def test_malformed_if_raises(self):
        with self.assertRaises(IfSyntaxError):
            parse_if('(["x1"')


class CliEntryTest(unittest.TestCase):
    """The repository command line entry must deliver the same report."""

    def test_main_on_multiuser_fixture(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = webdavlock_check.main([str(FIXTURE)])
        self.assertEqual(rc, 0)
        reports = json.loads(output.getvalue())
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["file"], FIXTURE.name)
        self.assertEqual(report["name"], "multiuser_shared_drive")
        self.assertTrue(report["valid"])
        self.assertEqual([r["status"] for r in report["results"]], EXPECTED_STATUSES)
        self.assertEqual(len(report["locks"]), 2)
        self.assertTrue(report["resources"])

    def test_main_no_args_returns_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(webdavlock_check.main([]), 2)
        self.assertIn("usage", stderr.getvalue())

    def test_main_invalid_schema_returns_1_with_null_sections(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as handle:
            handle.write('{"name": "bad", "operations": []}')
            bad_path = handle.name
        try:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = webdavlock_check.main([bad_path])
            self.assertEqual(rc, 1)
            report = json.loads(output.getvalue())[0]
            self.assertFalse(report["valid"])
            self.assertEqual(report["results"], None)
            self.assertEqual(report["locks"], None)
            self.assertEqual(report["resources"], None)
        finally:
            Path(bad_path).unlink()

    def test_subprocess_documented_entry_point(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECK), str(FIXTURE)],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertEqual([r["status"] for r in reports[0]["results"]], EXPECTED_STATUSES)


if __name__ == "__main__":
    unittest.main()

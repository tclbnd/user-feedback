"""Offline contract tests for the documented CLI entry point.

These tests exercise the same entry support staff use to re-check a
partner request::

    python3 -B oauth1a_check.py <input.json> [...]
    python3 -B -m unittest discover -s tests

Everything runs locally with the Python standard library; no network
access is required.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import oauth1a_check  # noqa: E402

SCRIPT = ROOT / "oauth1a_check.py"
FIXTURES = ROOT / "fixtures"
STRICT = FIXTURES / "strict_oauth1a.json"
BASIC = FIXTURES / "basic_oauth1a.json"


class CliInProcessContractTest(unittest.TestCase):
    """Call main() directly and inspect the documented JSON report."""

    def test_no_arguments_prints_usage_and_returns_2(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = oauth1a_check.main([])
        self.assertEqual(rc, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("usage:", stderr.getvalue())
        self.assertIn("oauth1a_check.py", stderr.getvalue())

    def test_strict_fixture_report_matches_rfc_judgement(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = oauth1a_check.main([str(STRICT)])
        self.assertEqual(rc, 0, "all schema-valid inputs must exit 0 even when "
                                "individual verifications are rejected")
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["file"], "strict_oauth1a.json")
        self.assertEqual(report["name"], "strict_oauth1a")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        self.assertIsNotNone(report["results"])
        # Per README: authentication-level rejections stay in result rows.
        self.assertEqual(
            [row.get("error_code") for row in report["results"]],
            [None, None, None, "SIGNATURE_MISMATCH", None, "TIMESTAMP_EXPIRED"],
        )
        # The signed retry that the buggy nonce bookkeeping rejected as
        # NONCE_REUSED must now be accepted.
        self.assertTrue(report["results"][4]["ok"])
        self.assertEqual(report["results"][2]["signature"],
                         "0lCRj8ljSyavcrhKSq6WWfO8SZo=")

    def test_basic_fixture_keeps_replay_judgement(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = oauth1a_check.main([str(BASIC)])
        self.assertEqual(rc, 0)
        report = json.loads(stdout.getvalue())[0]
        self.assertEqual(report["results"][1]["signature"],
                         "MdpQcU8iPSUjWoN/UDMsK2sui9I=")
        self.assertTrue(report["results"][2]["ok"])
        self.assertEqual(report["results"][3]["error_code"], "NONCE_REUSED")

    def test_multiple_files_produce_one_report_each_and_exit_0(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = oauth1a_check.main([str(BASIC), str(STRICT)])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertEqual([r["name"] for r in reports],
                         ["basic_oauth1a", "strict_oauth1a"])
        for report in reports:
            self.assertEqual(set(report.keys()),
                             {"file", "name", "valid", "error", "results"})

    def test_invalid_json_missing_file_and_schema_errors_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "bad_json.json"
            bad_json.write_text("{this is not json", encoding="utf-8")

            missing = Path(tmp) / "does_not_exist.json"

            bad_url = Path(tmp) / "bad_url.json"
            bad_url.write_text(json.dumps({
                "name": "bad-url",
                "operations": [{"op": "base_string",
                                 "request": {"method": "GET", "url": "ftp://example.com/"}}],
            }), encoding="utf-8")

            unknown_op = Path(tmp) / "unknown_op.json"
            unknown_op.write_text(json.dumps({
                "name": "unknown-op",
                "operations": [{"op": "frobnicate",
                                "request": {"method": "GET", "url": "http://example.com/"}}],
            }), encoding="utf-8")

            top_level_list = Path(tmp) / "list.json"
            top_level_list.write_text("[]", encoding="utf-8")

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                rc = oauth1a_check.main([
                    str(bad_json), str(missing), str(bad_url),
                    str(unknown_op), str(top_level_list),
                ])
            self.assertEqual(rc, 1)
            reports = json.loads(stdout.getvalue())
            self.assertEqual(len(reports), 5)
            for report in reports:
                self.assertFalse(report["valid"])
                self.assertIsNone(report["results"])
                self.assertTrue(report["error"])
            # Unreadable payloads fall back to the file stem for the name.
            self.assertEqual(reports[0]["name"], "bad_json")
            self.assertEqual(reports[1]["name"], "does_not_exist")
            self.assertEqual(reports[2]["name"], "bad-url")
            self.assertIn("http or https", reports[2]["error"])
            self.assertIn("unknown op", reports[3]["error"])


class CliSubprocessEntryTest(unittest.TestCase):
    """Run the real script as support staff would, fully offline."""

    def _run(self, *args):
        env = dict(os.environ)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env=env,
            timeout=30,
        )

    def test_readme_command_on_strict_fixture(self):
        proc = self._run(str(STRICT))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["results"][4]["error_code"], None)
        self.assertTrue(reports[0]["results"][4]["ok"])

    def test_readme_command_without_arguments_exits_2(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_readme_command_on_broken_input_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.json"
            broken.write_text('{"name": "x", "operations": []}', encoding="utf-8")
            proc = self._run(str(broken))
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["results"])


if __name__ == "__main__":
    unittest.main()
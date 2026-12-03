"""End-to-end contract tests for ``fixtures/strict_cors.json`` and the CLI.

These tests pin the complete Fetch Standard CORS behaviour demanded by the
task: strict Origin normalization, credential safety, simple/preflight
arbitration and canonical Vary generation.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from corsgate import evaluate_case  # noqa: E402

FIXTURE = ROOT / "fixtures" / "strict_cors.json"
BASIC_FIXTURE = ROOT / "fixtures" / "basic_cors.json"


def load_report(path):
    case = json.loads(path.read_text(encoding="utf-8"))
    return evaluate_case(case, default_name=path.stem)


class StrictFixtureReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = load_report(FIXTURE)
        cls.results = cls.report["results"]

    def test_case_schema_valid(self):
        self.assertTrue(self.report["valid"], self.report["error"])
        self.assertEqual(self.report["name"], "strict_cors")
        self.assertEqual(len(self.results), 12)

    def test_00_uppercase_default_port_origin_normalized_and_same(self):
        r = self.results[0]
        self.assertEqual(r["op"], "parse_origin")
        self.assertTrue(r["valid"])
        self.assertFalse(r["is_null"])
        self.assertEqual(r["serialized"], "https://api.example.com")
        self.assertEqual(
            r["tuple"], {"scheme": "https", "host": "api.example.com", "port": None}
        )
        self.assertTrue(r["same_origin"])

    def test_01_trailing_slash_origin_rejected(self):
        r = self.results[1]
        self.assertEqual(r["op"], "parse_origin")
        self.assertFalse(r["valid"])
        self.assertFalse(r["is_null"])
        self.assertIsNone(r["serialized"])
        self.assertIsNone(r["tuple"])
        self.assertIsNone(r["same_origin"])

    def test_02_literal_null_vs_null_is_not_same_origin(self):
        r = self.results[2]
        self.assertTrue(r["valid"])
        self.assertTrue(r["is_null"])
        self.assertEqual(r["serialized"], "null")
        self.assertIsNone(r["tuple"])
        self.assertFalse(r["same_origin"])

    def test_03_credentials_mixed_wildcard_untrusted_rejected(self):
        r = self.results[3]
        self.assertEqual(r["kind"], "cors_simple")
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "credentials_wildcard_forbidden")
        self.assertEqual(r["origin"], "https://untrusted.example.com")
        self.assertEqual(r["headers"], {"Vary": "Origin"})
        self.assertEqual(r["vary"], ["Origin"])

    def test_04_credentials_mixed_wildcard_trusted_precise_echo(self):
        r = self.results[4]
        self.assertEqual(r["kind"], "cors_simple")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Origin"], "https://trusted.example.com"
        )
        self.assertNotEqual(
            r["headers"]["Access-Control-Allow-Origin"], "*"
        )
        self.assertEqual(r["headers"]["Access-Control-Allow-Credentials"], "true")
        # Wildcard in Expose-Headers is stripped; concrete token normalized.
        self.assertEqual(
            r["headers"]["Access-Control-Expose-Headers"], "x-trace-id"
        )
        self.assertEqual(r["headers"]["Vary"], "Origin")
        self.assertEqual(r["vary"], ["Origin"])

    def test_05_credentials_null_origin_forbidden_even_if_listed(self):
        r = self.results[5]
        self.assertEqual(r["kind"], "cors_simple")
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "credentials_null_origin_forbidden")
        self.assertEqual(r["origin"], "null")
        self.assertNotIn("Access-Control-Allow-Origin", r["headers"])
        self.assertNotIn("Access-Control-Allow-Credentials", r["headers"])

    def test_06_text_plain_post_is_simple_wildcard(self):
        r = self.results[6]
        self.assertEqual(r["kind"], "cors_simple")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["headers"], {"Access-Control-Allow-Origin": "*"})
        self.assertEqual(r["vary"], [])

    def test_07_json_post_is_actual_not_simple(self):
        r = self.results[7]
        self.assertEqual(r["kind"], "cors_actual")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "*")

    def test_08_options_without_acrm_is_actual_reflection(self):
        r = self.results[8]
        self.assertEqual(r["kind"], "cors_actual")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Origin"], "https://web.example.com"
        )
        self.assertNotIn("Access-Control-Allow-Methods", r["headers"])
        self.assertNotIn("Access-Control-Allow-Headers", r["headers"])
        self.assertEqual(r["vary"], ["Origin"])

    def test_09_preflight_authorization_not_wildcard_exempt(self):
        r = self.results[9]
        self.assertEqual(r["kind"], "cors_preflight")
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "header_not_allowed")
        self.assertEqual(r["origin"], "https://web.example.com")
        self.assertEqual(
            r["vary"],
            ["Access-Control-Request-Method", "Access-Control-Request-Headers"],
        )
        self.assertEqual(
            r["headers"]["Vary"],
            "Access-Control-Request-Method, Access-Control-Request-Headers",
        )

    def test_10_strict_preflight_clamp_and_vary_merge(self):
        r = self.results[10]
        self.assertEqual(r["kind"], "cors_preflight")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 204)
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Origin"], "https://web.example.com"
        )
        self.assertEqual(r["headers"]["Access-Control-Allow-Methods"], "PATCH")
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Headers"], "content-type, x-api-key"
        )
        self.assertEqual(r["headers"]["Access-Control-Max-Age"], "7200")
        self.assertEqual(
            r["vary"],
            [
                "Origin",
                "Access-Control-Request-Method",
                "Access-Control-Request-Headers",
                "Accept-Encoding",
            ],
        )
        self.assertEqual(
            r["headers"]["Vary"],
            "Origin, Access-Control-Request-Method, "
            "Access-Control-Request-Headers, Accept-Encoding",
        )

    def test_11_credentials_expose_wildcard_is_masked(self):
        r = self.results[11]
        self.assertEqual(r["kind"], "cors_simple")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Origin"], "https://web.example.com"
        )
        self.assertEqual(r["headers"]["Access-Control-Allow-Credentials"], "true")
        self.assertNotIn("Access-Control-Expose-Headers", r["headers"])
        self.assertEqual(r["headers"]["Vary"], "Origin")


class BasicFixtureRegressionTest(unittest.TestCase):
    def test_basic_fixture_report(self):
        report = load_report(BASIC_FIXTURE)
        self.assertTrue(report["valid"], report["error"])
        results = report["results"]
        self.assertTrue(results[0]["valid"])
        self.assertTrue(results[0]["same_origin"])
        self.assertEqual(results[1]["kind"], "same_origin")
        self.assertEqual(results[1]["headers"], {})
        self.assertEqual(results[2]["kind"], "cors_simple")
        self.assertEqual(
            results[2]["headers"]["Access-Control-Allow-Origin"],
            "https://app.example.com",
        )
        self.assertEqual(
            results[2]["headers"]["Access-Control-Expose-Headers"], "x-request-id"
        )
        pf = results[3]
        self.assertEqual(pf["kind"], "cors_preflight")
        self.assertTrue(pf["allowed"])
        self.assertEqual(pf["status"], 204)
        self.assertEqual(
            pf["vary"],
            ["Origin", "Access-Control-Request-Method", "Access-Control-Request-Headers"],
        )
        self.assertEqual(pf["headers"]["Access-Control-Max-Age"], "600")


class CliEntryPointTest(unittest.TestCase):
    def _run_cli(self, *paths):
        import cors_check

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cors_check.main([str(p) for p in paths])
        return code, json.loads(buf.getvalue())

    def test_strict_cli_exits_zero_and_emits_reports(self):
        code, reports = self._run_cli(FIXTURE)
        self.assertEqual(code, 0)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["name"], "strict_cors")
        self.assertEqual(len(reports[0]["results"]), 12)

    def test_basic_and_strict_cli_together(self):
        code, reports = self._run_cli(BASIC_FIXTURE, FIXTURE)
        self.assertEqual(code, 0)
        self.assertEqual([r["name"] for r in reports], ["basic_cors", "strict_cors"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_arguments_returns_2(self):
        import cors_check

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code = cors_check.main([])
        self.assertEqual(code, 2)

    def test_invalid_case_file_yields_exit_one(self):
        bad = ROOT / "tests" / "_tmp_bad_case.json"
        bad.write_text(
            json.dumps({"name": "bad", "operations": [{"op": "nope"}]}),
            encoding="utf-8",
        )
        try:
            code, reports = self._run_cli(bad)
            self.assertEqual(code, 1)
            self.assertFalse(reports[0]["valid"])
            self.assertIn("unsupported", reports[0]["error"])
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

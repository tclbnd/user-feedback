"""End-to-end tests for evaluate_case and the bcp47_check CLI."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from bcp47x import evaluate_case
from bcp47_check import main


class EvaluateCaseTest(unittest.TestCase):
    def test_parse_invalid_tag_is_still_valid_case(self):
        case = {"name": "n", "operations": [{"op": "parse", "tag": "bad tag"}]}
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertFalse(report["results"][0]["valid_tag"])
        self.assertIsNotNone(report["results"][0]["error"])

    def test_default_name_used(self):
        report = evaluate_case({"operations": []}, default_name="stem")
        self.assertEqual(report["name"], "stem")

    def test_case_not_object(self):
        report = evaluate_case(["nope"])
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])

    def test_operations_not_list(self):
        report = evaluate_case({"operations": {}})
        self.assertFalse(report["valid"])

    def test_unknown_op(self):
        report = evaluate_case(
            {"operations": [{"op": "frobnicate"}]}
        )
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])

    def test_tag_not_string_is_schema_error(self):
        report = evaluate_case(
            {"operations": [{"op": "parse", "tag": 42}]}
        )
        self.assertFalse(report["valid"])

    def test_invalid_range_is_schema_error(self):
        report = evaluate_case(
            {
                "operations": [
                    {
                        "op": "basic_filter",
                        "ranges": ["en_"],
                        "tags": ["en-US"],
                    }
                ]
            }
        )
        self.assertFalse(report["valid"])

    def test_invalid_tag_in_filter_is_schema_error(self):
        report = evaluate_case(
            {
                "operations": [
                    {
                        "op": "extended_filter",
                        "ranges": ["en"],
                        "tags": ["not a tag"],
                    }
                ]
            }
        )
        self.assertFalse(report["valid"])

    def test_invalid_default_is_schema_error(self):
        report = evaluate_case(
            {
                "operations": [
                    {
                        "op": "lookup",
                        "ranges": ["en"],
                        "tags": ["en"],
                        "default": "bad tag",
                    }
                ]
            }
        )
        self.assertFalse(report["valid"])

    def test_null_default_is_allowed(self):
        report = evaluate_case(
            {
                "operations": [
                    {
                        "op": "lookup",
                        "ranges": ["fr"],
                        "tags": ["en"],
                        "default": None,
                    }
                ]
            }
        )
        self.assertTrue(report["valid"])
        self.assertTrue(report["results"][0]["used_default"])

    def test_lookup_full_flow(self):
        report = evaluate_case(
            {
                "name": "strict",
                "operations": [
                    {
                        "op": "lookup",
                        "ranges": ["*", "zh-Hant-CN-x-private1-private2"],
                        "tags": [
                            "en-US",
                            "zh-Hant",
                            "zh-Hant-CN-x-other",
                        ],
                        "default": "en-US",
                    }
                ],
            }
        )
        self.assertTrue(report["valid"])
        result = report["results"][0]
        self.assertEqual(result["matched"], "zh-Hant")
        self.assertFalse(result["used_default"])
        self.assertEqual(result["tried"][0], "*")


class CliTest(unittest.TestCase):
    def _run(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_no_args_returns_2(self):
        code, _, err = self._run([])
        self.assertEqual(code, 2)
        self.assertIn("Usage", err)

    def test_valid_fixtures_return_0(self):
        code, out, _ = self._run(
            [
                "fixtures/basic_bcp47.json",
                "fixtures/strict_bcp47.json",
            ]
        )
        self.assertEqual(code, 0)
        reports = json.loads(out)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(report["valid"] for report in reports))

    def test_missing_file_returns_1(self):
        code, out, _ = self._run(["fixtures/does_not_exist.json"])
        self.assertEqual(code, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertIn("invalid JSON", report["error"])

    def test_schema_invalid_fixture_returns_1(self):
        import os
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "name": "broken",
                        "operations": [
                            {
                                "op": "basic_filter",
                                "ranges": ["en_"],
                                "tags": ["en-US"],
                            }
                        ],
                    },
                    handle,
                )
            code, out, _ = self._run([path])
            self.assertEqual(code, 1)
            report = json.loads(out)[0]
            self.assertFalse(report["valid"])
            self.assertEqual(
                report,
                {
                    "name": "broken",
                    "valid": False,
                    "error": report["error"],
                    "results": [],
                },
            )
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()

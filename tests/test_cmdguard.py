import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cmdguard import audit_command, evaluate_case  # noqa: E402


class BasicCmdGuardTest(unittest.TestCase):
    def test_allow_simple_cat(self):
        pol = {"workspace_root": "/workspace", "commands": {"cat": {}}}
        res = audit_command(pol, "cat src/app.py")
        self.assertEqual(res["decision"], "allow")
        self.assertEqual(res["resolved_paths"], ["/workspace/src/app.py"])

    def test_deny_unknown_cmd(self):
        pol = {"workspace_root": "/workspace", "commands": {"cat": {}}}
        res = audit_command(pol, "curl https://example.com")
        self.assertEqual(res["decision"], "deny")
        self.assertIn("COMMAND_NOT_ALLOWED", res["reasons"])


class StrictFixtureContractTest(unittest.TestCase):
    """Regression for the acceptance command:
    ``python3 -B cmdguard_check.py fixtures/strict_cmdguard.json``.
    """

    @classmethod
    def setUpClass(cls):
        path = os.path.join(ROOT, "fixtures", "strict_cmdguard.json")
        with open(path, encoding="utf-8") as handle:
            cls.case = json.load(handle)
        cls.report = evaluate_case(cls.case, default_name="strict_cmdguard")

    def test_case_schema_is_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_cmdguard")
        self.assertEqual(len(self.report["results"]), 5)

    def test_each_fixture_case_has_expected_tier_and_code(self):
        audits = self.report["results"]
        expectations = [
            ("allow", []),
            ("deny", ["PATH_ESCAPE"]),
            ("require_approval", ["APPROVAL_REQUIRED_FLAG"]),
            ("deny", ["DISALLOWED_ENV_VAR"]),
            ("deny", ["CHAIN_OPERATOR_FORBIDDEN"]),
        ]
        self.assertEqual(len(audits), len(expectations))
        for index, (expected_decision, codes) in enumerate(expectations):
            result = audits[index]
            self.assertEqual(
                result["decision"], expected_decision,
                "case %d: %r" % (index, result),
            )
            for code in codes:
                self.assertIn(
                    code, result["reasons"],
                    "case %d reasons=%r" % (index, result["reasons"]),
                )

    def test_quoted_nested_metachars_are_literal_and_env_symlink_resolve(self):
        result = self.report["results"][0]
        self.assertEqual(
            result["argv"],
            ["grep", "a|b$(id)", "link_in/app.py"],
        )
        self.assertEqual(result["resolved_paths"], ["/workspace/src/app.py"])
        self.assertEqual(result["reasons"], [])

    def test_absolute_symlink_escape_resolves_to_target(self):
        result = self.report["results"][1]
        self.assertEqual(result["argv"], ["cat", "link_out/passwd"])
        self.assertEqual(result["resolved_paths"], ["/etc/passwd"])

    def test_grouped_short_flags_trigger_approval(self):
        result = self.report["results"][2]
        self.assertEqual(result["argv"], ["rm", "-rf", "build/cache"])
        self.assertEqual(result["resolved_paths"], ["/workspace/build/cache"])

    def test_disallowed_env_in_double_quotes(self):
        result = self.report["results"][3]
        self.assertIn("DISALLOWED_ENV_VAR", result["reasons"])

    def test_pipe_chain_blocked(self):
        result = self.report["results"][4]
        self.assertIn("CHAIN_OPERATOR_FORBIDDEN", result["reasons"])


if __name__ == "__main__":
    unittest.main()

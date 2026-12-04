"""Tests for case/policy schema validation and the cmdguard_check CLI."""
import contextlib
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cmdguard_check  # noqa: E402
from cmdguard import evaluate_case  # noqa: E402

FIXTURES = os.path.join(ROOT, "fixtures")


def base_policy():
    return {"workspace_root": "/workspace", "commands": {"cat": {}}}


def audit_op(**overrides):
    op = {"op": "audit", "policy": base_policy(), "command": "cat a"}
    op.update(overrides)
    return op


def case_with(operations):
    return {"name": "case-under-test", "operations": operations}


class SchemaViolationTest(unittest.TestCase):
    def assertInvalid(self, case, fragment=None):
        report = evaluate_case(case, default_name="fallback-name")
        self.assertFalse(report["valid"], "expected invalid for %r" % (case,))
        self.assertEqual(report["results"], [])
        self.assertTrue(report["error"])
        if fragment is not None:
            self.assertIn(fragment, report["error"], report["error"])
        return report

    def test_non_dict_case(self):
        self.assertInvalid(["not", "an", "object"])
        self.assertInvalid("a string case")
        self.assertInvalid(42)
        self.assertInvalid(None)

    def test_operations_must_be_list(self):
        self.assertInvalid({"operations": {}})
        self.assertInvalid({"operations": "audit"})
        self.assertInvalid({"operations": 3})

    def test_operation_must_be_object(self):
        self.assertInvalid({"operations": ["nope"]})

    def test_unknown_and_missing_op(self):
        self.assertInvalid(case_with([{"op": "frobnicate", "policy": base_policy()}]))
        self.assertInvalid(case_with([{"policy": base_policy(), "command": "x"}]))
        self.assertInvalid(case_with([{"op": None, "policy": base_policy()}]))

    def test_policy_must_be_object(self):
        self.assertInvalid(case_with([audit_op(policy=["cat"])]))
        self.assertInvalid(case_with([audit_op(policy={})]))

    def test_workspace_root_required_absolute(self):
        op = {"op": "audit", "command": "cat a",
              "policy": {"commands": {"cat": {}}}}
        self.assertInvalid(case_with([op]), "workspace_root")

        op = {"op": "audit", "command": "cat a",
              "policy": {"workspace_root": "workspace", "commands": {"cat": {}}}}
        self.assertInvalid(case_with([op]), "absolute")

        op = {"op": "audit", "command": "cat a",
              "policy": {"workspace_root": 42, "commands": {"cat": {}}}}
        self.assertInvalid(case_with([op]))

    def test_commands_must_be_dict(self):
        policy = {"workspace_root": "/workspace", "commands": ["cat"]}
        self.assertInvalid(case_with([audit_op(policy=policy)]), "commands")

    def test_command_rule_name_with_slash_rejected(self):
        policy = {
            "workspace_root": "/workspace",
            "commands": {"/bin/cat": {}, "./cat": {}},
        }
        self.assertInvalid(case_with([audit_op(policy=policy)]), "'/bin/cat'")

    def test_rule_must_be_object(self):
        policy = {"workspace_root": "/workspace", "commands": {"cat": "deny?"}}
        self.assertInvalid(case_with([audit_op(policy=policy)]))

    def test_bool_rejected_for_int_fields(self):
        for field, value in [
            ("max_args", True),
            ("max_args", False),
            ("path_arg_start", True),
        ]:
            policy = {
                "workspace_root": "/workspace",
                "commands": {"cat": {field: value}},
            }
            self.assertInvalid(case_with([audit_op(policy=policy)]), field)

    def test_negative_int_fields_rejected(self):
        for field, value in [("max_args", -1), ("path_arg_start", -2)]:
            policy = {
                "workspace_root": "/workspace",
                "commands": {"cat": {field: value}},
            }
            self.assertInvalid(case_with([audit_op(policy=policy)]), field)

    def test_non_integer_int_fields_rejected(self):
        policy = {
            "workspace_root": "/workspace",
            "commands": {"cat": {"max_args": 1.5, "path_arg_start": "1"}},
        }
        self.assertInvalid(case_with([audit_op(policy=policy)]))

    def test_null_int_fields_allowed(self):
        policy = {
            "workspace_root": "/workspace",
            "commands": {"cat": {"max_args": None, "path_arg_start": None}},
        }
        report = evaluate_case(case_with([audit_op(policy=policy)]))
        self.assertTrue(report["valid"], report.get("error"))

    def test_flag_lists_must_be_string_lists(self):
        policy = {
            "workspace_root": "/workspace",
            "commands": {"rm": {"approval_flags": ["-r", 3]}},
        }
        self.assertInvalid(case_with([audit_op(policy=policy)]), "approval_flags")

    def test_allowed_env_keys_must_be_string_list(self):
        policy = {
            "workspace_root": "/workspace",
            "allowed_env_keys": ["OK", 7],
            "commands": {"cat": {}},
        }
        self.assertInvalid(case_with([audit_op(policy=policy)]))

    def test_symlinks_must_be_string_map(self):
        policy = {
            "workspace_root": "/workspace",
            "symlinks": {"/workspace/link": 5},
            "commands": {"cat": {}},
        }
        self.assertInvalid(case_with([audit_op(policy=policy)]), "symlinks")

    def test_command_must_be_string(self):
        self.assertInvalid(case_with([audit_op(command=123)]), "command")
        self.assertInvalid(case_with([audit_op(command=None)]), "command")
        op = {"op": "audit", "policy": base_policy()}  # no command key
        self.assertInvalid(case_with([op]), "command")

    def test_cwd_must_be_absolute_and_inside_root(self):
        for cwd in ["/etc", "/workspace2/inside", "relative/dir", 7]:
            with self.subTest(cwd=cwd):
                self.assertInvalid(
                    case_with([audit_op(cwd=cwd)]),
                    "cwd",
                )

    def test_cwd_inside_root_accepted(self):
        for cwd in ["/workspace", "/workspace/sub", "/workspace/link_in"]:
            report = evaluate_case(case_with([audit_op(cwd=cwd)]))
            self.assertTrue(report["valid"], report.get("error"))

    def test_env_must_be_string_string_map(self):
        self.assertInvalid(case_with([audit_op(env={"KEY": 1})]), "env")
        self.assertInvalid(case_with([audit_op(env={1: "value"})]), "env")
        self.assertInvalid(case_with([audit_op(env=["not", "a", "dict"])]), "env")

    def test_batch_schema(self):
        batch = {"op": "audit_batch", "policy": base_policy(), "commands": []}
        self.assertTrue(evaluate_case(case_with([batch]))["valid"])

        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": {}}]),
            "commands",
        )
        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": ["not-an-object"]}]),
        )
        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": [{"command": "cat a"}]}]),
            "id",
        )
        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": [{"id": "x"}]}]),
            "command",
        )
        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": [{"id": "x", "command": "cat a",
                                      "cwd": "/etc"}]}]),
            "cwd",
        )
        self.assertInvalid(
            case_with([{"op": "audit_batch", "policy": base_policy(),
                        "commands": [{"id": "x", "command": "cat a",
                                      "env": {"K": 9}}]}]),
            "env",
        )

    def test_valid_case_uses_given_name(self):
        report = evaluate_case(
            {"name": "my-case", "operations": [audit_op()]},
            default_name="default",
        )
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual(report["name"], "my-case")
        self.assertIsNone(report["error"])

    def test_missing_name_falls_back_to_default(self):
        report = evaluate_case({"operations": []}, default_name="file-stem")
        self.assertTrue(report["valid"])
        self.assertEqual(report["name"], "file-stem")


class CliEntryPointTest(unittest.TestCase):
    def _run_cli(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cmdguard_check.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_no_arguments_returns_2(self):
        code, stdout, stderr = self._run_cli([])
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn("Usage", stderr)

    def test_basic_fixture_exit_0_contract(self):
        code, output, _ = self._run_cli([os.path.join(FIXTURES, "basic_cmdguard.json")])
        self.assertEqual(code, 0)
        reports = json.loads(output)
        self.assertIsInstance(reports, list)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["name"], "basic_cmdguard")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        self.assertEqual(report["results"][0], {
            "op": "audit",
            "decision": "allow",
            "command": "cat",
            "argv": ["cat", "src/app.py"],
            "resolved_paths": ["/workspace/src/app.py"],
            "reasons": [],
        })

    def test_strict_fixture_exit_0(self):
        code, output, _ = self._run_cli([os.path.join(FIXTURES, "strict_cmdguard.json")])
        self.assertEqual(code, 0)
        reports = json.loads(output)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 5)

    def test_multiple_files_preserve_argument_order(self):
        basic = os.path.join(FIXTURES, "basic_cmdguard.json")
        strict = os.path.join(FIXTURES, "strict_cmdguard.json")
        code, output, _ = self._run_cli([strict, basic])
        self.assertEqual(code, 0)
        reports = json.loads(output)
        self.assertEqual([r["name"] for r in reports],
                         ["strict_cmdguard", "basic_cmdguard"])

    def test_invalid_json_file_exit_1(self):
        path = os.path.join(ROOT, "tests", "_tmp_invalid_json.json")
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{this is not json")
            code, output, _ = self._run_cli([path])
            self.assertEqual(code, 1)
            report = json.loads(output)[0]
            self.assertEqual(report["name"], "_tmp_invalid_json")
            self.assertFalse(report["valid"])
            self.assertIn("invalid JSON", report["error"])
            self.assertEqual(report["results"], [])
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_invalid_schema_file_exit_1(self):
        path = os.path.join(ROOT, "tests", "_tmp_bad_schema.json")
        try:
            payload = {
                "name": "bad-schema-case",
                "operations": [{
                    "op": "audit",
                    "command": "cat a",
                    "policy": {"workspace_root": "relative/root", "commands": {}},
                }],
            }
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            code, output, _ = self._run_cli([path])
            self.assertEqual(code, 1)
            report = json.loads(output)[0]
            self.assertEqual(report["name"], "bad-schema-case")
            self.assertFalse(report["valid"])
            self.assertEqual(report["results"], [])
        finally:
            if os.path.exists(path):
                os.remove(path)


if __name__ == "__main__":
    unittest.main()

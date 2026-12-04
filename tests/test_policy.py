"""Tests for the tiered approval / adjudication engine."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cmdguard import audit_command, evaluate_case  # noqa: E402


def make_policy(commands, **extra):
    policy = {"workspace_root": "/workspace", "commands": commands}
    policy.update(extra)
    return policy


class CommandGateTest(unittest.TestCase):
    def test_allowed_bare_command(self):
        result = audit_command(make_policy({"cat": {}}), "cat src/app.py")
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["command"], "cat")
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["resolved_paths"], ["/workspace/src/app.py"])

    def test_unknown_command_denied(self):
        result = audit_command(make_policy({"cat": {}}), "curl https://example.com")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("COMMAND_NOT_ALLOWED", result["reasons"])
        self.assertEqual(result["resolved_paths"], [])

    def test_bare_name_only_absolute_and_relative_paths_denied(self):
        policy = make_policy({"cat": {}})
        for command in ["/bin/cat x", "./cat x", "../cat x", "usr/bin/cat x"]:
            with self.subTest(command=command):
                result = audit_command(policy, command)
                self.assertEqual(result["decision"], "deny", command)
                self.assertIn("COMMAND_NOT_ALLOWED", result["reasons"], command)

    def test_empty_command(self):
        policy = make_policy({"cat": {}})
        for command in ["", "   ", "\t\t"]:
            with self.subTest(command=repr(command)):
                result = audit_command(policy, command)
                self.assertEqual(result["decision"], "deny")
                self.assertEqual(result["reasons"], ["EMPTY_COMMAND"])
                self.assertEqual(result["argv"], [])

    def test_lexical_injection_denies_even_for_allowed_command(self):
        result = audit_command(make_policy({"cat": {}}), "cat a.txt | sh")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("CHAIN_OPERATOR_FORBIDDEN", result["reasons"])


class FlagEvaluationTest(unittest.TestCase):
    def test_blocked_flag_immediate_deny(self):
        policy = make_policy({"grep": {"blocked_flags": ["-P"]}})
        result = audit_command(policy, "grep -P pattern file")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("BLOCKED_FLAG", result["reasons"])

    def test_blocked_flag_inside_grouped_cluster(self):
        policy = make_policy({"grep": {"blocked_flags": ["-P"]}})
        result = audit_command(policy, "grep -lP pattern file")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("BLOCKED_FLAG", result["reasons"])

    def test_approval_flag_escalates(self):
        policy = make_policy({"rm": {"approval_flags": ["-r"]}})
        result = audit_command(policy, "rm -r build")
        self.assertEqual(result["decision"], "require_approval")
        self.assertEqual(result["reasons"], ["APPROVAL_REQUIRED_FLAG"])

    def test_grouped_short_flags_expand_for_matching(self):
        policy = make_policy({"rm": {"approval_flags": ["-r", "-f"]}})
        result = audit_command(policy, "rm -rf build/cache")
        self.assertEqual(result["decision"], "require_approval")
        self.assertIn("APPROVAL_REQUIRED_FLAG", result["reasons"])
        # Reported argv stays the lexical token vector.
        self.assertEqual(result["argv"], ["rm", "-rf", "build/cache"])

    def test_grouped_cluster_without_registered_flags_allows(self):
        policy = make_policy({"ls": {}})
        result = audit_command(policy, "ls -la /workspace")
        # ls has no path_arg_start override? default 0 -> "/workspace" is a
        # positional path inside root; flags -l -a unknown to policy.
        self.assertEqual(result["decision"], "allow")

    def test_blocked_and_approval_together_deny_with_sorted_codes(self):
        policy = make_policy({
            "rm": {
                "blocked_flags": ["--no-preserve-root"],
                "approval_flags": ["-r"],
            }
        })
        result = audit_command(policy, "rm -r --no-preserve-root build")
        self.assertEqual(result["decision"], "deny")
        self.assertEqual(
            result["reasons"],
            ["APPROVAL_REQUIRED_FLAG", "BLOCKED_FLAG"],
        )

    def test_long_equals_flag_split_for_blocked_match(self):
        policy = make_policy({"rm": {"blocked_flags": ["--no-preserve-root"]}})
        result = audit_command(policy, "rm --no-preserve-root=true build")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("BLOCKED_FLAG", result["reasons"])

    def test_double_dash_neutralizes_flags(self):
        policy = make_policy({"rm": {"approval_flags": ["-r", "-f"]}})
        result = audit_command(policy, "rm -- -rf")
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["resolved_paths"], ["/workspace/-rf"])

    def test_max_args_boundary(self):
        policy = make_policy({"cat": {"max_args": 2}})
        self.assertEqual(
            audit_command(policy, "cat a b")["decision"], "allow"
        )
        result = audit_command(policy, "cat a b c")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("TOO_MANY_ARGS", result["reasons"])

    def test_max_args_null_disables_limit(self):
        policy = make_policy({"cat": {"max_args": None}})
        result = audit_command(policy, "cat a b c d e")
        self.assertEqual(result["decision"], "allow")


class PathArgumentAuditTest(unittest.TestCase):
    def test_path_arg_start_excludes_pattern(self):
        policy = make_policy({"grep": {"path_arg_start": 1}})
        # Sole positional is the pattern: even an absolute-looking pattern is
        # not audited as a path.
        result = audit_command(policy, "grep /etc/passwd")
        self.assertEqual(result["decision"], "allow", result)
        self.assertEqual(result["resolved_paths"], [])

        escaped = audit_command(policy, "grep root /etc/passwd")
        self.assertEqual(escaped["decision"], "deny")
        self.assertIn("PATH_ESCAPE", escaped["reasons"])
        self.assertEqual(escaped["resolved_paths"], ["/etc/passwd"])

    def test_path_check_disabled_when_path_arg_start_none(self):
        policy = make_policy({"cat": {"path_arg_start": None}})
        result = audit_command(policy, "cat /etc/passwd")
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["resolved_paths"], [])

    def test_path_flag_long_equals_value_audited(self):
        policy = make_policy({"tool": {"path_flags": ["--config"]}})
        result = audit_command(policy, "tool --config=/etc/hosts")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("PATH_ESCAPE", result["reasons"])
        self.assertEqual(result["resolved_paths"], ["/etc/hosts"])

        ok = audit_command(policy, "tool --config /workspace/c.yaml")
        self.assertEqual(ok["decision"], "allow")
        self.assertEqual(ok["resolved_paths"], ["/workspace/c.yaml"])

    def test_path_flag_short_separate_value(self):
        policy = make_policy({"tool": {"path_flags": ["-o"]}})
        result = audit_command(policy, "tool -o /etc/out x")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("PATH_ESCAPE", result["reasons"])
        # Flag value first, then the default-indexed positional x.
        self.assertEqual(result["resolved_paths"], ["/etc/out", "/workspace/x"])

    def test_path_flag_short_attached_value(self):
        policy = make_policy({"tool": {"path_flags": ["-o"]}})
        result = audit_command(policy, "tool -o/tmp/out")
        self.assertEqual(result["decision"], "deny")
        self.assertEqual(result["resolved_paths"], ["/tmp/out"])
        self.assertIn("PATH_ESCAPE", result["reasons"])

    def test_cwd_is_joined_for_relative_paths(self):
        policy = make_policy({"cat": {}})
        result = audit_command(policy, "cat app.py", cwd="/workspace/sub")
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["resolved_paths"], ["/workspace/sub/app.py"])

    def test_symlink_escape_through_audit(self):
        policy = make_policy(
            {"cat": {}},
            symlinks={"/workspace/link_out": "/etc", "/workspace/link_in": "src"},
            allowed_env_keys=["D"],
        )
        bad = audit_command(policy, "cat link_out/passwd")
        self.assertEqual(bad["decision"], "deny")
        self.assertEqual(bad["resolved_paths"], ["/etc/passwd"])

        good = audit_command(
            policy, 'cat "$D/app.py"', env={"D": "link_in"}
        )
        self.assertEqual(good["decision"], "allow", good)
        self.assertEqual(good["resolved_paths"], ["/workspace/src/app.py"])


class DecisionPriorityTest(unittest.TestCase):
    def test_any_deny_code_overrides_approval(self):
        policy = make_policy({
            "rm": {
                "approval_flags": ["-r"],
                "blocked_flags": ["--no-preserve-root"],
            }
        })
        result = audit_command(
            policy, "rm -r --no-preserve-root build"
        )
        self.assertEqual(result["decision"], "deny")

    def test_approval_with_escaping_path_is_deny(self):
        policy = make_policy({"rm": {"approval_flags": ["-r"]}})
        result = audit_command(policy, "rm -r /etc")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("APPROVAL_REQUIRED_FLAG", result["reasons"])
        self.assertIn("PATH_ESCAPE", result["reasons"])

    def test_reasons_are_sorted_and_deduplicated(self):
        policy = make_policy({
            "rm": {
                "approval_flags": ["-r", "-f"],
                "blocked_flags": ["-P"],
            }
        })
        result = audit_command(policy, "rm -rf -P a")
        self.assertEqual(result["reasons"], sorted(result["reasons"]))
        self.assertEqual(len(result["reasons"]), len(set(result["reasons"])))


class AuditBatchTest(unittest.TestCase):
    def test_batch_items_ids_and_summary(self):
        case = {
            "name": "batch-demo",
            "operations": [
                {
                    "op": "audit_batch",
                    "policy": make_policy(
                        {"cat": {}, "rm": {"approval_flags": ["-r"]}}
                    ),
                    "commands": [
                        {"id": "c1", "command": "cat a"},
                        {"id": "c2", "command": "rm -r b"},
                        {"id": "c3", "command": "curl https://example.com"},
                    ],
                }
            ],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        batch = report["results"][0]
        self.assertEqual(batch["op"], "audit_batch")
        self.assertEqual(
            [item["id"] for item in batch["results"]], ["c1", "c2", "c3"]
        )
        self.assertEqual(
            batch["summary"],
            {"total": 3, "allow": 1, "require_approval": 1, "deny": 1},
        )
        self.assertEqual(batch["results"][1]["decision"], "require_approval")
        self.assertEqual(batch["results"][2]["decision"], "deny")

    def test_batch_item_level_cwd_and_env(self):
        policy = make_policy({"cat": {}}, allowed_env_keys=["D"])
        case = {
            "operations": [
                {
                    "op": "audit_batch",
                    "policy": policy,
                    "commands": [
                        {"id": "a", "command": "cat $D/f",
                         "cwd": "/workspace/sub", "env": {"D": "dir"}},
                    ],
                }
            ]
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        item = report["results"][0]["results"][0]
        self.assertEqual(item["decision"], "allow")
        self.assertEqual(item["resolved_paths"], ["/workspace/sub/dir/f"])


if __name__ == "__main__":
    unittest.main()

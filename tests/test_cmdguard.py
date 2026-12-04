import unittest
from cmdguard import audit_command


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


if __name__ == "__main__":
    unittest.main()

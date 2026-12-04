import unittest

from dockerfile import audit_dockerfile, parse_dockerfile


class TestDockerfileBasic(unittest.TestCase):
    def test_basic_parse_and_clean_audit(self):
        df = 'FROM python:3.11-slim\nWORKDIR /app\nUSER appuser\nCMD ["python3", "app.py"]\n'
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"])
        self.assertEqual(len(p["stages"]), 1)
        a = audit_dockerfile(df)
        self.assertTrue(a["ok"])

    def test_missing_user_flags_root(self):
        df = "FROM python:3.11-slim\nWORKDIR /app\n"
        a = audit_dockerfile(df)
        self.assertFalse(a["ok"])
        self.assertEqual(a["issues"][0]["code"], "RUN_AS_ROOT")


if __name__ == "__main__":
    unittest.main()

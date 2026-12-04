"""End-to-end tests driven by fixtures/strict_robots.json.

These tests pin the exact RFC 9309 behaviour required by the task and also
invoke the ``robots_check.py`` CLI entry point directly.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

from robotsx import evaluate_case

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "strict_robots.json"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import robots_check  # noqa: E402


def assert_decisions(testcase, decisions, expected):
    """Assert a decision list against tuples of
    (target, normalized_path, allowed, directive, pattern, length)."""
    testcase.assertEqual(len(decisions), len(expected))
    for decision, row in zip(decisions, expected):
        target, norm, allowed, directive, pattern, length = row
        testcase.assertEqual(decision["target"], target)
        testcase.assertEqual(decision["normalized_path"], norm)
        testcase.assertEqual(decision["allowed"], allowed, msg=target)
        if directive is None:
            testcase.assertIsNone(decision["matched_rule"], msg=target)
        else:
            rule = decision["matched_rule"]
            testcase.assertIsNotNone(rule, msg=target)
            testcase.assertEqual(rule["directive"], directive, msg=target)
            testcase.assertEqual(rule["pattern"], pattern, msg=target)
            testcase.assertEqual(rule["length"], length, msg=target)


class StrictRobotsFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.report = evaluate_case(cls.case)
        assert cls.report["valid"], cls.report.get("error")
        cls.results = cls.report["results"]

    def test_parse_operation_groups_and_sitemaps(self):
        parsed = self.results[0]
        self.assertEqual(parsed["op"], "parse")
        self.assertEqual(
            [g["user_agents"] for g in parsed["groups"]],
            [["googlebot", "bingbot"], ["googlebot-news"], ["*"]],
        )
        self.assertEqual(
            [(r["directive"], r["pattern"]) for g in parsed["groups"] for r in g["rules"]],
            [
                ("disallow", "/shared-private/"),
                ("allow", "/news/public/"),
                ("disallow", "/secret/"),
            ],
        )
        self.assertEqual(parsed["sitemaps"], [
            "https://example.com/s1.xml",
            "https://example.com/s2.xml",
        ])

    def test_check_merges_equal_priority_product_groups(self):
        op = self.results[1]
        self.assertEqual(op["ua_token"], "googlebot-news")
        self.assertEqual(op["matched_agents"], ["googlebot-news"])
        self.assertEqual(op["group_count"], 2)
        assert_decisions(self, op["decisions"], [
            ("/news/private/a", "/news/private/a", False,
             "disallow", "/news/private/", 14),
            ("/news/private/open", "/news/private/open", True,
             "allow", "/news/private/open", 18),
            ("/draft/1", "/draft/1", False,
             "disallow", "/draft/", 7),
            ("/public", "/public", True, None, None, None),
        ])

    def test_check_percent_normalization_and_segment_guard(self):
        op = self.results[2]
        self.assertEqual(op["ua_token"], "testbot")
        self.assertEqual(op["matched_agents"], ["*"])
        assert_decisions(self, op["decisions"], [
            ("/admin/panel", "/admin/panel", False,
             "disallow", "/admin/", 7),
            ("/admin%2fsecret", "/admin%2Fsecret", True, None, None, None),
            ("/~user/secret", "/~user/secret", False,
             "disallow", "/~user/secret", 13),
            ("/a/b", "/a/b", True, None, None, None),
            ("/%e4%b8%ad%e6%96%87", "/%E4%B8%AD%E6%96%87", False,
             "disallow", "/%E4%B8%AD%E6%96%87", 19),
        ])

    def test_check_wildcards_anchor_and_conflict_length(self):
        op = self.results[3]
        assert_decisions(self, op["decisions"], [
            ("/search", "/search", False, "disallow", "/search$", 8),
            ("/search?q=1", "/search?q=1", True, None, None, None),
            ("/price$10/item", "/price$10/item", False,
             "disallow", "/price$10/", 10),
            ("https://example.com/tie/page#sec", "/tie/page", True,
             "allow", "/tie/", 5),
            ("/v1/secret/data.json?raw=1", "/v1/secret/data.json?raw=1",
             True, None, None, None),
            ("/p/q", "/p/q", False, "disallow", "/p*q$", 5),
        ])

    def test_check_empty_directives_and_star_fallback(self):
        op = self.results[4]
        self.assertEqual(op["ua_token"], "unknowncrawler")
        self.assertEqual(op["matched_agents"], ["*"])
        self.assertEqual(op["group_count"], 1)
        assert_decisions(self, op["decisions"], [
            ("/home", "/home", True, None, None, None),
            ("/private/x", "/private/x", False,
             "disallow", "/private/", 9),
        ])


class CliEntryPointTest(unittest.TestCase):
    def test_strict_fixture_cli_exits_zero_and_reports_valid(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = robots_check.main([str(FIXTURE)])
        self.assertEqual(rc, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["name"], "strict_robots")
        self.assertTrue(payload[0]["valid"], payload[0].get("error"))
        self.assertEqual(len(payload[0]["results"]), 5)

    def test_both_fixtures_cli(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = robots_check.main([
                str(ROOT / "fixtures" / "basic_robots.json"),
                str(FIXTURE),
            ])
        self.assertEqual(rc, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual([item["name"] for item in payload],
                         ["basic_robots", "strict_robots"])
        self.assertTrue(all(item["valid"] for item in payload))

    def test_no_arguments_returns_usage_error(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = robots_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()


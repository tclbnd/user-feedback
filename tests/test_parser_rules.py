"""Unit tests for robotsx.parser: lexing, comments, BOM and rule grouping."""
import unittest

from robotsx.parser import RobotsError, parse_robots


class LexingTest(unittest.TestCase):
    def test_strips_leading_utf8_bom(self):
        bom = "\ufeff"
        parsed = parse_robots(bom + "# comment\nUser-agent: Bot\nDisallow: /x\n")
        self.assertEqual(parsed["groups"][0]["user_agents"], ["bot"])
        self.assertEqual(parsed["groups"][0]["rules"][0]["pattern"], "/x")

    def test_bom_only_at_start_is_removed_once(self):
        parsed = parse_robots("\ufeffUser-agent: Bot\n")
        self.assertEqual(parsed["groups"][0]["user_agents"], ["bot"])

    def test_strips_full_line_and_inline_comments(self):
        text = (
            "# full comment\n"
            "  USER-AGENT  :  Googlebot  # inline comment\n"
            "Sitemap : https://example.com/s.xml # map\n"
            "Disallow: /a # trailing note\n"
        )
        parsed = parse_robots(text)
        self.assertEqual(parsed["groups"][0]["user_agents"], ["googlebot"])
        self.assertEqual(parsed["groups"][0]["rules"][0], {
            "directive": "disallow",
            "pattern": "/a",
            "raw": "/a",
        })
        self.assertEqual(parsed["sitemaps"], ["https://example.com/s.xml"])

    def test_field_names_and_tokens_are_case_insensitive(self):
        parsed = parse_robots(
            "User-Agent: MyBot\n"
            "ALLOW: /Public\n"
            "DISALLOW: /Private\n"
            "SITEMAP: https://example.com/s.xml\n"
        )
        group = parsed["groups"][0]
        self.assertEqual(group["user_agents"], ["mybot"])
        self.assertEqual(
            [(r["directive"], r["pattern"]) for r in group["rules"]],
            [("allow", "/Public"), ("disallow", "/Private")],
        )
        self.assertEqual(parsed["sitemaps"], ["https://example.com/s.xml"])

    def test_tolerates_whitespace_around_colon_and_tabs(self):
        parsed = parse_robots(" \tUser-agent\t:\tBotX\t \n\tDisallow\t:\t/x\t\n")
        self.assertEqual(parsed["groups"][0]["user_agents"], ["botx"])
        self.assertEqual(parsed["groups"][0]["rules"][0]["pattern"], "/x")

    def test_accepts_crlf_cr_and_lf_line_endings(self):
        text = "User-agent: A\rDisallow: /a\r\nUser-agent: B\nDisallow: /b\n"
        parsed = parse_robots(text)
        self.assertEqual(len(parsed["groups"]), 2)
        self.assertEqual(parsed["groups"][0]["rules"][0]["pattern"], "/a")
        self.assertEqual(parsed["groups"][1]["rules"][0]["pattern"], "/b")

    def test_skips_blank_and_colonless_lines(self):
        parsed = parse_robots("\n\n   \nthis line has no colon\nUser-agent: Bot\n")
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual(parsed["groups"][0]["user_agents"], ["bot"])

    def test_multiple_colons_keep_value_intact(self):
        parsed = parse_robots("Sitemap: https://example.com:8443/sitemap.xml?x=1\n")
        self.assertEqual(parsed["sitemaps"], ["https://example.com:8443/sitemap.xml?x=1"])

    def test_non_string_raises(self):
        with self.assertRaises(RobotsError):
            parse_robots(None)
        with self.assertRaises(RobotsError):
            parse_robots(123)


class GroupingTest(unittest.TestCase):
    def test_consecutive_user_agent_lines_merge(self):
        text = (
            "User-agent: Googlebot\n"
            "User-agent: Bingbot\n"
            "Disallow: /shared/\n"
        )
        parsed = parse_robots(text)
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual(parsed["groups"][0]["user_agents"], ["googlebot", "bingbot"])
        self.assertEqual(parsed["groups"][0]["rules"][0]["pattern"], "/shared/")

    def test_user_agent_run_survives_blank_comment_sitemap_and_unknown(self):
        text = (
            "User-agent: Googlebot\n"
            "\n"
            "# a comment\n"
            "Sitemap: https://example.com/s.xml\n"
            "Crawl-delay: 5\n"
            "  \n"
            "User-agent: Bingbot\n"
            "Disallow: /x/\n"
        )
        parsed = parse_robots(text)
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual(parsed["groups"][0]["user_agents"], ["googlebot", "bingbot"])
        self.assertEqual(parsed["groups"][0]["rules"][0]["pattern"], "/x/")
        self.assertEqual(parsed["sitemaps"], ["https://example.com/s.xml"])

    def test_duplicate_agent_tokens_deduplicated(self):
        parsed = parse_robots(
            "User-agent: Bot\nUser-agent: bot\nUser-agent: BOT\nDisallow: /x\n"
        )
        self.assertEqual(parsed["groups"][0]["user_agents"], ["bot"])

    def test_rule_line_splits_following_user_agent_into_new_group(self):
        text = (
            "User-agent: Googlebot\n"
            "Disallow: /\n"
            "User-agent: Googlebot-News\n"
            "Disallow: /news/private/\n"
        )
        parsed = parse_robots(text)
        self.assertEqual(
            [(g["user_agents"], [r["pattern"] for r in g["rules"]]) for g in parsed["groups"]],
            [
                (["googlebot"], ["/"]),
                (["googlebot-news"], ["/news/private/"]),
            ],
        )

    def test_empty_user_agent_line_is_skipped(self):
        parsed = parse_robots("User-agent:\nUser-agent: Bot\nDisallow: /x\n")
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual(parsed["groups"][0]["user_agents"], ["bot"])

    def test_orphan_rules_before_first_user_agent_ignored(self):
        text = "Disallow: /orphan\nAllow: /orphan-open\nUser-agent: Bot\nDisallow: /ok\n"
        parsed = parse_robots(text)
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual([r["pattern"] for r in parsed["groups"][0]["rules"]], ["/ok"])

    def test_empty_directives_ignored_but_close_group(self):
        text = (
            "User-agent: OtherBot\n"
            "Disallow: \n"
            "User-agent: *\n"
            "Disallow: /private/\n"
            "Allow: \n"
        )
        parsed = parse_robots(text)
        self.assertEqual(
            [(g["user_agents"], [r["directive"] for r in g["rules"]]) for g in parsed["groups"]],
            [
                (["otherbot"], []),
                (["*"], ["disallow"]),
            ],
        )

    def test_non_slash_patterns_are_ignored(self):
        parsed = parse_robots(
            "User-agent: *\n"
            "Disallow: no-slash\n"
            "Allow: also-no-slash\n"
            "Disallow: /rooted/\n"
        )
        self.assertEqual(
            [r["pattern"] for r in parsed["groups"][0]["rules"]], ["/rooted/"]
        )

    def test_sitemaps_collected_globally_dedup_first_seen(self):
        text = (
            "Sitemap: https://example.com/s1.xml\n"
            "User-agent: A\nDisallow: /a\n"
            "Sitemap: https://example.com/s2.xml\n"
            "User-agent: B\nDisallow: /b\n"
            "Sitemap: https://example.com/s1.xml\n"
        )
        parsed = parse_robots(text)
        self.assertEqual(parsed["sitemaps"], [
            "https://example.com/s1.xml",
            "https://example.com/s2.xml",
        ])
        self.assertEqual(len(parsed["groups"]), 2)

    def test_strict_fixture_parse_structure(self):
        import json
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        case = json.loads((root / "fixtures" / "strict_robots.json").read_text("utf-8"))
        parsed = parse_robots(case["operations"][0]["robots_txt"])
        self.assertEqual(
            [g["user_agents"] for g in parsed["groups"]],
            [["googlebot", "bingbot"], ["googlebot-news"], ["*"]],
        )
        self.assertEqual(
            [r["pattern"] for g in parsed["groups"] for r in g["rules"]],
            ["/shared-private/", "/news/public/", "/secret/"],
        )
        self.assertEqual(parsed["sitemaps"], [
            "https://example.com/s1.xml",
            "https://example.com/s2.xml",
        ])


if __name__ == "__main__":
    unittest.main()


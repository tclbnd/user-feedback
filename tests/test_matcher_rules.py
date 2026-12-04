"""Unit tests for robotsx.matcher: tokens, normalization, wildcards,
group selection/merging and longest-rule conflict resolution."""
import unittest

from robotsx import (
    RobotsError,
    evaluate_url,
    extract_ua_token,
    normalize_path,
    normalize_pattern,
    pattern_matches,
    percent_normalize,
    select_groups,
)
from robotsx.parser import parse_robots


class ExtractUaTokenTest(unittest.TestCase):
    def test_strips_version_at_slash(self):
        self.assertEqual(
            extract_ua_token("Googlebot-News/2.1 (+https://example.com/bot)"),
            "googlebot-news",
        )
        self.assertEqual(extract_ua_token("Googlebot/2.1"), "googlebot")

    def test_cuts_at_whitespace_and_lowercases(self):
        self.assertEqual(extract_ua_token("  Bingbot 1.0  "), "bingbot")
        self.assertEqual(extract_ua_token("\tTestBot\t"), "testbot")
        self.assertEqual(extract_ua_token("Mozilla/5.0"), "mozilla")

    def test_case_insensitive_product(self):
        self.assertEqual(extract_ua_token("GOOGLEBOT-NEWS/9"), "googlebot-news")

    def test_invalid_inputs(self):
        for bad in ("", "   ", "\t", None, 123, "/2.1"):
            with self.assertRaises(RobotsError):
                extract_ua_token(bad)


class PercentNormalizationTest(unittest.TestCase):
    def test_decodes_unreserved_ascii_escapes(self):
        self.assertEqual(percent_normalize("/%7euser"), "/~user")
        self.assertEqual(percent_normalize("%41%5a%30"), "AZ0")
        self.assertEqual(percent_normalize("%2d%2e%5f"), "-._")
        self.assertEqual(normalize_pattern("/%7E"), "/~")

    def test_keeps_reserved_escapes_and_uppercases_hex(self):
        self.assertEqual(percent_normalize("/%2f"), "/%2F")
        self.assertEqual(percent_normalize("/a%2fb"), "/a%2Fb")
        self.assertEqual(percent_normalize("%3f%3d%26%25"), "%3F%3D%26%25")
        self.assertEqual(percent_normalize("%2a%24%20"), "%2A%24%20")
        # Already-uppercase escapes are stable.
        self.assertEqual(percent_normalize("/%2F"), "/%2F")

    def test_never_decodes_slash_escape(self):
        self.assertNotIn("/", percent_normalize("/admin%2fsecret")[len("/admin"):])
        self.assertEqual(percent_normalize("/admin%2fsecret"), "/admin%2Fsecret")

    def test_encodes_non_ascii_as_uppercase_utf8(self):
        self.assertEqual(percent_normalize("/中文"), "/%E4%B8%AD%E6%96%87")
        self.assertEqual(
            percent_normalize("/%e4%b8%ad%e6%96%87"),
            "/%E4%B8%AD%E6%96%87",
        )

    def test_malformed_percent_sequences_unchanged(self):
        self.assertEqual(percent_normalize("100%"), "100%")
        self.assertEqual(percent_normalize("%zz"), "%zz")
        self.assertEqual(percent_normalize("%2"), "%2")
        self.assertEqual(percent_normalize("%G0"), "%G0")
        self.assertEqual(percent_normalize("/a%"), "/a%")

    def test_normalization_is_idempotent(self):
        for sample in ("/%7e%2f%E4%B8%AD", "/a%2Fb", "/~user/secret", "/%2A%24"):
            once = percent_normalize(sample)
            self.assertEqual(percent_normalize(once), once)

    def test_non_string_raises(self):
        with self.assertRaises(RobotsError):
            percent_normalize(None)


class NormalizePathTest(unittest.TestCase):
    def test_root_path_keeps_query_and_drops_fragment(self):
        self.assertEqual(normalize_path("/search?q=1"), "/search?q=1")
        self.assertEqual(normalize_path("/tie/page#sec"), "/tie/page")
        self.assertEqual(normalize_path("/a?x=1#frag"), "/a?x=1")

    def test_absolute_url_strips_scheme_host_fragment(self):
        self.assertEqual(
            normalize_path("https://example.com/tie/page#sec"), "/tie/page"
        )
        self.assertEqual(
            normalize_path("http://example.com:8080/search?q=1"), "/search?q=1"
        )
        self.assertEqual(normalize_path("https://example.com"), "/")

    def test_percent_normalization_applies_to_path_and_query(self):
        self.assertEqual(
            normalize_path("/admin%2fsecret"), "/admin%2Fsecret"
        )
        self.assertEqual(
            normalize_path("/x?u=%7e"), "/x?u=~"
        )

    def test_invalid_targets_raise(self):
        for bad in ("relative/path", "ftp://example.com/a", "", None, 123,
                    "http:///no-host"):
            with self.assertRaises(RobotsError):
                normalize_path(bad)


class PatternMatchesTest(unittest.TestCase):
    def test_plain_pattern_is_prefix_match(self):
        self.assertTrue(pattern_matches("/admin/", "/admin/panel"))
        self.assertTrue(pattern_matches("/admin", "/admin"))
        self.assertFalse(pattern_matches("/admin/", "/admin"))
        self.assertFalse(pattern_matches("/admin/", "/other"))

    def test_star_matches_any_sequence_including_slashes(self):
        self.assertTrue(pattern_matches("/*/secret/*.json", "/v1/secret/data.json"))
        self.assertTrue(pattern_matches("/p*q", "/p/q"))
        self.assertTrue(pattern_matches("/a*", "/a"))
        self.assertTrue(pattern_matches("*", "/anything/at/all?x=1"))
        self.assertFalse(pattern_matches("/*/secret/", "/v1/other/"))

    def test_trailing_dollar_anchors_end(self):
        self.assertTrue(pattern_matches("/search$", "/search"))
        self.assertFalse(pattern_matches("/search$", "/search?q=1"))
        self.assertTrue(pattern_matches("/p*q$", "/p/q"))
        self.assertFalse(pattern_matches("/p*q$", "/p/q/extra"))
        self.assertTrue(pattern_matches("/*/secret/*.json$", "/v1/secret/data.json"))
        self.assertFalse(
            pattern_matches("/*/secret/*.json$", "/v1/secret/data.json?raw=1")
        )

    def test_internal_dollar_is_literal(self):
        self.assertTrue(pattern_matches("/price$10/", "/price$10/item"))
        self.assertFalse(pattern_matches("/price$10/", "/priceX10/item"))
        # Double trailing dollar: the last one anchors, the prior is literal.
        self.assertTrue(pattern_matches("/x$$", "/x$"))

    def test_encoded_wildcards_are_not_wildcards_after_normalization(self):
        star_pattern = normalize_pattern("/a%2Ab")
        dollar_pattern = normalize_pattern("/a%24b")
        self.assertEqual(star_pattern, "/a%2Ab")
        self.assertEqual(dollar_pattern, "/a%24b")
        # Encoded '*' stays a literal percent-escape, not a wildcard.
        self.assertFalse(pattern_matches(star_pattern, "/a*b"))
        self.assertTrue(pattern_matches(star_pattern, "/a%2Ab"))
        # Encoded '$' stays a literal escape, not an end anchor.
        self.assertFalse(pattern_matches(dollar_pattern, "/a$b"))
        self.assertTrue(pattern_matches(dollar_pattern, "/a%24b"))


class GroupSelectionTest(unittest.TestCase):
    def _parsed(self, text):
        return parse_robots(text)

    def test_longest_product_prefix_wins_and_merges_same_priority(self):
        text = (
            "User-agent: Googlebot\nDisallow: /g1/\n"
            "User-agent: Googlebot-News\nDisallow: /news/a/\n"
            "User-agent: googlebot-news\nAllow: /news/open\n"
            "User-agent: *\nDisallow: /star/\n"
        )
        sel = select_groups(self._parsed(text), "Googlebot-News/2.1")
        self.assertEqual(sel["ua_token"], "googlebot-news")
        self.assertEqual(sel["matched_agents"], ["googlebot-news"])
        self.assertEqual(sel["group_count"], 2)
        self.assertEqual(
            [r["pattern"] for r in sel["rules"]],
            ["/news/a/", "/news/open"],
        )

    def test_shorter_prefix_group_excluded_when_longer_matches(self):
        text = (
            "User-agent: Googlebot\nDisallow: /google/\n"
            "User-agent: Googlebot-News\nDisallow: /news/\n"
        )
        sel = select_groups(self._parsed(text), "Googlebot-News")
        self.assertEqual(sel["group_count"], 1)
        self.assertEqual([r["pattern"] for r in sel["rules"]], ["/news/"])

    def test_case_insensitive_prefix(self):
        sel = select_groups(
            self._parsed("User-agent: Bot\nDisallow: /x\n"), "BOT/1.0"
        )
        self.assertEqual(sel["matched_agents"], ["bot"])
        self.assertEqual(sel["group_count"], 1)

    def test_falls_back_to_star_groups(self):
        text = (
            "User-agent: OtherBot\nDisallow: /other/\n"
            "User-agent: *\nDisallow: /star1/\n"
            "User-agent: *\nAllow: /star-open\n"
        )
        sel = select_groups(self._parsed(text), "UnknownCrawler/1.0")
        self.assertEqual(sel["ua_token"], "unknowncrawler")
        self.assertEqual(sel["matched_agents"], ["*"])
        self.assertEqual(sel["group_count"], 2)
        self.assertEqual(
            [r["pattern"] for r in sel["rules"]], ["/star1/", "/star-open"]
        )

    def test_no_matching_group_returns_empty_rules(self):
        sel = select_groups(self._parsed("User-agent: Bot\nDisallow: /x\n"), "X")
        self.assertEqual(sel["matched_agents"], [])
        self.assertEqual(sel["group_count"], 0)
        self.assertEqual(sel["rules"], [])

    def test_multiple_equal_length_groups_all_selected(self):
        text = (
            "User-agent: bot-news\nDisallow: /a/\n"
            "User-agent: bot-news\nAllow: /b/\n"
        )
        # Two groups each carrying the same token (separated by rules).
        sel = select_groups(self._parsed(text), "bot-news")
        self.assertEqual(sel["group_count"], 2)
        self.assertEqual([r["pattern"] for r in sel["rules"]], ["/a/", "/b/"])


class ConflictResolutionTest(unittest.TestCase):
    def check(self, robots, ua, targets):
        return evaluate_url(robots, ua, targets)["decisions"]

    def test_longest_normalized_pattern_wins_including_wildcard_chars(self):
        robots = (
            "User-agent: *\n"
            "Disallow: /p*q$\n"   # length 5, wildcard chars count
            "Allow: /p/q\n"       # length 4
        )
        d = self.check(robots, "Bot/1", ["/p/q"])[0]
        self.assertFalse(d["allowed"])
        self.assertEqual(d["matched_rule"]["directive"], "disallow")
        self.assertEqual(d["matched_rule"]["pattern"], "/p*q$")
        self.assertEqual(d["matched_rule"]["length"], 5)

    def test_equal_length_allow_overrides_disallow_in_either_order(self):
        for robots in (
            "User-agent: *\nDisallow: /tie/\nAllow: /tie/\n",
            "User-agent: *\nAllow: /tie/\nDisallow: /tie/\n",
        ):
            d = self.check(robots, "Bot", ["https://example.com/tie/page"])[0]
            self.assertTrue(d["allowed"])
            self.assertEqual(d["matched_rule"]["directive"], "allow")
            self.assertEqual(d["matched_rule"]["length"], 5)

    def test_same_length_and_directive_keeps_first(self):
        robots = "User-agent: *\nDisallow: /a/\nDisallow: /a/\n"
        d = self.check(robots, "Bot", ["/a/x"])[0]
        self.assertFalse(d["allowed"])
        self.assertEqual(d["matched_rule"]["pattern"], "/a/")

    def test_no_match_allows_and_reports_null(self):
        d = self.check("User-agent: *\nDisallow: /x/\n", "Bot", ["/home"])[0]
        self.assertTrue(d["allowed"])
        self.assertIsNone(d["matched_rule"])

    def test_empty_directives_are_ignored(self):
        robots = "User-agent: *\nDisallow: \nAllow: \nDisallow: /private/\n"
        decisions = self.check(robots, "Unknown/1", ["/home", "/private/x"])
        self.assertTrue(decisions[0]["allowed"])
        self.assertIsNone(decisions[0]["matched_rule"])
        self.assertFalse(decisions[1]["allowed"])
        self.assertEqual(decisions[1]["matched_rule"]["pattern"], "/private/")

    def test_query_string_participates_in_anchor_decision(self):
        robots = "User-agent: *\nDisallow: /search$\n"
        decisions = self.check(robots, "Bot", ["/search", "/search?q=1"])
        self.assertFalse(decisions[0]["allowed"])
        self.assertTrue(decisions[1]["allowed"])

    def test_percent_encoded_path_segment_not_confused_with_slash(self):
        robots = "User-agent: *\nDisallow: /admin/\nDisallow: /a%2fb\n"
        decisions = self.check(robots, "Bot", ["/admin%2fsecret", "/a/b"])
        self.assertTrue(decisions[0]["allowed"])
        self.assertTrue(decisions[1]["allowed"])

    def test_invalid_targets_and_args_raise(self):
        with self.assertRaises(RobotsError):
            evaluate_url("User-agent: *\n", "Bot", [])
        with self.assertRaises(RobotsError):
            evaluate_url("User-agent: *\n", "Bot", "not-a-list")
        with self.assertRaises(RobotsError):
            evaluate_url("User-agent: *\n", "Bot", ["relative/path"])
        with self.assertRaises(RobotsError):
            evaluate_url("User-agent: *\n", "", ["/x"])


class CaseEvaluationTest(unittest.TestCase):
    def test_invalid_case_returns_report_instead_of_raising(self):
        from robotsx import evaluate_case

        report = evaluate_case({"name": "bad", "operations": [{"op": "nope"}]})
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])
        self.assertEqual(report["results"], [])

        report = evaluate_case({"operations": [["not", "a", "dict"]]})
        self.assertFalse(report["valid"])

        report = evaluate_case({"operations": "nope"})
        self.assertFalse(report["valid"])

    def test_check_case_end_to_end(self):
        from robotsx import evaluate_case

        case = {
            "name": "unit",
            "operations": [{
                "op": "check",
                "robots_txt": "User-agent: *\nDisallow: /admin/\nAllow: /admin/help\n",
                "user_agent": "mybot/1",
                "targets": ["/admin/x", "/admin/help", "/public"],
            }],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        decisions = report["results"][0]["decisions"]
        self.assertEqual([d["allowed"] for d in decisions], [False, True, True])


if __name__ == "__main__":
    unittest.main()


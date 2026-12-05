import json
import unittest
from pathlib import Path

from ngxroute import RouteConfigError, evaluate_case, normalize
from ngxroute.router import BadRequest, Server, _split_rewrite

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))["results"]


def run_config(locations, operations, files=None, dirs=None, name="synthetic"):
    payload = {
        "name": name,
        "server": {"locations": locations, "files": files or [], "dirs": dirs or []},
        "operations": operations,
    }
    return evaluate_case(payload)["results"]


def select_label(locations, path):
    loc = Server({"locations": locations}).select(path)
    return None if loc is None else loc.label


class BasicRouteTest(unittest.TestCase):
    def test_basic_fixture(self):
        res = load("basic_ngxroute.json")
        self.assertEqual([r["status"] for r in res], [200, 200, 200, 200, 200, 404, 502, 301])
        self.assertEqual(res[3]["file"], "/index.html")
        self.assertEqual(res[6]["uri"], "/backend/users")
        self.assertEqual(res[7]["redirect"], "https://blog.example.test/2024/post")

    def test_normalize_dot_segments(self):
        self.assertEqual(normalize("/a//b/./c/../d"), "/a/b/d")
        self.assertEqual(normalize("/a/%41/"), "/a/A/")


class StrictFixtureRegressionTest(unittest.TestCase):
    """The six requests in fixtures/strict_ngxroute.json."""

    @classmethod
    def setUpClass(cls):
        cls.results = load("strict_ngxroute.json")

    def test_01_longest_plain_prefix_does_not_let_shorter_caret_block_regex(self):
        r = self.results[0]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], r"~* \.(png|jpg)$")
        self.assertEqual(r["uri"], "/static/js/legacy/x.png")
        self.assertEqual(r["file"], "/static/js/legacy/x.png")
        self.assertEqual(r["args"], "")
        self.assertIsNone(r["redirect"])
        self.assertEqual(r["internal_redirects"], 0)

    def test_02_regex_search_scope_case_insensitive_and_try_files_fallback(self):
        r = self.results[1]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], r"~* \.(png|jpg)$")
        self.assertEqual(r["uri"], "/img/missing.png")
        self.assertEqual(r["file"], "/img/missing.png")
        self.assertEqual(r["args"], "")
        self.assertIsNone(r["redirect"])
        self.assertEqual(r["internal_redirects"], 1)

    def test_03_regex_matches_mid_uri_last_chain_and_query_append_order(self):
        r = self.results[2]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], "@app")
        self.assertEqual(r["uri"], "/svc/users")
        self.assertEqual(r["args"], "ver=2&id=7")
        self.assertIsNone(r["file"])
        self.assertIsNone(r["redirect"])
        self.assertEqual(r["internal_redirects"], 2)

    def test_04_flagless_rewrite_reselects_and_trailing_question_drops_old_args(self):
        r = self.results[3]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], "/search")
        self.assertEqual(r["uri"], "/search")
        self.assertEqual(r["args"], "q=abc")
        self.assertIsNone(r["file"])
        self.assertIsNone(r["redirect"])
        self.assertEqual(r["internal_redirects"], 1)

    def test_05_dotdot_escaping_root_is_400_with_null_location_and_uri(self):
        r = self.results[4]
        self.assertEqual(r["status"], 400)
        self.assertIsNone(r["location"])
        self.assertIsNone(r["uri"])
        self.assertEqual(r["args"], "")
        self.assertIsNone(r["file"])
        self.assertIsNone(r["redirect"])
        self.assertEqual(r["internal_redirects"], 0)

    def test_06_rewrite_loop_terminates_at_redirect_budget(self):
        r = self.results[5]
        self.assertEqual(r["status"], 500)
        self.assertEqual(r["location"], "/loop/")
        self.assertEqual(r["uri"], "/loop/x")
        self.assertEqual(r["args"], "")
        self.assertIsNone(r["file"])
        self.assertIsNone(r["redirect"])
        # Ten internal redirects are allowed; the eleventh exceeds the cap.
        self.assertEqual(r["internal_redirects"], 11)


class LocationSelectionTest(unittest.TestCase):
    def test_exact_match_wins_over_prefix_and_regex(self):
        locations = [
            {"match": "=", "path": "/a", "return": 200},
            {"path": "/", "return": 200},
            {"match": "~", "path": ".*", "return": 200},
        ]
        self.assertEqual(select_label(locations, "/a"), "= /a")

    def test_longest_plain_prefix_mixed_with_shorter_caret_and_regex(self):
        # /static/js/legacy/ is the longest matching prefix and is plain,
        # so the shorter ^~ /static/ must not suppress the regex pass.
        locations = [
            {"path": "/"},
            {"match": "^~", "path": "/static/"},
            {"path": "/static/js/legacy/"},
            {"match": "~*", "path": r"\.(png|jpg)$"},
        ]
        self.assertEqual(select_label(locations, "/static/js/legacy/x.png"),
                         r"~* \.(png|jpg)$")

    def test_longest_caret_prefix_blocks_regex(self):
        locations = [
            {"path": "/"},
            {"match": "^~", "path": "/static/"},
            {"path": "/static/js/legacy/"},
            {"match": "~*", "path": r"\.(png|jpg)$"},
        ]
        self.assertEqual(select_label(locations, "/static/photo.PNG"), "^~ /static/")

    def test_regex_uses_search_semantics_and_case_modifier(self):
        insensitive = [
            {"path": "/"},
            {"match": "~*", "path": r"\.(png|jpg)$"},
        ]
        self.assertEqual(select_label(insensitive, "/photos/B.PNG"),
                         r"~* \.(png|jpg)$")
        sensitive = [
            {"path": "/"},
            {"match": "~", "path": r"\.(png|jpg)$"},
        ]
        self.assertEqual(select_label(sensitive, "/photos/B.Jpg"), "/")
        self.assertEqual(select_label(sensitive, "/photos/b.jpg"),
                         r"~ \.(png|jpg)$")

    def test_regex_locations_win_in_declaration_order(self):
        locations = [
            {"match": "~", "path": "/a"},
            {"match": "~", "path": ".*"},
        ]
        self.assertEqual(select_label(locations, "/a"), "~ /a")

    def test_no_location_matches_returns_none(self):
        self.assertIsNone(select_label([{"path": "/a/"}], "/b/c"))


class NormalizeEdgeTest(unittest.TestCase):
    def test_dot_segments_within_root_are_resolved(self):
        self.assertEqual(normalize("/a/b/../c"), "/a/c")
        self.assertEqual(normalize("/a/./b/./"), "/a/b/")

    def test_dotdot_above_root_raises_bad_request(self):
        for bad in ("/..", "/../etc/passwd", "/a/../../etc/passwd",
                    "/a/%2e%2e/%2e%2e/etc"):
            with self.subTest(uri=bad):
                with self.assertRaises(BadRequest):
                    normalize(bad)

    def test_malformed_percent_encoding_raises_bad_request(self):
        for bad in ("/a%zz", "/a/%", "/a/%ff"):
            with self.subTest(uri=bad):
                with self.assertRaises(BadRequest):
                    normalize(bad)


class SplitRewriteQueryTest(unittest.TestCase):
    def test_trailing_question_marker_suppresses_original_args(self):
        self.assertEqual(_split_rewrite("/search?q=abc?", "x=1"),
                         ("/search", "q=abc"))
        self.assertEqual(_split_rewrite("/login?", "a=1"), ("/login", ""))

    def test_replacement_query_is_joined_with_original_args(self):
        self.assertEqual(_split_rewrite("/svc/users?ver=2", "id=7"),
                         ("/svc/users", "ver=2&id=7"))
        self.assertEqual(_split_rewrite("/x?a=1", ""), ("/x", "a=1"))

    def test_replacement_without_question_keeps_original_args(self):
        self.assertEqual(_split_rewrite("/backend/users", "page=2"),
                         ("/backend/users", "page=2"))


class RewriteFlowTest(unittest.TestCase):
    def test_flagless_rewrite_reselects_new_location(self):
        r = run_config(
            [
                {"path": "/old/",
                 "rewrites": [["^/old/(.*)$", "/target?q=$1?", None]]},
                {"path": "/target", "return": [200, "ok"]},
            ],
            [{"op": "route", "uri": "/old/abc?keep=9"}],
        )[0]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], "/target")
        self.assertEqual(r["uri"], "/target")
        self.assertEqual(r["args"], "q=abc")
        self.assertEqual(r["internal_redirects"], 1)

    def test_last_chain_through_prefix_and_named_try_files(self):
        r = run_config(
            [
                {"match": "~", "path": r"^/api/v(\d+)/",
                 "rewrites": [["^/api/v(\d+)/(.*)$", "/svc/$2?ver=$1", "last"]]},
                {"path": "/svc/", "try_files": ["$uri", "@app"]},
                {"path": "@app", "return": 200},
            ],
            [{"op": "route", "uri": "/api/v2/users?id=7"}],
        )[0]
        self.assertEqual((r["status"], r["location"], r["uri"], r["args"]),
                         (200, "@app", "/svc/users", "ver=2&id=7"))
        self.assertEqual(r["internal_redirects"], 2)

    def test_break_stays_in_location_and_runs_try_files(self):
        r = run_config(
            [
                {"match": "~", "path": "^/api/",
                 "rewrites": [["^/api/(.*)$", "/backend/$1", "break"]],
                 "try_files": ["$uri", "=502"]},
            ],
            [{"op": "route", "uri": "/api/users?page=2"}],
        )[0]
        self.assertEqual(r["status"], 502)
        self.assertEqual(r["location"], "~ ^/api/")
        self.assertEqual(r["uri"], "/backend/users")
        self.assertEqual(r["args"], "page=2")
        self.assertEqual(r["internal_redirects"], 0)

    def test_external_redirect_with_permanent_flag(self):
        r = run_config(
            [
                {"path": "/blog/",
                 "rewrites": [["^/blog/(.*)$",
                               "https://blog.example.test/$1", "permanent"]]},
            ],
            [{"op": "route", "uri": "/blog/2024/post"}],
        )[0]
        self.assertEqual(r["status"], 301)
        self.assertEqual(r["redirect"], "https://blog.example.test/2024/post")

    def test_return_redirect_code_uses_text_as_target(self):
        r = run_config(
            [{"path": "/go", "return": [302, "/login?next=/go"]}],
            [{"op": "route", "uri": "/go"}],
        )[0]
        self.assertEqual(r["status"], 302)
        self.assertEqual(r["location"], "/go")
        self.assertEqual(r["redirect"], "/login?next=/go")

    def test_400_result_has_null_location_and_uri(self):
        r = run_config(
            [{"path": "/", "try_files": ["$uri", "@app"]},
             {"path": "@app", "return": 200}],
            [{"op": "route", "uri": "/a/../../etc/passwd?z=9"}],
        )[0]
        self.assertEqual(r["status"], 400)
        self.assertIsNone(r["location"])
        self.assertIsNone(r["uri"])
        # The raw query portion is still echoed in args.
        self.assertEqual(r["args"], "z=9")


class RedirectBudgetTest(unittest.TestCase):
    @staticmethod
    def hop_locations(hops):
        locations = []
        for i in range(hops):
            replacement = f"/hop{i + 1}/$1" if i < hops - 1 else "/end/$1"
            locations.append({
                "path": f"/hop{i}/",
                "rewrites": [[rf"^/hop{i}/(.*)$", replacement, "last"]],
            })
        locations.append({"path": "/end/", "return": 200})
        return locations

    def test_exactly_ten_internal_redirects_are_allowed(self):
        r = run_config(
            self.hop_locations(10),
            [{"op": "route", "uri": "/hop0/start"}],
        )[0]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["location"], "/end/")
        self.assertEqual(r["uri"], "/end/start")
        self.assertEqual(r["internal_redirects"], 10)

    def test_eleventh_internal_redirect_returns_500(self):
        r = run_config(
            self.hop_locations(11),
            [{"op": "route", "uri": "/hop0/start"}],
        )[0]
        self.assertEqual(r["status"], 500)
        self.assertEqual(r["location"], "/hop10/")
        self.assertEqual(r["internal_redirects"], 11)

    def test_try_files_cycle_counts_towards_budget(self):
        r = run_config(
            [{"path": "/loop/", "try_files": ["$uri", "/loop/index"]},
             {"path": "/loop/index", "try_files": ["$uri", "/loop/"]}],
            [{"op": "route", "uri": "/loop/"}],
            files=[], dirs=[],
        )[0]
        self.assertEqual(r["status"], 500)
        self.assertEqual(r["internal_redirects"], 11)


class SchemaValidationTest(unittest.TestCase):
    def assert_invalid(self, server, operations=None):
        payload = {
            "name": "bad",
            "server": server,
            "operations": operations or [{"op": "route", "uri": "/"}],
        }
        with self.assertRaises(RouteConfigError):
            evaluate_case(payload)

    def test_duplicate_location_rejected(self):
        self.assert_invalid({"locations": [{"path": "/a"}, {"path": "/a"}]})

    def test_uncompilable_regex_rejected(self):
        self.assert_invalid({"locations": [{"match": "~", "path": "([a-z"}]})

    def test_unknown_named_try_files_rejected(self):
        self.assert_invalid({
            "locations": [{"path": "/", "try_files": ["$uri", "@missing"]}],
        })

    def test_return_code_out_of_range_rejected(self):
        self.assert_invalid({"locations": [{"path": "/", "return": 999}]})

    def test_named_location_cannot_carry_modifier(self):
        self.assert_invalid({"locations": [{"path": "@app", "match": "~"}]})


if __name__ == "__main__":
    unittest.main()

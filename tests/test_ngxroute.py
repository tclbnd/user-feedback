import json
import unittest
from pathlib import Path

from ngxroute import BadRequest, evaluate_case, normalize

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))["results"]


def route_one(uri, locations, files=None, dirs=None):
    payload = {
        "name": "unit",
        "server": {"locations": locations, "files": files or [], "dirs": dirs or []},
        "operations": [{"op": "route", "uri": uri}],
    }
    return evaluate_case(payload)["results"][0]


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


class StrictFixtureTest(unittest.TestCase):
    """The strict fixture pins the nginx-compatible evaluation outcomes."""

    def test_strict_fixture(self):
        res = load("strict_ngxroute.json")
        expected = [
            # regex location wins over the shorter "^~" prefix
            (200, r"~* \.(png|jpg)$", "/static/js/legacy/x.png", "", "/static/js/legacy/x.png", None, 0),
            # unanchored regex match, then try_files internal redirect
            (200, r"~* \.(png|jpg)$", "/img/missing.png", "", "/img/missing.png", None, 1),
            # regex rewrite "last", query strings merged with "&"
            (200, "@app", "/svc/users", "ver=2&id=7", None, None, 2),
            # flag-less rewrite restarts location search; trailing "?" drops old args
            (200, "/search", "/search", "q=abc", None, None, 1),
            # ".." above the document root is rejected with 400
            (400, None, None, "", None, None, 0),
            # internal redirect cycle: 10 redirects allowed, 11th terminates with 500
            (500, "/loop/", "/loop/x", "", None, None, 10),
        ]
        self.assertEqual(len(res), len(expected))
        for got, want in zip(res, expected):
            status, location, uri, args, file, redirect, internal = want
            self.assertEqual(got["status"], status, got)
            self.assertEqual(got["location"], location, got)
            self.assertEqual(got["uri"], uri, got)
            self.assertEqual(got["args"], args, got)
            self.assertEqual(got["file"], file, got)
            self.assertEqual(got["redirect"], redirect, got)
            self.assertEqual(got["internal_redirects"], internal, got)


class LocationPrecedenceTest(unittest.TestCase):
    def test_exact_match_wins_over_prefix_and_regex(self):
        locs = [
            {"match": "~", "path": r"^/a", "return": 403},
            {"match": "=", "path": "/a", "return": [200, "exact"]},
            {"path": "/a", "return": [200, "prefix"]},
        ]
        r = route_one("/a", locs)
        self.assertEqual((r["status"], r["location"]), (200, "= /a"))

    def test_longest_caret_skips_regex_stage(self):
        locs = [
            {"match": "^~", "path": "/a/", "return": [200, "caret"]},
            {"match": "~", "path": r"\.png$", "return": 403},
        ]
        r = route_one("/a/x.png", locs)
        self.assertEqual(r["location"], "^~ /a/")

    def test_shorter_caret_losing_to_plain_prefix_does_not_block_regex(self):
        # nginx: only the *longest* prefix match is considered for "^~";
        # the longer plain prefix keeps the regex stage alive.
        locs = [
            {"match": "^~", "path": "/a/", "return": [200, "caret"]},
            {"path": "/a/b/", "return": [200, "plain"]},
            {"match": "~", "path": r"\.png$", "return": [403, "regex"]},
        ]
        r = route_one("/a/b/x.png", locs)
        self.assertEqual((r["status"], r["location"]), (403, r"~ \.png$"))

    def test_regex_locations_tried_in_declaration_order(self):
        locs = [
            {"match": "~", "path": r"\.png$", "return": [200, "first"]},
            {"match": "~", "path": r"x\.png$", "return": [200, "second"]},
        ]
        r = route_one("/x.png", locs)
        self.assertEqual(r["location"], r"~ \.png$")

    def test_regex_matching_is_unanchored_like_pcre(self):
        locs = [
            {"match": "~*", "path": r"\.(png|jpg)$", "return": [200, "img"]},
            {"path": "/", "return": [200, "root"]},
        ]
        r = route_one("/photos/B.PNG", locs)
        self.assertEqual(r["location"], r"~* \.(png|jpg)$")
        # "$" still anchors the end of the URI
        r2 = route_one("/x/png", locs)
        self.assertEqual(r2["location"], "/")

    def test_case_sensitive_and_insensitive_regex(self):
        locs = [
            {"match": "~", "path": r"\.png$", "return": [200, "sensitive"]},
            {"path": "/", "return": [404, "root"]},
        ]
        self.assertEqual(route_one("/a.png", locs)["location"], r"~ \.png$")
        self.assertEqual(route_one("/a.PNG", locs)["location"], "/")

    def test_longest_plain_prefix_used_without_any_regex_match(self):
        locs = [
            {"path": "/", "return": [200, "root"]},
            {"path": "/static/", "return": [200, "static"]},
            {"match": "~", "path": r"\.php$", "return": 403},
        ]
        r = route_one("/static/css/app.css", locs)
        self.assertEqual(r["location"], "/static/")


class RewriteSemanticsTest(unittest.TestCase):
    def test_flagless_rewrite_restarts_location_search(self):
        locs = [
            {"path": "/old/", "rewrites": [[r"^/old/(.*)$", r"/new/$1", None]]},
            {"path": "/new/", "return": [200, "new"]},
        ]
        r = route_one("/old/abc", locs)
        self.assertEqual((r["status"], r["location"], r["uri"], r["internal_redirects"]),
                         (200, "/new/", "/new/abc", 1))

    def test_flagless_rewrite_unchanged_uri_does_not_restart(self):
        locs = [{"path": "/x", "rewrites": [[r"^/x$", r"/x", None]], "return": [200, "ok"]}]
        r = route_one("/x", locs)
        self.assertEqual((r["status"], r["internal_redirects"]), (200, 0))

    def test_multiple_flagless_rewrites_all_apply_before_restart(self):
        locs = [
            {"path": "/s/", "rewrites": [
                [r"^/s/(.*)$", r"/m/$1", None],
                [r"^/m/(.*)$", r"/f/$1", None],
            ]},
            {"path": "/f/", "return": [200, "final"]},
        ]
        r = route_one("/s/x", locs)
        self.assertEqual((r["location"], r["uri"], r["internal_redirects"]), ("/f/", "/f/x", 1))

    def test_trailing_question_mark_drops_original_args(self):
        locs = [
            {"path": "/legacy/", "rewrites": [[r"^/legacy/(.*)$", r"/search?q=$1?", None]]},
            {"path": "/search", "return": [200, "search"]},
        ]
        r = route_one("/legacy/abc?x=1", locs)
        self.assertEqual(r["args"], "q=abc")
        self.assertEqual(r["location"], "/search")

    def test_without_trailing_question_mark_original_args_are_merged(self):
        locs = [
            {"path": "/api/", "rewrites": [[r"^/api/v(\d+)/(.*)$", r"/svc/$2?ver=$1", "last"]]},
            {"path": "/svc/", "return": 200},
        ]
        r = route_one("/api/v2/users?id=7", locs)
        self.assertEqual((r["uri"], r["args"]), ("/svc/users", "ver=2&id=7"))

    def test_rewrite_without_own_query_keeps_original_args(self):
        locs = [
            {"path": "/r/", "rewrites": [[r"^/r/(.*)$", r"/t/$1", None]]},
            {"path": "/t/", "return": 200},
        ]
        r = route_one("/r/a?keep=1", locs)
        self.assertEqual((r["uri"], r["args"]), ("/t/a", "keep=1"))

    def test_break_stays_in_current_location(self):
        locs = [
            {"match": "~", "path": r"^/api/",
             "rewrites": [[r"^/api/(.*)$", r"/backend/$1", "break"]],
             "try_files": ["$uri", "=502"]},
            {"path": "/backend/", "return": 200},
        ]
        r = route_one("/api/users?page=2", locs)
        self.assertEqual((r["status"], r["location"], r["uri"]),
                         (502, "~ ^/api/", "/backend/users"))
        self.assertEqual(r["internal_redirects"], 0)

    def test_last_restarts_location_search(self):
        locs = [
            {"match": "~", "path": r"^/api/", "rewrites": [[r"^/api/(.*)$", r"/backend/$1", "last"]]},
            {"path": "/backend/", "return": [200, "backend"]},
        ]
        r = route_one("/api/users", locs)
        self.assertEqual((r["status"], r["location"], r["uri"], r["internal_redirects"]),
                         (200, "/backend/", "/backend/users", 1))


class NormalizationTest(unittest.TestCase):
    def test_dotdot_above_root_returns_400(self):
        r = route_one("/a/../../etc/passwd", [{"path": "/", "return": 200}])
        self.assertEqual(r["status"], 400)
        self.assertIsNone(r["location"])
        self.assertIsNone(r["uri"])

    def test_encoded_dotdot_above_root_returns_400(self):
        r = route_one("/%2e%2e/etc", [{"path": "/", "return": 200}])
        self.assertEqual(r["status"], 400)

    def test_dotdot_within_root_is_collapsed(self):
        r = route_one("/a/../b", [{"path": "/b", "return": [200, "b"]}])
        self.assertEqual((r["status"], r["uri"]), (200, "/b"))

    def test_bad_percent_encoding_returns_400(self):
        r = route_one("/%zz", [{"path": "/", "return": 200}])
        self.assertEqual(r["status"], 400)

    def test_normalize_raises_for_root_escape(self):
        with self.assertRaises(BadRequest):
            normalize("/../etc/passwd")
        with self.assertRaises(BadRequest):
            normalize("/a/../..")


class InternalRedirectLimitTest(unittest.TestCase):
    @staticmethod
    def _chain(depth):
        locs = []
        for i in range(depth):
            locs.append({"path": f"/c{i}/",
                         "rewrites": [[rf"^/c{i}/(.*)$", rf"/c{i + 1}/$1", "last"]]})
        locs.append({"path": f"/c{depth}/", "return": 200})
        return locs

    def test_ten_internal_redirects_are_allowed(self):
        r = route_one("/c0/x", self._chain(10))
        self.assertEqual((r["status"], r["internal_redirects"], r["uri"]),
                         (200, 10, "/c10/x"))

    def test_eleventh_internal_redirect_returns_500(self):
        r = route_one("/c0/x", self._chain(11))
        self.assertEqual(r["status"], 500)
        self.assertEqual(r["internal_redirects"], 10)
        # the location that attempted the eleventh redirect reports the failure
        self.assertEqual(r["location"], "/c10/")

    def test_self_referential_rewrite_loop(self):
        locs = [{"path": "/loop/",
                 "rewrites": [[r"^/loop/(.*)$", r"/loop/$1", "last"]]}]
        r = route_one("/loop/x", locs)
        self.assertEqual((r["status"], r["internal_redirects"], r["location"]),
                         (500, 10, "/loop/"))

    def test_named_location_try_files_cycle(self):
        locs = [
            {"path": "/", "try_files": ["$uri", "@a"]},
            {"path": "@a", "try_files": ["$uri", "@b"]},
            {"path": "@b", "try_files": ["$uri", "@a"]},
        ]
        r = route_one("/missing", locs)
        self.assertEqual((r["status"], r["internal_redirects"]), (500, 10))
        self.assertEqual(r["location"], "@b")


if __name__ == "__main__":
    unittest.main()

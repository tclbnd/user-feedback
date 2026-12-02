"""Unit tests for the httpcache RFC 9110/9111 arbitration engine."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from httpcache import (
    CacheError,
    compare_etag,
    compute_age,
    evaluate_case,
    evaluate_preconditions,
    match_vary,
    parse_cache_control,
    parse_etag,
    parse_http_date,
)

ROOT = Path(__file__).resolve().parent.parent
GMT_1994 = 784111777  # Sun, 06 Nov 1994 08:49:37 GMT


def load_fixture(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


def run_cache(**op):
    op.setdefault("op", "eval_cache")
    op.setdefault("cache_type", "shared")
    rep = evaluate_case({"operations": [op]})
    if not rep["valid"]:
        raise AssertionError(f"case invalid: {rep['error']}")
    return rep["results"][0]


def stored(now_offset=0, resp_cc="public, max-age=60", **kw):
    s = {
        "status": 200,
        "request_time": 1700000000,
        "response_time": 1700000000,
        "request_headers": {},
        "response_headers": {
            "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
            "Cache-Control": resp_cc,
        },
    }
    s.update(kw)
    return s


class ParseCacheControlTest(unittest.TestCase):
    def test_quoted_values_escapes_and_commas(self):
        cc = parse_cache_control([
            'Public, Max-Age="120", S-MaxAge="90", x-tier="edge,v2\\"a"',
            'max-age=60, s-maxage=45, private="Set-Cookie, X-Token"',
        ])
        self.assertEqual(cc, {
            "max-age": 60,
            "private": ["set-cookie", "x-token"],
            "public": True,
            "s-maxage": 45,
            "x-tier": 'edge,v2"a',
        })

    def test_duplicate_strictest_wins(self):
        self.assertEqual(parse_cache_control("max-age=100, max-age=50"), {"max-age": 50})
        self.assertEqual(parse_cache_control("s-maxage=9, s-maxage=3"), {"s-maxage": 3})
        self.assertEqual(parse_cache_control("stale-while-revalidate=9, stale-while-revalidate=3"),
                         {"stale-while-revalidate": 3})
        self.assertEqual(parse_cache_control("min-fresh=5, min-fresh=10"), {"min-fresh": 10})

    def test_max_stale_any_and_int_stricter(self):
        self.assertEqual(parse_cache_control("max-stale"), {"max-stale": "any"})
        self.assertEqual(parse_cache_control("max-stale, max-stale=30"), {"max-stale": 30})
        self.assertEqual(parse_cache_control("max-stale=30, max-stale"), {"max-stale": 30})
        self.assertEqual(parse_cache_control("max-stale=30, max-stale=10"), {"max-stale": 10})

    def test_no_cache_private_field_merge_and_bare_override(self):
        self.assertEqual(parse_cache_control('no-cache="A, b", no-cache="C"'),
                         {"no-cache": ["a", "b", "c"]})
        self.assertEqual(parse_cache_control('private="A", private'), {"private": True})
        self.assertEqual(parse_cache_control('private, private="A"'), {"private": True})

    def test_extension_last_wins(self):
        self.assertEqual(parse_cache_control("x-a=1, x-a=2, x-b"), {"x-a": "2", "x-b": True})

    def test_rejects_invalid(self):
        for bad in ('max-age="60', "max-age=-1", "max-age=abc", "max-age=",
                    "foo bar", "max-stale=-5", "min-fresh=1.5", 'x-a="b\\q"'):
            with self.assertRaises(CacheError, msg=bad):
                parse_cache_control(bad)
        with self.assertRaises(CacheError):
            parse_cache_control(None)


class ParseHttpDateTest(unittest.TestCase):
    def test_three_formats(self):
        self.assertEqual(parse_http_date("Sun, 06 Nov 1994 08:49:37 GMT"), GMT_1994)
        self.assertEqual(parse_http_date("Sunday, 06-Nov-94 08:49:37 GMT"), GMT_1994)
        self.assertEqual(parse_http_date("Sun Nov  6 08:49:37 1994"), GMT_1994)

    def test_two_digit_year_window(self):
        self.assertEqual(parse_http_date("Sunday, 06-Nov-69 08:49:37 GMT"),
                         parse_http_date("Thu, 06 Nov 2069 08:49:37 GMT"))
        self.assertEqual(parse_http_date("Friday, 06-Nov-70 08:49:37 GMT"),
                         parse_http_date("Fri, 06 Nov 1970 08:49:37 GMT"))

    def test_invalid(self):
        for bad in ("garbage", "Sun, 31 Nov 1994 08:49:37 GMT", "Sun, 06 Nov 1994 25:49:37 GMT", 123):
            with self.assertRaises(CacheError, msg=str(bad)):
                parse_http_date(bad)


class ETagTest(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(parse_etag('W/"a"'), (True, "a"))
        self.assertEqual(parse_etag('"a"'), (False, "a"))
        self.assertEqual(parse_etag('""'), (False, ""))
        self.assertTrue(compare_etag('W/"a"', '"a"', strong=False))
        self.assertFalse(compare_etag('W/"a"', '"a"', strong=True))
        self.assertTrue(compare_etag('"a"', '"a"', strong=True))
        self.assertFalse(compare_etag('"a"', '"b"', strong=False))

    def test_strict_validation(self):
        for bad in ('w/"a"', '"a b"', "abc", '"a"b"', '"a\tb"', '"a"b'):
            with self.assertRaises(CacheError, msg=bad):
                parse_etag(bad)


class VaryTest(unittest.TestCase):
    def test_normalization_and_multivalue(self):
        r = match_vary(
            {"Accept-Encoding": ["gzip", "br"], "Accept-Language": "zh-CN"},
            {"accept-encoding": "gzip ,  br", "accept-language": "  zh-CN  "},
            {"Vary": "Accept-Encoding, Accept-Language"},
        )
        self.assertEqual(r["vary_fields"], ["accept-encoding", "accept-language"])
        self.assertTrue(r["vary_match"])

    def test_absent_distinct_from_empty(self):
        r = match_vary({"X-A": ""}, {}, {"Vary": "X-A"})
        self.assertFalse(r["vary_match"])
        self.assertEqual(r["vary_mismatched_fields"], ["x-a"])

    def test_wildcard_forces_mismatch(self):
        r = match_vary({}, {}, {"Vary": "Accept-Encoding, *"})
        self.assertEqual(r["vary_fields"], ["*", "accept-encoding"])
        self.assertFalse(r["vary_match"])
        self.assertEqual(r["vary_mismatched_fields"], ["*"])


class AgeTest(unittest.TestCase):
    def test_clock_skew_and_delay(self):
        age = compute_age(1700000000, 1700000005, 1700000045, date_value=1699999990, age_value=12)
        self.assertEqual(age, {
            "apparent_age": 15, "response_delay": 5, "corrected_age_value": 17,
            "initial_age": 17, "resident_time": 40, "current_age": 57,
        })

    def test_missing_date_and_negative_apparent(self):
        age = compute_age(100, 110, 120, date_value=None, age_value=0)
        self.assertEqual(age["apparent_age"], 0)
        age = compute_age(100, 110, 120, date_value=999, age_value=0)
        self.assertEqual(age["apparent_age"], 0)


class PreconditionsTest(unittest.TestCase):
    RESP = {"ETag": '"v1"', "Last-Modified": "Tue, 14 Nov 2023 22:13:20 GMT"}

    def test_if_match_strong_only(self):
        r = evaluate_preconditions("PUT", {"If-Match": 'W/"v1"'}, self.RESP)
        self.assertEqual((r["proceed"], r["status"]), (False, 412))
        r = evaluate_preconditions("PUT", {"If-Match": '"v1"'}, self.RESP)
        self.assertTrue(r["proceed"])

    def test_if_match_star_and_absent_representation(self):
        r = evaluate_preconditions("PUT", {"If-Match": "*"}, self.RESP, representation_exists=False)
        self.assertEqual((r["status"], r["matched_rule"]), (412, "if-match"))

    def test_if_match_success_skips_ius(self):
        r = evaluate_preconditions("PUT", {
            "If-Match": '"v1"',
            "If-Unmodified-Since": "Tue, 14 Nov 2023 22:11:40 GMT",
            "If-None-Match": 'W/"v1"',
        }, self.RESP)
        self.assertEqual(r["evaluated"], ["if-match", "if-none-match"])
        self.assertEqual((r["status"], r["matched_rule"]), (412, "if-none-match"))

    def test_ius_412_and_invalid_ignored(self):
        r = evaluate_preconditions("PUT", {"If-Unmodified-Since": "Tue, 14 Nov 2023 22:11:40 GMT"}, self.RESP)
        self.assertEqual((r["status"], r["matched_rule"]), (412, "if-unmodified-since"))
        r = evaluate_preconditions("PUT", {"If-Unmodified-Since": "not-a-date"}, self.RESP)
        self.assertTrue(r["proceed"])
        self.assertEqual(r["evaluated"], [])

    def test_if_none_match_weak_304_vs_412(self):
        r = evaluate_preconditions("GET", {"If-None-Match": 'W/"v1"'}, self.RESP)
        self.assertEqual(r["status"], 304)
        r = evaluate_preconditions("DELETE", {"If-None-Match": 'W/"v1"'}, self.RESP)
        self.assertEqual(r["status"], 412)

    def test_if_none_match_star(self):
        r = evaluate_preconditions("GET", {"If-None-Match": "*"}, self.RESP)
        self.assertEqual(r["status"], 304)
        r = evaluate_preconditions("GET", {"If-None-Match": "*"}, self.RESP, representation_exists=False)
        self.assertTrue(r["proceed"])

    def test_ims_get_only_and_invalid_ignored(self):
        r = evaluate_preconditions("GET", {"If-Modified-Since": "Tue, 14 Nov 2023 22:13:20 GMT"}, self.RESP)
        self.assertEqual((r["status"], r["matched_rule"]), (304, "if-modified-since"))
        r = evaluate_preconditions("PUT", {"If-Modified-Since": "Tue, 14 Nov 2023 22:13:20 GMT"}, self.RESP)
        self.assertTrue(r["proceed"])
        r = evaluate_preconditions("GET", {"If-Modified-Since": "junk"}, self.RESP)
        self.assertTrue(r["proceed"])

    def test_inm_suppresses_ims(self):
        r = evaluate_preconditions("GET", {
            "If-None-Match": '"other"',
            "If-Modified-Since": "Tue, 14 Nov 2023 22:13:20 GMT",
        }, self.RESP)
        self.assertTrue(r["proceed"])
        self.assertEqual(r["evaluated"], ["if-none-match"])

    def test_etag_list_validation(self):
        with self.assertRaises(CacheError):
            evaluate_preconditions("GET", {"If-None-Match": '*, "v1"'}, self.RESP)
        with self.assertRaises(CacheError):
            evaluate_preconditions("GET", {"If-Match": ""}, self.RESP)
        with self.assertRaises(CacheError):
            evaluate_preconditions("GET", {"If-Match": '"unclosed'}, self.RESP)


class EvalCacheTest(unittest.TestCase):
    def test_shared_private_isolation(self):
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="private"))
        self.assertEqual((r["decision"], r["storable"]), ("MISS", False))
        r = run_cache(cache_type="private", now=1700000010, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="private, max-age=60"))
        self.assertEqual((r["decision"], r["storable"]), ("HIT", True))

    def test_shared_authorization_rules(self):
        s = stored(resp_cc="max-age=60", request_headers={"Authorization": "Bearer t"})
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}}, stored=s)
        self.assertFalse(r["storable"])
        for cc in ("public, max-age=60", "max-age=60, must-revalidate", "max-age=60, s-maxage=30"):
            r = run_cache(now=1700000010, request={"method": "GET", "headers": {}},
                          stored=stored(request_headers={"Authorization": "Bearer t"}, resp_cc=cc))
            self.assertTrue(r["storable"], cc)

    def test_field_scoped_strip_headers(self):
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc='max-age=60, no-cache="Set-Cookie", private="X-Token"'))
        self.assertTrue(r["storable"])
        self.assertEqual(r["strip_headers"], ["set-cookie", "x-token"])

    def test_no_store_and_request_no_store(self):
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="no-store"))
        self.assertEqual((r["decision"], r["storable"]), ("MISS", False))
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "no-store"}},
                      stored=stored())
        self.assertEqual(r["decision"], "BYPASS")

    def test_only_if_cached_gating(self):
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "only-if-cached"}},
                      stored=stored(resp_cc="private"))
        self.assertEqual((r["decision"], r["status"]), ("RETURN_504", 504))
        r = run_cache(now=1700000010,
                      request={"method": "POST", "headers": {"Cache-Control": "only-if-cached"}},
                      stored=stored())
        self.assertEqual((r["decision"], r["status"]), ("RETURN_504", 504))
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "only-if-cached"}},
                      stored=stored())
        self.assertEqual((r["decision"], r["status"]), ("RETURN_504", 504))

    def test_non_get_bypass(self):
        r = run_cache(now=1700000010, request={"method": "POST", "headers": {}}, stored=stored())
        self.assertEqual((r["decision"], r["status"]), ("BYPASS", None))

    def test_request_no_cache_and_response_no_cache(self):
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "no-cache"}},
                      stored=stored())
        self.assertEqual(r["decision"], "REVALIDATE")
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="no-cache, max-age=60"))
        self.assertEqual(r["decision"], "REVALIDATE")

    def test_request_max_age(self):
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "max-age=0"}},
                      stored=stored())
        self.assertEqual(r["decision"], "REVALIDATE")
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "max-age=5"}},
                      stored=stored())
        self.assertEqual(r["decision"], "REVALIDATE")  # current_age 10 > 5
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "max-age=30"}},
                      stored=stored())
        self.assertEqual(r["decision"], "HIT")

    def test_min_fresh_no_stale_fallback(self):
        r = run_cache(now=1700000050,
                      request={"method": "GET", "headers": {"Cache-Control": "min-fresh=20"}},
                      stored=stored())
        self.assertEqual(r["decision"], "REVALIDATE")  # remaining 10 < 20
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"Cache-Control": "min-fresh=20"}},
                      stored=stored())
        self.assertEqual(r["decision"], "HIT")

    def test_strict_freshness_boundary(self):
        r = run_cache(now=1700000060, request={"method": "GET", "headers": {}}, stored=stored())
        self.assertFalse(r["is_fresh"])  # current_age == lifetime -> stale
        self.assertEqual(r["decision"], "REVALIDATE")

    def test_stale_hit_with_max_stale(self):
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale=20"}},
                      stored=stored())
        self.assertEqual((r["decision"], r["status"]), ("STALE_HIT", 200))
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale"}},
                      stored=stored())
        self.assertEqual(r["decision"], "STALE_HIT")
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale=5"}},
                      stored=stored())
        self.assertEqual(r["decision"], "REVALIDATE")

    def test_must_revalidate_blocks_stale(self):
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale"}},
                      stored=stored(resp_cc="max-age=60, must-revalidate"))
        self.assertEqual(r["decision"], "REVALIDATE")
        r = run_cache(now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale"}},
                      stored=stored(resp_cc="max-age=60, proxy-revalidate"))
        self.assertEqual(r["decision"], "REVALIDATE")  # shared proxy-revalidate
        r = run_cache(cache_type="private", now=1700000070,
                      request={"method": "GET", "headers": {"Cache-Control": "max-stale"}},
                      stored=stored(resp_cc="max-age=60, proxy-revalidate"))
        self.assertEqual(r["decision"], "STALE_HIT")  # ignored in private cache

    def test_stale_while_revalidate(self):
        r = run_cache(now=1700000075, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="public, max-age=60, stale-while-revalidate=30",
                                    response_headers={
                                        "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
                                        "Cache-Control": "public, max-age=60, stale-while-revalidate=30",
                                        "ETag": '"swr-1"',
                                    }))
        self.assertEqual(r["decision"], "STALE_WHILE_REVALIDATE")
        self.assertTrue(r["background_revalidate"])
        self.assertEqual(r["revalidation_headers"], {"if-none-match": '"swr-1"'})
        r = run_cache(now=1700000095, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="public, max-age=60, stale-while-revalidate=30"))
        self.assertEqual(r["decision"], "REVALIDATE")  # staleness 35 >= 30

    def test_s_maxage_shared_only(self):
        r = run_cache(now=1700000050, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="max-age=10, s-maxage=120"))
        self.assertEqual((r["freshness_source"], r["freshness_lifetime"]), ("s-maxage", 120))
        self.assertEqual(r["decision"], "HIT")
        r = run_cache(cache_type="private", now=1700000050, request={"method": "GET", "headers": {}},
                      stored=stored(resp_cc="max-age=10, s-maxage=120"))
        self.assertEqual((r["freshness_source"], r["freshness_lifetime"]), ("max-age", 10))
        self.assertEqual(r["decision"], "REVALIDATE")

    def test_expires_and_invalid_expires(self):
        s = stored(resp_cc="", response_headers={
            "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
            "Expires": "Tue, 14 Nov 2023 22:14:20 GMT",
        })
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}}, stored=s)
        self.assertEqual((r["freshness_source"], r["freshness_lifetime"]), ("expires", 60))
        s = stored(resp_cc="", response_headers={
            "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
            "Expires": "0",
        })
        r = run_cache(now=1700000010, request={"method": "GET", "headers": {}}, stored=s)
        self.assertEqual((r["freshness_source"], r["freshness_lifetime"]), ("expires", 0))
        self.assertFalse(r["is_fresh"])

    def test_revalidation_headers_include_last_modified(self):
        r = run_cache(now=1700000070, request={"method": "GET", "headers": {}},
                      stored=stored(response_headers={
                          "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
                          "Cache-Control": "max-age=60",
                          "ETag": '"m1"',
                          "Last-Modified": "Tue, 14 Nov 2023 22:11:40 GMT",
                      }))
        self.assertEqual(r["decision"], "REVALIDATE")
        self.assertEqual(r["revalidation_headers"], {
            "if-none-match": '"m1"',
            "if-modified-since": "Tue, 14 Nov 2023 22:11:40 GMT",
        })

    def test_hit_with_conditional_request(self):
        r = run_cache(now=1700000010,
                      request={"method": "GET", "headers": {"If-None-Match": '"v1"'}},
                      stored=stored(response_headers={
                          "Date": "Tue, 14 Nov 2023 22:13:20 GMT",
                          "Cache-Control": "max-age=60",
                          "ETag": '"v1"',
                      }))
        self.assertEqual((r["decision"], r["status"]), ("HIT", 304))

    def test_invalid_inputs_rejected(self):
        base = {"op": "eval_cache", "cache_type": "shared", "now": 1700000010,
                "request": {"method": "GET", "headers": {}}, "stored": stored()}
        bad_cases = []
        b = dict(base, stored=stored(request_time=1700000020))  # request_time > response_time
        bad_cases.append(b)
        b = dict(base, stored=stored(status=99))
        bad_cases.append(b)
        b = dict(base, stored=stored(status=True))
        bad_cases.append(b)
        b = dict(base, stored=stored(response_headers={"Date": ["a", "b"]}))
        bad_cases.append(b)
        b = dict(base, stored=stored(response_headers={"Age": "-3"}))
        bad_cases.append(b)
        b = dict(base, stored=stored(response_headers={"ETag": "not-an-etag"}))
        bad_cases.append(b)
        b = dict(base, request={"method": "GET", "headers": {"If-Match": '*, "x"'}})
        bad_cases.append(b)
        b = dict(base, cache_type="bogus")
        bad_cases.append(b)
        for i, case in enumerate(bad_cases):
            rep = evaluate_case({"operations": [case]})
            self.assertFalse(rep["valid"], f"case {i} should be invalid")
            self.assertEqual(rep["results"], [])


class FixtureTest(unittest.TestCase):
    def test_basic_fresh(self):
        rep = evaluate_case(load_fixture("basic_fresh.json"))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["directives"], {"max-age": 60, "public": True})
        self.assertEqual(rep["results"][1]["status"], 304)
        hit = rep["results"][2]
        self.assertEqual((hit["decision"], hit["status"]), ("HIT", 200))
        self.assertEqual(hit["age"]["current_age"], 10)
        self.assertEqual(hit["remaining_freshness"], 50)

    def test_proxy_arbitration(self):
        rep = evaluate_case(load_fixture("proxy_arbitration.json"))
        self.assertTrue(rep["valid"], rep["error"])
        r = rep["results"]

        self.assertEqual(r[0]["directives"], {
            "max-age": 60, "private": ["set-cookie", "x-token"], "public": True,
            "s-maxage": 45, "x-tier": 'edge,v2"a',
        })

        hit = r[1]
        self.assertEqual((hit["decision"], hit["status"]), ("HIT", 304))
        self.assertEqual(hit["age"], {
            "apparent_age": 15, "response_delay": 5, "corrected_age_value": 17,
            "initial_age": 17, "resident_time": 40, "current_age": 57,
        })
        self.assertEqual((hit["freshness_source"], hit["freshness_lifetime"]), ("s-maxage", 80))
        self.assertTrue(hit["vary_match"])
        self.assertEqual(hit["strip_headers"], ["set-cookie"])
        self.assertEqual(hit["precondition"]["matched_rule"], "if-none-match")

        self.assertEqual((r[2]["decision"], r[2]["status"]), ("RETURN_504", 504))
        self.assertFalse(r[2]["storable"])
        self.assertEqual((r[2]["freshness_source"], r[2]["freshness_lifetime"]), ("expires", 0))

        self.assertEqual(r[3]["decision"], "REVALIDATE")
        self.assertEqual(r[3]["revalidation_headers"], {
            "if-none-match": '"m1"',
            "if-modified-since": "Tue, 14 Nov 2023 22:11:40 GMT",
        })

        self.assertEqual(r[4]["decision"], "STALE_WHILE_REVALIDATE")
        self.assertTrue(r[4]["background_revalidate"])
        self.assertEqual(r[4]["status"], 200)

        self.assertEqual(r[5]["decision"], "MISS")
        self.assertEqual(r[5]["vary_mismatched_fields"], ["*"])

        self.assertEqual((r[6]["status"], r[6]["matched_rule"]), (412, "if-none-match"))
        self.assertEqual(r[6]["evaluated"], ["if-match", "if-none-match"])

    def test_cli(self):
        res = subprocess.run(
            [sys.executable, "-B", str(ROOT / "cache_eval.py"),
             str(ROOT / "fixtures" / "basic_fresh.json"),
             str(ROOT / "fixtures" / "proxy_arbitration.json")],
            capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        reports = json.loads(res.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_fresh", "proxy_arbitration"])
        self.assertTrue(all(r["valid"] for r in reports))


if __name__ == "__main__":
    unittest.main()


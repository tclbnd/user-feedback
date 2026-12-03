"""Unit tests for the RFC 9457 probdetail implementation."""
import json
import unittest
from pathlib import Path

from probdetail import (
    ProblemError,
    build_problem_headers,
    evaluate_case,
    http_status_phrase,
    merge_problems,
    render_problem,
    render_template,
    resolve_uri_reference,
    select_locale,
    validate_json_pointer,
    validate_problem,
)

ROOT = Path(__file__).resolve().parent.parent


class FixtureTest(unittest.TestCase):
    def test_basic_validate_and_render(self):
        case = json.loads((ROOT / "fixtures/basic_problem.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(r0["problem"]["type"], "about:blank")
        self.assertEqual(r0["problem"]["title"], "Not Found")
        self.assertEqual(r0["headers"]["Content-Type"], "application/problem+json")
        r1 = report["results"][1]
        self.assertEqual(r1["resolved_language"], "en")
        self.assertEqual(r1["problem"]["status"], 403)

    def test_basic_merge(self):
        case = json.loads((ROOT / "fixtures/basic_problem.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertEqual(r2["problem"]["problem_count"], 2)
        self.assertEqual(len(r2["problem"]["errors"]), 2)

    def test_strict_fixture_is_valid_and_deterministic(self):
        case = json.loads((ROOT / "fixtures/strict_rfc9457.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual([r["op"] for r in report["results"]],
                         ["validate", "validate", "validate", "render", "render", "render", "render", "merge"])

    def test_strict_fixture_values(self):
        case = json.loads((ROOT / "fixtures/strict_rfc9457.json").read_text(encoding="utf-8"))
        results = evaluate_case(case)["results"]

        # status-only problem -> about:blank + RFC 9110 phrase; headers merged.
        p = results[0]["problem"]
        self.assertEqual(p["type"], "about:blank")
        self.assertEqual(p["title"], "Unprocessable Content")
        h = results[0]["headers"]
        self.assertEqual(h["Content-Type"], "application/problem+json")
        self.assertEqual(h["Vary"], "Accept, Accept-Encoding, X-Tenant")
        self.assertEqual(h["X-Request-Id"], "req-1, req-2")

        # ABOUT:blank normalizes; instance percent-hex and base resolution.
        p = results[1]["problem"]
        self.assertEqual(p["type"], "about:blank")
        self.assertEqual(p["title"], "Content Too Large")
        self.assertEqual(p["instance"], "https://api.example.com/v2/logs/req%2F99#step1")

        # type dot-segments removed; instance scheme/host lowercased, :80 dropped.
        p = results[2]["problem"]
        self.assertEqual(p["type"], "https://api.example.com/errors/bad-payload")
        self.assertEqual(p["instance"], "http://logs.example.com/a/c?k=1%2A")

        # Locale with partial-subtag match must not win; [value] is not re-expanded.
        r = results[3]
        self.assertEqual(r["resolved_language"], "zh-Hans-CN")
        self.assertEqual(r["problem"]["title"], "账户 {injected} 余额不足")
        self.assertEqual(r["problem"]["instance"], "https://api.example.com/v2/gateway/tx/8842")
        self.assertEqual(r["headers"]["Content-Type"], "application/problem+json")
        self.assertEqual(r["headers"]["Vary"], "Accept-Language, Origin")

        # q=0 on the exact locale; next-most specific positive range wins.
        self.assertEqual(results[4]["resolved_language"], "zh-Hant-TW")

        # q=0 on the only locale and on * -> default_locale.
        r = results[5]
        self.assertEqual(r["resolved_language"], "en")
        self.assertEqual(r["problem"]["detail"], "Retry after 30s (strict=true).")

        # about:blank render with a status.
        r = results[6]
        self.assertEqual(r["problem"]["title"], "Service Unavailable")
        self.assertEqual(r["problem"]["instance"], "https://api.example.com/incidents/503")

        # merge: dedup, header merge, 5xx -> 500.
        p = results[7]["problem"]
        self.assertEqual(p["status"], 500)
        self.assertEqual(p["problem_count"], 3)
        self.assertEqual(len(p["errors"]), 3)
        self.assertEqual(p["detail"], "3 error(s) across 3 problem(s)")
        h = results[7]["headers"]
        self.assertEqual(h["Content-Type"], "application/problem+json")
        self.assertEqual(h["Vary"], "Accept-Language, Origin")
        self.assertEqual(h["X-Region"], "cn-east, cn-north")
        self.assertEqual(h["Cache-Control"], "no-store")


class UriResolutionTest(unittest.TestCase):
    def test_rfc3986_section_5_4_examples(self):
        base = "http://a/b/c/d;p?q"
        expected = {
            "g": "http://a/b/c/g",
            "./g": "http://a/b/c/g",
            "g/": "http://a/b/c/g/",
            "/g": "http://a/g",
            "?y": "http://a/b/c/d;p?y",
            "g?y": "http://a/b/c/g?y",
            "#s": "http://a/b/c/d;p?q#s",
            "g#s": "http://a/b/c/g#s",
            ";x": "http://a/b/c/;x",
            "../g": "http://a/b/g",
            "../../g": "http://a/g",
            "../../../g": "http://a/g",
        }
        for ref, want in expected.items():
            self.assertEqual(resolve_uri_reference(ref, base), want, ref)

    def test_normalization(self):
        self.assertEqual(resolve_uri_reference("ABOUT:blank"), "about:blank")
        self.assertEqual(
            resolve_uri_reference("HTTP://Example.COM:80/a%2f?q=%2a"),
            "http://example.com/a%2F?q=%2A",
        )
        self.assertEqual(
            resolve_uri_reference("HTTPS://H:443/x"), "https://h/x"
        )
        # Non-default port retained.
        self.assertEqual(resolve_uri_reference("https://h:8443/x"), "https://h:8443/x")

    def test_relative_requires_base(self):
        with self.assertRaises(ProblemError):
            validate_problem({"type": "/relative"})

    def test_rejects_bad_references(self):
        for ref in [None, 1, "", " ", "a b", "a\x01", "a中", "a<b>", "a%zz", "a#b#c"]:
            with self.assertRaises(ProblemError):
                validate_problem({"type": ref})


class JsonPointerTest(unittest.TestCase):
    def test_valid(self):
        for pointer in ["", "/a", "/a/b", "/a~1b", "/a~0b", "/items/0/a~1b/c~0d"]:
            self.assertEqual(validate_json_pointer(pointer), pointer)

    def test_invalid(self):
        for pointer in ["a", "~", "/a~2", "/a~", 5, None]:
            with self.assertRaises(ValueError):
                validate_json_pointer(pointer)


class ValidateProblemTest(unittest.TestCase):
    def test_status_rejects_bool_string_float_and_range(self):
        for status in [True, False, "404", 404.0, 99, 600, None]:
            with self.assertRaises(ProblemError, msg=status):
                validate_problem({"status": status})
        self.assertEqual(validate_problem({"status": 599})["problem"]["status"], 599)
        self.assertEqual(validate_problem({"status": 100})["problem"]["status"], 100)

    def test_case_variant_members_rejected(self):
        for key in ["Status", "TYPE", "Title", "Detail", "Instance"]:
            with self.assertRaises(ProblemError, msg=key):
                validate_problem({key: "x"})

    def test_extension_key_rules(self):
        self.assertEqual(validate_problem({"trace_id": "t"})["problem"]["trace_id"], "t")
        for key in ["bad key", "_bad", "1bad", "b-ad", ""]:
            with self.assertRaises(ProblemError, msg=key):
                validate_problem({key: 1})

    def test_title_and_detail_types(self):
        for title in ["", "   ", None, 5]:
            with self.assertRaises(ProblemError, msg=title):
                validate_problem({"type": "https://e/x", "title": title})
        with self.assertRaises(ProblemError):
            validate_problem({"detail": None})
        self.assertEqual(validate_problem({"detail": ""})["problem"]["detail"], "")

    def test_about_blank_default_title(self):
        self.assertEqual(validate_problem({"status": 413})["problem"]["title"], "Content Too Large")
        self.assertEqual(validate_problem({"status": 422})["problem"]["title"], "Unprocessable Content")
        self.assertEqual(validate_problem({"status": 599})["problem"]["title"], "HTTP 599")
        # No default title when not about:blank.
        doc = validate_problem({"type": "https://e/x", "status": 404})["problem"]
        self.assertNotIn("title", doc)

    def test_errors_extension(self):
        out = validate_problem({"errors": [
            {"pointer": "/a~1b", "detail": "bad", "code": "E1"},
            {"parameter": "limit", "detail": "too big"},
        ]})["problem"]
        self.assertEqual(out["errors"][0]["pointer"], "/a~1b")
        self.assertEqual(out["errors"][1]["parameter"], "limit")

        invalid = [
            [], "x", [None], [{"detail": "d"}], [{"pointer": ""}],
            [{"detail": "", "pointer": ""}], [{"detail": "d", "pointer": "a"}],
            [{"detail": "d", "pointer": "/a~2"}], [{"detail": "d", "parameter": "a b"}],
            [{"detail": "d", "pointer": "", "code": ""}],
        ]
        for errors in invalid:
            with self.assertRaises(ProblemError, msg=errors):
                validate_problem({"errors": errors})

    def test_errors_items_resolve_uris(self):
        out = validate_problem(
            {"type": "https://e/", "errors": [{"detail": "d", "pointer": "", "type": "sub"}]},
            base_uri="https://e/",
        )["problem"]
        self.assertEqual(out["errors"][0]["type"], "https://e/sub")


class TemplateTest(unittest.TestCase):
    def test_scalar_rendering(self):
        self.assertEqual(
            render_template("{a}|{b}|{c}", {"a": 12, "b": True, "c": "x"}),
            "12|true|x",
        )

    def test_brace_escapes(self):
        self.assertEqual(render_template("{{x}} {a}", {"a": "y"}), "{x} y")

    def test_no_secondary_expansion(self):
        self.assertEqual(render_template("{a}", {"a": "{b} {c}"}), "{b} {c}")

    def test_unsafe_or_missing(self):
        cases = [
            ("{a.b}", {"a": 1}), ("{a[0]}", {"a": [1]}), ("{x:10}", {"x": 1}),
            ("{", {}), ("}", {}), ("{a", {}), ("a}", {}),
            ("{missing}", {}), ("{a}", {"a": None}), ("{a}", {"a": [1]}),
            ("{a}", {"a": {"b": 1}}), ("{0}", {"0": 1}),
        ]
        for template, params in cases:
            with self.assertRaises(ProblemError, msg=(template, params)):
                render_template(template, params)


class LocaleTest(unittest.TestCase):
    LOCALES = {"en": 0, "zh-Hans": 1, "zh-Hans-CN": 2, "zh-Hant": 3, "fr-FR": 4}

    def test_negotiation(self):
        pairs = [
            (None, "en"),
            ("", "en"),
            ("zh-Ha;q=1.0, zh-Hans;q=0.9, en;q=0.5", "zh-Hans"),
            ("zh-Hans-CN;q=0, zh-Hans;q=0.9, zh-Hant;q=0.7", "zh-Hans"),
            ("fr-FR;q=0, *;q=0", "en"),
            ("fr-FR;q=0, *;q=0.8", "en"),
            ("*;q=0.9, en;q=0.5", "zh-Hans"),
            # ``de``/``fr-FR`` are not selectable: de is absent and fr-FR is
            # zeroed, so negotiation falls back to the default locale.
            ("fr-FR;q=0, de;q=1", "en"),
            ("de;q=bad, en;q=0.5", "en"),
            ("en;q=0.5, en;q=0.500", "en"),
        ]
        for header, want in pairs:
            # ``de`` is absent from the catalog, so it falls back to default.
            self.assertEqual(select_locale(header, self.LOCALES, "en"), want, header)

    def test_specificity_beats_shorter_range(self):
        self.assertEqual(
            select_locale("zh-Hans;q=0.1, zh-Hans-CN;q=0.9", self.LOCALES, "en"),
            "zh-Hans-CN",
        )


class RenderTest(unittest.TestCase):
    CATALOG = {
        "https://e/errors/oob": {
            "default_status": 403,
            "default_locale": "en",
            "locales": {
                "en": {"title": "Credit {account}", "detail": "cost {cost}"},
                "zh-Hans-CN": {"title": "余额 {account} 不足", "detail": "费用 {cost}"},
            },
        }
    }

    def test_catalog_normalization_and_duplicate(self):
        out = render_problem(
            {"type": "../errors/oob", "params": {"account": "a", "cost": 1}},
            {"../errors/oob": RenderTest.CATALOG["https://e/errors/oob"]},
            base_uri="https://e/v1/",
        )
        self.assertEqual(out["problem"]["type"], "https://e/errors/oob")
        self.assertEqual(out["problem"]["title"], "Credit a")

    def test_duplicate_normalized_catalog_keys_rejected(self):
        cat = {
            "https://e/a": self.CATALOG["https://e/errors/oob"],
            "https://E/a": self.CATALOG["https://e/errors/oob"],
        }
        with self.assertRaises(ProblemError):
            render_problem({"type": "https://e/a"}, cat)

    def test_extension_override_blocked(self):
        for key in ["Type", "status", "title"]:
            with self.assertRaises(ProblemError, msg=key):
                render_problem(
                    {"type": "https://e/errors/oob", "params": {"account": "a", "cost": 1},
                     "extensions": {key: "x"}},
                    self.CATALOG,
                )

    def test_about_blank_requires_status(self):
        with self.assertRaises(ProblemError):
            render_problem({"type": "about:blank"}, {})
        out = render_problem({"type": "about:blank", "status": 503}, {})
        self.assertEqual(out["problem"]["title"], "Service Unavailable")
        self.assertEqual(out["resolved_language"], "en")
        self.assertEqual(out["headers"]["Content-Type"], "application/problem+json")

    def test_unknown_type_rejected(self):
        with self.assertRaises(ProblemError):
            render_problem({"type": "https://e/nope"}, self.CATALOG)

    def test_catalog_validation(self):
        bad = [
            {"https://e/a": {"default_locale": "fr", "locales": {"en": {"title": "t"}}}},
            {"https://e/a": {"default_locale": "en", "locales": {}}},
            {"https://e/a": {"default_locale": "en", "locales": {"en": {"title": ""}}}},
            {"https://e/a": {"default_locale": "en", "locales": {"en": {"title": "t", "detail": None}}}},
            {"https://e/a": {"default_locale": "en", "default_status": "x",
                            "locales": {"en": {"title": "t"}}}},
        ]
        for cat in bad:
            with self.assertRaises(ProblemError, msg=cat):
                render_problem({"type": "https://e/a"}, cat)

    def test_missing_param_fails(self):
        with self.assertRaises(ProblemError):
            render_problem(
                {"type": "https://e/errors/oob", "params": {"account": "a"}}, self.CATALOG
            )


class HeaderTest(unittest.TestCase):
    def test_title_kebab_and_sort(self):
        h = build_problem_headers({"x-request-id": "1", "cache-control": "no-store"})
        self.assertEqual(list(h), ["Cache-Control", "Content-Type", "X-Request-Id"])

    def test_content_type_locked(self):
        h = build_problem_headers({"content-type": "text/html", "Content-Type": "text/plain"})
        self.assertEqual(h["Content-Type"], "application/problem+json")

    def test_duplicates_and_lists(self):
        h = build_problem_headers({
            "vary": "accept, accept-encoding",
            "VARY": "Accept, X-Tenant",
            "x-request-id": ["req-1", "req-1, req-2"],
        })
        self.assertEqual(h["Vary"], "Accept, Accept-Encoding, X-Tenant")
        self.assertEqual(h["X-Request-Id"], "req-1, req-2")

    def test_invalid_header_name(self):
        for name in ["bad name", "bad\tname", "", "a\nb"]:
            with self.assertRaises(ProblemError, msg=name):
                build_problem_headers({name: "x"})

    def test_render_adds_content_language_and_vary(self):
        h = build_problem_headers({"vary": "origin"}, content_language="en", vary=["Accept-Language"])
        self.assertEqual(h["Content-Language"], "en")
        self.assertEqual(h["Vary"], "Origin, Accept-Language")


class MergeTest(unittest.TestCase):
    def test_status_derivation(self):
        one = lambda s: {"problems": [{"type": "https://e/x", "title": "t", "status": s}]}
        two = lambda a, b: {"problems": [
            {"type": "https://e/x", "title": "t", "status": a},
            {"type": "https://e/y", "title": "t", "status": b},
        ]}
        self.assertEqual(merge_problems(one(404), "https://e/")["problem"]["status"], 404)
        self.assertEqual(merge_problems(two(400, 404), "https://e/")["problem"]["status"], 400)
        self.assertEqual(merge_problems(two(400, 502), "https://e/")["problem"]["status"], 500)
        self.assertEqual(merge_problems(two(404, 503), "https://e/")["problem"]["status"], 500)

    def test_empty_problems_rejected(self):
        with self.assertRaises(ProblemError):
            merge_problems({"problems": []})
        with self.assertRaises(ProblemError):
            merge_problems({})

    def test_dedup_and_fallback_entry(self):
        spec = {"problems": [
            {"type": "https://e/v", "title": "V", "status": 422,
             "errors": [{"pointer": "/a", "detail": "d", "code": "C"},
                        {"pointer": "/a", "detail": "d", "code": "C"}]},
            {"type": "https://e/t", "title": "T", "status": 504, "detail": "timeout"},
        ]}
        out = merge_problems(spec, "https://e/")["problem"]
        self.assertEqual(out["status"], 500)
        self.assertEqual(len(out["errors"]), 2)
        self.assertEqual(out["errors"][1]["pointer"], "")
        self.assertEqual(out["errors"][1]["detail"], "timeout")
        self.assertEqual(out["errors"][1]["type"], "https://e/t")

    def test_headers_from_subs_and_extras(self):
        spec = {"problems": [{"type": "https://e/x", "title": "t", "status": 400}],
                "sub_headers": [
                    {"content-type": "text/html", "vary": "Accept-Language", "x-region": "cn-east"},
                    {"vary": "accept-language, origin", "x-region": "cn-east, cn-north"},
                ],
                "extra_headers": {"cache-control": "no-store"}}
        h = merge_problems(spec, "https://e/")["headers"]
        self.assertEqual(h["Content-Type"], "application/problem+json")
        self.assertEqual(h["Vary"], "Accept-Language, Origin")
        self.assertEqual(h["X-Region"], "cn-east, cn-north")
        self.assertEqual(h["Cache-Control"], "no-store")


class CaseDriverTest(unittest.TestCase):
    def test_invalid_case_reports_error(self):
        report = evaluate_case({"name": "bad", "operations": [{"op": "validate",
                                                              "problem": {"status": 700}}]})
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertTrue(report["error"])

    def test_bad_shape(self):
        self.assertFalse(evaluate_case({"operations": "x"}, default_name="n")["valid"])
        self.assertFalse(evaluate_case(None)["valid"])

    def test_unknown_op(self):
        self.assertFalse(evaluate_case({"operations": [{"op": "nope"}]})["valid"])


if __name__ == "__main__":
    unittest.main()


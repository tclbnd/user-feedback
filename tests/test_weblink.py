"""Comprehensive unittest suite for the weblink RFC 8288 implementation."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from weblink import (
    LinkParseError,
    build_link_index,
    decode_ext_value,
    encode_ext_value,
    evaluate_case,
    normalize_rel,
    normalize_rel_set,
    parse_link_headers,
    parse_raw_links,
    query_links,
    resolve_uri,
    serialize_links,
)

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.example.com/v1/items/42"


class BasicFixtureTest(unittest.TestCase):
    def _report(self, fixture):
        case = json.loads((ROOT / "fixtures" / fixture).read_text(encoding="utf-8"))
        return evaluate_case(case)

    def test_basic_parse_and_index(self):
        report = self._report("basic_links.json")
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(len(r0["links"]), 2)
        self.assertEqual(
            r0["links"][0]["target"],
            "https://api.example.com/v1/items?page=2",
        )
        self.assertEqual(r0["links"][0]["rels"], ["next"])
        self.assertEqual(r0["links"][1]["rels"], ["last"])
        self.assertIn("last", r0["index"]["by_rel"])
        self.assertIn("next", r0["index"]["by_rel"])
        self.assertEqual(
            r0["index"]["by_context"][
                "https://api.example.com/v1/items?page=1"
            ][1]["target"],
            "https://api.example.com/v1/items?page=9",
        )

    def test_basic_query(self):
        report = self._report("basic_links.json")
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["count"], 1)
        self.assertEqual(
            r1["links"][0]["target"],
            "https://api.example.com/v1/items?page=9",
        )


class TokenizerIsolationTest(unittest.TestCase):
    def test_commas_semicolons_quotes_and_spaces_inside_uri_ref(self):
        raw = parse_raw_links(
            "<https://x.test/a,b;c d?e=f&g=\"h\">; rel=next"
        )
        self.assertEqual(len(raw), 1)
        self.assertEqual(
            raw[0]["raw_target"],
            "https://x.test/a,b;c d?e=f&g=\"h\"",
        )
        self.assertEqual(raw[0]["params"], [("rel", "next")])

    def test_multiple_links_with_special_chars_in_first_target(self):
        raw = parse_raw_links(
            "<../search?q=a,b;c&tag=1>; rel=next, </other>; rel=prev"
        )
        self.assertEqual(len(raw), 2)
        self.assertEqual(raw[0]["raw_target"], "../search?q=a,b;c&tag=1")
        self.assertEqual(raw[1]["raw_target"], "/other")

    def test_multi_header_list_merge_order(self):
        raw = parse_raw_links(["</a>; rel=next", "</b>; rel=prev"])
        self.assertEqual([r["raw_target"] for r in raw], ["/a", "/b"])

    def test_empty_comma_elements_are_skipped(self):
        raw = parse_raw_links(" , </a>; rel=next, , </b>; rel=last, ")
        self.assertEqual([r["raw_target"] for r in raw], ["/a", "/b"])

    def test_header_type_validation(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links(123)
        with self.assertRaises(LinkParseError):
            parse_raw_links(["ok", 5])

    def test_unclosed_uri_ref(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links("</a; rel=next")

    def test_missing_opening_bracket(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links("/a; rel=next")

    def test_nested_bracket_rejected(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links("</a<b>; rel=next")

    def test_empty_uri_ref_rejected(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links("<>; rel=next")

    def test_unterminated_quoted_string(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links('</a>; title="oops')

    def test_quoted_string_escapes(self):
        raw = parse_raw_links(r'</a>; rel=next; title="a\"b\\c"')
        title = dict(raw[0]["params"])["title"]
        self.assertEqual(title, 'a"b\\c')

    def test_valueless_and_empty_parameters(self):
        raw = parse_raw_links("</a>; rel=next; crossorigin; x-empty=")
        params = dict(raw[0]["params"])
        self.assertEqual(params["crossorigin"], "")
        self.assertEqual(params["x-empty"], "")

    def test_parameter_names_are_lowercased(self):
        raw = parse_raw_links("</a>; REL=next; HrEfLaNg=en")
        names = [name for name, _ in raw[0]["params"]]
        self.assertEqual(names, ["rel", "hreflang"])

    def test_dangling_semicolon_rejected(self):
        with self.assertRaises(LinkParseError):
            parse_raw_links("</a>; rel=next;")

    def test_garbage_after_parameter_rejected(self):
        # A bare value may not contain a comma/quote; those must be quoted.
        with self.assertRaises(LinkParseError):
            parse_raw_links('</a>; rel=next"prev"')


class DuplicateAttributePolicyTest(unittest.TestCase):
    def test_single_valued_first_wins(self):
        links = parse_link_headers(
            "</a>; rel=next; rel=prev; anchor=#a; anchor=#b; "
            'media=screen; media=print; title="One"; title="Two"; '
            'type=application/json; type=text/plain',
            BASE,
        )
        lk = links[0]
        self.assertEqual(lk["rels"], ["next"])
        self.assertEqual(lk["context"], BASE + "#a")
        self.assertEqual(lk["media"], "screen")
        self.assertEqual(lk["title"], "One")
        self.assertEqual(lk["type"], "application/json")

    def test_hreflang_and_extensions_keep_all_values(self):
        links = parse_link_headers(
            "</a>; rel=next; hreflang=zh; hreflang=en-US; "
            "x-tag=alpha; x-tag=beta; crossorigin",
            BASE,
        )
        lk = links[0]
        self.assertEqual(lk["hreflang"], ["zh", "en-US"])
        self.assertEqual(lk["extensions"]["x-tag"], ["alpha", "beta"])
        self.assertEqual(lk["extensions"]["crossorigin"], [""])

    def test_title_star_first_wins_and_takes_precedence(self):
        links = parse_link_headers(
            "</a>; rel=next; title=Fallback; "
            "title*=UTF-8''%E4%B8%AD; title*=UTF-8''Ignored",
            BASE,
        )
        self.assertEqual(links[0]["title"], "中")
        self.assertEqual(links[0]["title_lang"], None)


class RelationNormalizationTest(unittest.TestCase):
    def test_registered_relations_lowercased(self):
        self.assertEqual(normalize_rel("NEXT"), "next")
        self.assertEqual(normalize_rel("Edit-Media"), "edit-media")
        self.assertEqual(normalize_rel("v1.2"), "v1.2")

    def test_extension_relation_uris_keep_case(self):
        ext = "https://example.com/rels/AuditLog"
        self.assertEqual(normalize_rel(ext), ext)
        self.assertEqual(normalize_rel("urn:example:Custom"), "urn:example:Custom")

    def test_whitespace_split_and_dedup_preserves_order(self):
        self.assertEqual(
            normalize_rel_set("NEXT\t preload  next   preload"),
            ["next", "preload"],
        )

    def test_empty_rel_discards_link(self):
        links = parse_link_headers("</a>; title=NoRel", BASE)
        self.assertEqual(links, [])
        links = parse_link_headers('</a>; rel="   "; title=Blank', BASE)
        self.assertEqual(links, [])

    def test_mixed_registered_and_extension_rels(self):
        links = parse_link_headers(
            '</a>; rel="NEXT https://example.com/rels/AuditLog"',
            BASE,
        )
        self.assertEqual(
            links[0]["rels"],
            ["next", "https://example.com/rels/AuditLog"],
        )


class ExtValueCodecTest(unittest.TestCase):
    def test_decode_utf8_with_language(self):
        self.assertEqual(
            decode_ext_value("UTF-8'zh-Hans'%E4%B8%8B%E4%B8%80%E9%A1%B5%20+1"),
            ("下一页 +1", "zh-Hans"),
        )

    def test_decode_empty_language_returns_none_tag(self):
        self.assertEqual(decode_ext_value("UTF-8''%E4%B8%AD"), ("中", None))

    def test_plus_is_literal(self):
        self.assertEqual(decode_ext_value("UTF-8''a+b"), ("a+b", None))

    def test_iso_8859_1_charset(self):
        self.assertEqual(
            decode_ext_value("ISO-8859-1'en'%E9"), ("\xe9", "en")
        )

    def test_unsupported_charset_returns_none(self):
        self.assertIsNone(decode_ext_value("UTF-16''%00"))

    def test_bad_quote_count_returns_none(self):
        self.assertIsNone(decode_ext_value("UTF-8'%E4"))
        self.assertIsNone(decode_ext_value("UTF-8''a'b"))

    def test_bad_percent_escape_returns_none(self):
        self.assertIsNone(decode_ext_value("UTF-8''%ZZ"))
        self.assertIsNone(decode_ext_value("UTF-8''%E4"))

    def test_invalid_byte_sequence_returns_none(self):
        self.assertIsNone(decode_ext_value("UTF-8''%FF"))

    def test_non_attr_character_returns_none(self):
        self.assertIsNone(decode_ext_value("UTF-8''a b"))

    def test_malformed_title_star_falls_back_to_title(self):
        links = parse_link_headers(
            '</a>; rel=next; title="Plain"; title*=UTF-8\'\'%ZZ',
            BASE,
        )
        self.assertEqual(links[0]["title"], "Plain")
        self.assertIsNone(links[0]["title_lang"])

    def test_encode_roundtrip(self):
        text = "章节 1+A"
        encoded = encode_ext_value(text)
        self.assertEqual(encoded, "%E7%AB%A0%E8%8A%82%201+A")
        decoded = decode_ext_value("UTF-8'zh'" + encoded)
        self.assertEqual(decoded, (text, "zh"))


class UriResolutionTest(unittest.TestCase):
    def test_dot_segments_removed(self):
        self.assertEqual(
            resolve_uri("https://h/v1/items/42", "../search?q=a"),
            "https://h/v1/search?q=a",
        )
        self.assertEqual(
            resolve_uri("https://h/a/b/c", "../../x"),
            "https://h/x",
        )
        self.assertEqual(
            resolve_uri("https://h/a/b/c", "./x/../y"),
            "https://h/a/b/y",
        )

    def test_absolute_target_kept(self):
        self.assertEqual(
            resolve_uri(BASE, "https://other.example/path"),
            "https://other.example/path",
        )

    def test_scheme_relative_reference(self):
        self.assertEqual(
            resolve_uri("https://h/a/b", "//cdn.example/x"),
            "https://cdn.example/x",
        )

    def test_query_only_and_fragment_only_references(self):
        self.assertEqual(
            resolve_uri("https://h/a/b?x=1", "?y=2"),
            "https://h/a/b?y=2",
        )
        self.assertEqual(
            resolve_uri("https://h/a/b", "#frag"),
            "https://h/a/b#frag",
        )

    def test_base_itself_is_normalized(self):
        self.assertEqual(
            resolve_uri("https://h/a/./b/../c", ""),
            "https://h/a/c",
        )

    def test_target_resolves_against_base_not_anchor(self):
        links = parse_link_headers(
            "</x>; rel=next; anchor=#sec",
            "https://h/a/b",
        )
        self.assertEqual(links[0]["target"], "https://h/x")
        self.assertEqual(links[0]["context"], "https://h/a/b#sec")

    def test_anchor_relative_resolution_and_override(self):
        links = parse_link_headers(
            "</x>; rel=next; anchor=../other#z",
            "https://h/a/b/c",
        )
        self.assertEqual(links[0]["context"], "https://h/a/other#z")

    def test_invalid_base_rejected(self):
        with self.assertRaises(LinkParseError):
            resolve_uri("not-absolute", "/x")
        with self.assertRaises(LinkParseError):
            parse_link_headers("</a>; rel=next", "/relative/base")
        with self.assertRaises(LinkParseError):
            parse_link_headers("</a>; rel=next", "")


class IndexAndQueryTest(unittest.TestCase):
    def setUp(self):
        self.links = parse_link_headers(
            [
                "</v1/items/a>; rel=Preload; anchor=#p1",
                "</v1/items/b>; rel=\"preload next\"; anchor=#p2",
                "</v1/items/c>; rel=last",
            ],
            BASE,
        )

    def test_index_keys_sorted_and_order_preserved(self):
        index = build_link_index(self.links)
        self.assertEqual(list(index["by_rel"]), ["last", "next", "preload"])
        self.assertEqual(
            [entry["index"] for entry in index["by_rel"]["preload"]],
            [0, 1],
        )
        contexts = list(index["by_context"])
        self.assertEqual(
            contexts,
            sorted([
                BASE + "#p1",
                BASE + "#p2",
                BASE,
            ]),
        )

    def test_query_normalizes_rel_and_resolves_context(self):
        matched = query_links(self.links, BASE, rel="PRELOAD")
        self.assertEqual(
            [lk["target"] for lk in matched],
            [
                "https://api.example.com/v1/items/a",
                "https://api.example.com/v1/items/b",
            ],
        )
        one = query_links(self.links, BASE, rel="preload", context="#p1")
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0]["context"], BASE + "#p1")

    def test_query_without_filters_returns_all(self):
        self.assertEqual(len(query_links(self.links, BASE)), 3)


class SerializationTest(unittest.TestCase):
    def test_canonical_parameter_order_and_anchor_omission(self):
        links = parse_link_headers(
            '<../next>; rel="Next https://example.com/rels/Custom"; '
            'anchor="#sec"; title*=UTF-8\'zh\'%E7%AB%A0%E8%8A%82+1; '
            'hreflang=zh; hreflang=en; crossorigin; x-k="a;b"',
            BASE,
        )
        header = serialize_links(links, base_url=BASE)
        self.assertEqual(
            header,
            '<https://api.example.com/v1/next>; '
            'rel="next https://example.com/rels/Custom"; '
            'anchor="https://api.example.com/v1/items/42#sec"; '
            'hreflang=zh; hreflang=en; '
            "title*=UTF-8'zh'%E7%AB%A0%E8%8A%82+1; "
            'crossorigin; x-k="a;b"',
        )

    def test_anchor_omitted_when_equal_to_normalized_base(self):
        links = parse_link_headers(
            "</v1/items/a>; rel=next; type=application/json", BASE
        )
        header = serialize_links(links, base_url=BASE)
        self.assertNotIn("anchor", header)
        self.assertEqual(
            header,
            '<https://api.example.com/v1/items/a>; rel="next"; '
            'type="application/json"',
        )

    def test_ascii_title_uses_quoted_string(self):
        links = parse_link_headers('</a>; rel=next; title="Next Page"', BASE)
        header = serialize_links(links, base_url=BASE)
        self.assertIn('title="Next Page"', header)
        self.assertNotIn("title*", header)

    def test_non_ascii_title_promoted_to_ext_value(self):
        links = parse_link_headers('</a>; rel=next; title="下一页"', BASE)
        header = serialize_links(links, base_url=BASE)
        self.assertIn("title*=UTF-8''%E4%B8%8B%E4%B8%80%E9%A1%B5", header)

    def test_extension_sorting_token_and_quoted_values(self):
        links = parse_link_headers(
            '</v1/items/a>; rel=next; z-last=tok; a-first="x y"; flag',
            BASE,
        )
        header = serialize_links(links, base_url=BASE)
        # Extension parameters are emitted in sorted key order; token values
        # stay bare while values containing spaces are quoted.
        self.assertTrue(
            header.endswith('; a-first="x y"; flag; z-last=tok'),
            header,
        )

    def test_serialize_plain_link_dicts(self):
        header = serialize_links(
            [{"target": "https://h/a", "rels": ["next"]}],
            base_url="https://h/base",
        )
        self.assertEqual(header, '<https://h/a>; rel="next"')

    def test_serialize_rejects_missing_target_or_rel(self):
        with self.assertRaises(LinkParseError):
            serialize_links([{"rels": ["next"]}])
        with self.assertRaises(LinkParseError):
            serialize_links([{"target": "https://h/a"}])
        with self.assertRaises(LinkParseError):
            serialize_links("not-a-list")


class StrictFixtureTest(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        case = json.loads(
            (ROOT / "fixtures" / "strict_rfc8288.json").read_text(
                encoding="utf-8"
            )
        )
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        results = report["results"]

        first = results[0]["links"][0]
        self.assertEqual(
            first["target"],
            "https://api.example.com/v1/search?q=a,b;c&tag=1",
        )
        self.assertEqual(
            first["rels"],
            ["next", "https://example.com/rels/AuditLog"],
        )
        self.assertEqual(first["title"], "下一页 +1")
        self.assertEqual(first["title_lang"], "zh-Hans")
        self.assertEqual(first["hreflang"], ["zh", "en-US"])
        self.assertEqual(first["extensions"]["x-tag"], ["alpha", "beta"])
        self.assertEqual(len(results[0]["links"]), 1)  # no-rel link dropped

        second = results[1]["links"][0]
        self.assertEqual(second["media"], "screen")  # first media wins
        self.assertEqual(second["context"], BASE + "#summary")

        query = results[2]
        self.assertEqual(query["count"], 1)
        self.assertEqual(query["links"][0]["context"], BASE + "#part1")

        serialized = results[3]["header"]
        self.assertIn(
            "title*=UTF-8'zh'%E7%AB%A0%E8%8A%82+1", serialized
        )
        self.assertIn('rel="next https://example.com/rels/Custom"', serialized)


class EvaluateCaseErrorTest(unittest.TestCase):
    def _invalid(self, case):
        report = evaluate_case(case)
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIsInstance(report["error"], str)
        return report

    def test_non_object_case(self):
        self._invalid([])

    def test_missing_operations(self):
        self._invalid({"name": "x"})

    def test_unknown_op(self):
        self._invalid({"operations": [{"op": "frobnicate"}]})

    def test_invalid_headers_type(self):
        self._invalid({
            "operations": [
                {"op": "parse", "headers": 7, "base_url": BASE}
            ]
        })

    def test_missing_and_relative_base_url(self):
        self._invalid({
            "operations": [{"op": "parse", "headers": "</a>; rel=next"}]
        })
        self._invalid({
            "operations": [
                {"op": "parse", "headers": "</a>; rel=next", "base_url": "/r"}
            ]
        })

    def test_syntax_error_surfaces(self):
        report = self._invalid({
            "operations": [
                {"op": "parse", "headers": "</a; rel=next", "base_url": BASE}
            ]
        })
        self.assertIn("uri-ref", report["error"])

    def test_serialize_links_must_be_list(self):
        self._invalid({
            "operations": [{"op": "serialize", "links": {"target": "/a"}}]
        })


class CliSmokeTest(unittest.TestCase):
    def test_cli_runs_both_fixtures_with_zero_exit(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "link_check.py"),
                str(ROOT / "fixtures" / "basic_links.json"),
                str(ROOT / "fixtures" / "strict_rfc8288.json"),
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 0)
        reports = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual([r["name"] for r in reports], [
            "basic_links",
            "strict_rfc8288",
        ])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_cli_without_args_returns_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "link_check.py")],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()


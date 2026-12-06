import unittest

from rdfturtle import parse
from rdfturtle.engine import resolve_iri, valid_absolute_iri


class PreviewTests(unittest.TestCase):
    def test_absolute_statement(self):
        self.assertEqual(parse('<urn:s> <urn:p> "draft" .'), (['<urn:s> <urn:p> "draft" .'], []))

    def test_prefixed_statement(self):
        triples, diagnostics = parse("@prefix x: <urn:k:> .\nx:s x:p x:o .")
        self.assertEqual(diagnostics, [])
        self.assertEqual(triples, ["<urn:k:s> <urn:k:p> <urn:k:o> ."])

    def test_comment_only_document(self):
        self.assertEqual(parse("# empty\n"), ([], []))


class GrammarTests(unittest.TestCase):
    def test_empty_and_whitespace(self):
        self.assertEqual(parse(""), ([], []))
        self.assertEqual(parse("  # hi\n\n\t"), ([], []))

    def test_statement_spans_multiple_lines(self):
        triples, diags = parse("<urn:s>\n  <urn:p>\n    <urn:o> .")
        self.assertEqual(diags, [])
        self.assertEqual(triples, ["<urn:s> <urn:p> <urn:o> ."])

    def test_predicate_object_lists_and_blank_nodes(self):
        triples, diags = parse(
            "@prefix x: <urn:k:> .\n"
            "[ x:label \"案头\" ; x:child [] ;;; ] x:list ( x:A ( x:B ) ) ; "
            "x:seen _:key, _:key ;; .\n_:key x:seen () .")
        self.assertEqual(diags, [])
        self.assertEqual(len(triples), 11)
        # Blank node numbering follows first syntactic encounter.
        self.assertIn('<_:b0> <urn:k:label> "案头" .', triples)
        self.assertIn('<_:b0> <urn:k:child> <_:b1> .', triples)
        self.assertIn('<_:b0> <urn:k:list> <_:b2> .', triples)
        self.assertIn('<_:b0> <urn:k:seen> <_:b5> .', triples)
        self.assertIn(
            '<_:b2> <http://www.w3.org/1999/02/22-rdf-syntax-ns#first> <urn:k:A> .',
            triples)
        self.assertIn(
            '<_:b3> <http://www.w3.org/1999/02/22-rdf-syntax-ns#rest> '
            '<http://www.w3.org/1999/02/22-rdf-syntax-ns#nil> .', triples)
        self.assertIn('<_:b5> <urn:k:seen> '
                      '<http://www.w3.org/1999/02/22-rdf-syntax-ns#nil> .',
                      triples)
        # Sorted by code point and deduplicated.
        self.assertEqual(triples, sorted(set(triples)))

    def test_blank_label_reuse(self):
        triples, diags = parse("_:a <urn:p> _:b .\n_:b <urn:q> _:a .")
        self.assertEqual(diags, [])
        self.assertEqual(triples, [
            "<_:b0> <urn:p> <_:b1> .",
            "<_:b1> <urn:q> <_:b0> .",
        ])

    def test_empty_collection_is_nil(self):
        triples, diags = parse(
            "@prefix x: <urn:k:> .\nx:s x:p () .")
        self.assertEqual(diags, [])
        self.assertEqual(
            triples,
            ["<urn:k:s> <urn:k:p> "
             "<http://www.w3.org/1999/02/22-rdf-syntax-ns#nil> ."])

    def test_literal_forms(self):
        source = (
            "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
            '<urn:s> <urn:p> 1, -0.50, +1.e-2, false, "稿"@ZH-hAnt-TW, '
            '"plain"^^xsd:string, """multi\nline""" .')
        triples, diags = parse(source)
        self.assertEqual(diags, [])
        joined = "\n".join(triples)
        self.assertIn('"1"^^<http://www.w3.org/2001/XMLSchema#integer>', joined)
        self.assertIn('"-0.50"^^<http://www.w3.org/2001/XMLSchema#decimal>',
                      joined)
        self.assertIn('"+1.e-2"^^<http://www.w3.org/2001/XMLSchema#double>',
                      joined)
        self.assertIn('"false"^^<http://www.w3.org/2001/XMLSchema#boolean>',
                      joined)
        self.assertIn('"稿"@zh-hant-tw', joined)
        self.assertIn('"plain"^^<http://www.w3.org/2001/XMLSchema#string>',
                      joined)
        self.assertIn('"multi\\nline"', joined)

    def test_escapes_in_strings_and_iris(self):
        triples, diags = parse(
            '<urn:s> <urn:p> "a\\tb\\n\\\\\\"\\u00e9\\U0001F4DA" .')
        self.assertEqual(diags, [])
        self.assertEqual(
            triples,
            ['<urn:s> <urn:p> "a\\tb\\n\\\\\\"é📚" .'])

    def test_ntriples_control_character_escaping(self):
        source = (
            '<urn:s> <urn:p> '
            '"tab\\there\\nline\\rcr\\\\q\\"back\\u007f\\u0001" .')
        triples, diags = parse(source)
        self.assertEqual(diags, [])
        self.assertEqual(
            triples,
            ['<urn:s> <urn:p> '
             '"tab\\there\\nline\\rcr\\\\q\\"back\\u007F\\u0001" .'])

    def test_output_is_deterministic_and_sorted(self):
        source = ("@prefix x: <urn:k:> .\n"
                  "x:z x:p 1 .\nx:a x:p 2 .\nx:m x:p 3 .")
        first, diags = parse(source)
        self.assertEqual(diags, [])
        second, _ = parse(source)
        self.assertEqual(first, second)
        self.assertEqual(first, sorted(first))
        # Both lines start with '<'; the second character '_' (U+005F)
        # sorts before 'u' (U+0075), so the blank node line comes first.
        triples, _ = parse(
            "_:b <urn:p> <urn:z> .\n<urn:a> <urn:p> <urn:b> .")
        self.assertEqual(triples, sorted(triples))
        self.assertEqual(triples[0], "<_:b0> <urn:p> <urn:z> .")
        self.assertEqual(triples[1], "<urn:a> <urn:p> <urn:b> .")

    def test_escaped_prefixed_name(self):
        triples, diags = parse(
            "@prefix x: <urn:k:> .\nx:s x:name\\-v\\.end\\/part\\%2F x:o .")
        self.assertEqual(diags, [])
        self.assertEqual(
            triples,
            ["<urn:k:s> <urn:k:name-v.end/part%2F> <urn:k:o> ."])

    def test_sparql_style_directives(self):
        source = (
            "BASE <http://e/a/b>\nPREFIX x: <urn:k:>\n"
            "<x> x:p <y> .")
        triples, diags = parse(source)
        self.assertEqual(diags, [])
        self.assertEqual(
            triples,
            ["<http://e/a/x> <urn:k:p> <http://e/a/y> ."])

    def test_empty_prefix(self):
        triples, diags = parse("@prefix : <urn:k:> .\n:s :p :o .")
        self.assertEqual(diags, [])
        self.assertEqual(triples, ["<urn:k:s> <urn:k:p> <urn:k:o> ."])

    def test_trailing_dot_is_statement_end(self):
        triples, diags = parse(
            "@prefix x: <urn:k:> .\nx:s x:p x:o .\nx:a x:b x:c.d .")
        self.assertEqual(diags, [])
        self.assertEqual(triples, [
            "<urn:k:a> <urn:k:b> <urn:k:c.d> .",
            "<urn:k:s> <urn:k:p> <urn:k:o> .",
        ])


class IriResolutionTests(unittest.TestCase):
    BASE = "https://kb.example/area/page?old#f"

    def test_rfc3986_examples(self):
        self.assertEqual(
            resolve_iri(self.BASE, "foo"),
            "https://kb.example/area/foo")
        self.assertEqual(
            resolve_iri("https://kb.example/area/page", "../review?ok"),
            "https://kb.example/review?ok")
        self.assertEqual(
            resolve_iri("https://kb.example/review?ok", "./next#"),
            "https://kb.example/next#")
        self.assertEqual(
            resolve_iri("https://kb.example/a/b", "#frag"),
            "https://kb.example/a/b#frag")
        # An empty reference keeps every base component, including fragment.
        self.assertEqual(
            resolve_iri("https://kb.example/r?q#old", ""),
            "https://kb.example/r?q#old")
        # A fragment-only reference replaces only the fragment.
        self.assertEqual(
            resolve_iri("https://kb.example/r?q#old", "#new"),
            "https://kb.example/r?q#new")
        # A query-only reference replaces query and drops fragment.
        self.assertEqual(
            resolve_iri("https://kb.example/r?q#old", "?z"),
            "https://kb.example/r?z")
        self.assertEqual(
            resolve_iri("https://kb.example/a/b", "/c/./d/../e"),
            "https://kb.example/c/e")

    def test_absolute_iri_passes_through(self):
        self.assertEqual(
            resolve_iri(self.BASE, "https://id.example/absolute"),
            "https://id.example/absolute")

    def test_validation(self):
        self.assertTrue(valid_absolute_iri("urn:s"))
        self.assertTrue(valid_absolute_iri("https://e.example/a?b#c"))
        self.assertTrue(valid_absolute_iri("http://e.example/%E4%B8%AD"))
        self.assertFalse(valid_absolute_iri("relative/path"))
        self.assertFalse(valid_absolute_iri("http://e.example/a b"))
        self.assertFalse(valid_absolute_iri("http://e.example/%zz"))
        self.assertFalse(valid_absolute_iri("1nope://x"))
        self.assertFalse(valid_absolute_iri("http:///path"))

    def test_invalid_initial_base(self):
        triples, diags = parse(
            "<urn:s> <urn:p> <urn:o> .", base="not absolute")
        self.assertEqual(triples, [])
        self.assertEqual(diags,
                         [{"code": "INVALID_IRI", "line": 1, "column": 1}])

    def test_invalid_base_directive_position(self):
        triples, diags = parse(
            "@base <urn: s> .\n<urn:s> <urn:p> <urn:o> .")
        self.assertEqual(triples, [])
        # The diagnostic points at the unclosed IRIREF token.
        self.assertEqual(diags,
                         [{"code": "SYNTAX_ERROR", "line": 1, "column": 7}])

    def test_relative_base_directive(self):
        triples, diags = parse(
            "@base <http://e/a/b> .\n@base <c> .\n<x> <urn:p> <z> .")
        self.assertEqual(diags, [])
        self.assertEqual(triples, [
            "<http://e/a/x> <urn:p> <http://e/a/z> ."])

    def test_relative_reference_without_base_is_invalid(self):
        triples, diags = parse("<s> <p> <o> .")
        self.assertEqual(triples, [])
        self.assertEqual(diags,
                         [{"code": "INVALID_IRI", "line": 1, "column": 1}])
        triples, diags = parse("<> <urn:p> <urn:o> .")
        self.assertEqual(
            diags, [{"code": "INVALID_IRI", "line": 1, "column": 1}])
        triples, diags = parse("@prefix x: <ns/> .\nx:s x:p x:o .")
        self.assertEqual(
            diags, [{"code": "INVALID_IRI", "line": 1, "column": 1}])

    def test_rfc3986_normal_examples(self):
        base = "http://a/b/c/d;p?q"
        cases = [
            ("g:h", "g:h"),
            ("g", "http://a/b/c/g"),
            ("./g", "http://a/b/c/g"),
            ("g/", "http://a/b/c/g/"),
            ("/g", "http://a/g"),
            ("//g", "http://g"),
            ("?y", "http://a/b/c/d;p?y"),
            ("g?y", "http://a/b/c/g?y"),
            ("#s", "http://a/b/c/d;p?q#s"),
            ("g#s", "http://a/b/c/g#s"),
            ("g?y#s", "http://a/b/c/g?y#s"),
            (";x", "http://a/b/c/;x"),
            ("g;x", "http://a/b/c/g;x"),
            ("", "http://a/b/c/d;p?q"),
            (".", "http://a/b/c/"),
            ("./", "http://a/b/c/"),
            ("..", "http://a/b/"),
            ("../", "http://a/b/"),
            ("../g", "http://a/b/g"),
            ("../..", "http://a/"),
            ("../../", "http://a/"),
            ("../../g", "http://a/g"),
            ("/./g", "http://a/g"),
            ("/../g", "http://a/g"),
            ("g.", "http://a/b/c/g."),
            (".g", "http://a/b/c/.g"),
            ("g..", "http://a/b/c/g.."),
            ("..g", "http://a/b/c/..g"),
            ("./../g", "http://a/b/g"),
            ("g/./h", "http://a/b/c/g/h"),
            ("g/../h", "http://a/b/c/h"),
        ]
        for reference, expected in cases:
            self.assertEqual(resolve_iri(base, reference), expected,
                             reference)


class DiagnosticTests(unittest.TestCase):
    def assert_diag(self, source, code, line, column, base=None):
        triples, diags = parse(source, base)
        self.assertEqual(triples, [])
        self.assertEqual(diags,
                         [{"code": code, "line": line, "column": column}])

    def test_undefined_prefix_points_at_name(self):
        self.assert_diag("<urn:s> missing:p <urn:o> .",
                         "UNDEFINED_PREFIX", 1, 19)

    def test_unclosed_string(self):
        self.assert_diag('<urn:s> <urn:p> "abc .', "SYNTAX_ERROR", 1, 17)

    def test_bad_unicode_escape(self):
        self.assert_diag('<urn:s> <urn:p> "x\\u00ZZ" .',
                         "INVALID_ESCAPE", 1, 19)

    def test_surrogate_escape_rejected(self):
        self.assert_diag("<urn:s> <urn:p> '\\U00110000' .",
                         "INVALID_ESCAPE", 1, 18)

    def test_bad_percent_in_iri(self):
        self.assert_diag("<urn:s%zz> <urn:p> <urn:o> .",
                         "INVALID_IRI", 1, 7)

    def test_space_in_iri(self):
        self.assert_diag("<urn: s> <urn:p> <urn:o> .",
                         "SYNTAX_ERROR", 1, 1)

    def test_unclosed_iri(self):
        self.assert_diag("<urn:s <urn:p> <urn:o> .", "SYNTAX_ERROR", 1, 1)

    def test_unclosed_blank_property_list(self):
        self.assert_diag("[ <urn:p> <urn:o> ", "SYNTAX_ERROR", 1, 19)

    def test_unclosed_collection(self):
        self.assert_diag("( <urn:a> <urn:b> .", "SYNTAX_ERROR", 1, 19)

    def test_bare_word_is_syntax_error(self):
        self.assert_diag("foobar <urn:p> <urn:o> .",
                         "SYNTAX_ERROR", 1, 1)

    def test_literal_subject_is_syntax_error(self):
        self.assert_diag('"x" <urn:p> <urn:o> .', "SYNTAX_ERROR", 1, 1)

    def test_missing_terminator_points_to_eof(self):
        self.assert_diag("<urn:s> <urn:p> <urn:o>",
                         "SYNTAX_ERROR", 1, 24)

    def test_invalid_pname_escape(self):
        self.assert_diag(
            "@prefix x: <urn:k:> .\nx:s x:a\\q x:o .",
            "INVALID_ESCAPE", 2, 8)

    def test_second_line_error_line_and_column(self):
        self.assert_diag(
            "@prefix x: <urn:k:> .\n  x:s x:p x:o",
            "SYNTAX_ERROR", 2, 14)

    def test_double_terminator_is_syntax_error(self):
        self.assert_diag(
            "@prefix x: <urn:k:> .\nx:s x:p x:o. .",
            "SYNTAX_ERROR", 2, 14)

    def test_missing_predicate(self):
        self.assert_diag("<urn:s> .", "SYNTAX_ERROR", 1, 9)

    def test_missing_object(self):
        self.assert_diag("<urn:s> <urn:p> .", "SYNTAX_ERROR", 1, 17)

    def test_relative_iri_without_base(self):
        self.assert_diag("<s> <p> <o> .", "INVALID_IRI", 1, 1)

    def test_invalid_escape_in_string(self):
        self.assert_diag('<urn:s> <urn:p> "a\\x41" .',
                         "INVALID_ESCAPE", 1, 19)


class BatchIsolationTests(unittest.TestCase):
    def test_failing_document_does_not_stop_batch(self):
        from rdfturtle_check import fixture
        report = fixture({"documents": [
            {"id": "ok1", "source": "<urn:a> <urn:b> <urn:c> ."},
            {"id": "bad", "source": '<urn:a> <urn:b> "oops .'},
            {"id": "ok2",
             "source": "@prefix x: <urn:k:> . x:s x:p x:o ."},
        ]})
        self.assertIsNone(report["error"])
        rows = report["documents"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[0]["triples"]), 1)
        self.assertEqual(rows[0]["diagnostics"], [])
        self.assertEqual(rows[1]["triples"], [])
        self.assertEqual(len(rows[1]["diagnostics"]), 1)
        self.assertEqual(len(rows[2]["triples"]), 1)
        self.assertEqual(rows[2]["diagnostics"], [])

    def test_invalid_fixture_structures(self):
        from rdfturtle_check import fixture
        for bad in (
            {},
            {"documents": {}},
            {"documents": [{"id": "", "source": ""}]},
            {"documents": [
                {"id": "a", "source": ""},
                {"id": "a", "source": ""}]},
            {"documents": [{"id": "a", "source": 3}]},
            {"documents": [{"id": "a", "source": "", "base": 5}]},
            {"documents": [{"id": "a", "source": "", "extra": 1}]},
        ):
            self.assertEqual(fixture(bad),
                             {"documents": [], "error": "INVALID_FIXTURE"})
        self.assertEqual(fixture({"documents": []}),
                         {"documents": [], "error": None})


if __name__ == "__main__":
    unittest.main()

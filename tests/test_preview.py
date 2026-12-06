import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import mustachex_check as mx  # noqa: E402


class PreviewTests(unittest.TestCase):
    def test_example(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mustachex_check.py", "fixtures/basic_mustachex.json"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(proc.stdout), {"output": "预约人：许 &amp; 罗\n备注：<em>靠窗</em>\n"})

    def test_missing_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mustachex_check.py", "fixtures/absent.json", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_FIXTURE"})


class _RenderMixin:
    def render(self, template, data, partials=None, **kwargs):
        return mx.render(template, data, partials=partials, **kwargs)


class InterpolationTests(unittest.TestCase, _RenderMixin):
    def test_html_escaping_of_all_five_characters(self):
        self.assertEqual(
            self.render("{{x}}", {"x": "& < > \" '"}),
            "&amp; &lt; &gt; &quot; &#x27;",
        )

    def test_triple_mustache_and_ampersand_are_unescaped(self):
        tpl = "{{{x}}}|{{& x }}"
        self.assertEqual(self.render(tpl, {"x": "<b>&</b>"}), "<b>&</b>|<b>&</b>")

    def test_missing_key_renders_empty(self):
        self.assertEqual(self.render("[{{nope}}]", {}), "[]")

    def test_null_renders_empty_but_zero_and_false_render_as_text(self):
        self.assertEqual(self.render("a{{a}}b{{b}}c{{c}}",
                                     {"a": None, "b": 0, "c": False}),
                         "ab0cfalse")

    def test_non_strings_use_compact_json(self):
        self.assertEqual(self.render("{{n}} {{s}} {{b}}",
                                     {"n": 1.5, "s": [1, 2], "b": True}),
                         "1.5 [1,2] true")

    def test_unicode_is_preserved(self):
        self.assertEqual(self.render("预约人：{{who}}", {"who": "许"}), "预约人：许")

    def test_dotted_name_walks_objects(self):
        tpl = "{{a.b.c}}"
        self.assertEqual(self.render(tpl, {"a": {"b": {"c": "ok"}}}), "ok")
        self.assertEqual(self.render(tpl, {"a": {"b": {}}}), "")
        self.assertEqual(self.render(tpl, {"a": {}}), "")

    def test_dotted_name_falls_back_through_context_stack(self):
        tpl = "{{#a}}{{b.c}}{{/a}}"
        self.assertEqual(self.render(tpl, {"a": {"x": 1}, "b": {"c": "win"}}), "win")

    def test_implicit_iterator_on_scalar_lists(self):
        self.assertEqual(self.render("{{#xs}}<{{.}}>{{/xs}}",
                                     {"xs": ["a", "b", 2]}), "<a><b><2>")

    def test_optional_lookup_sigil(self):
        self.assertEqual(self.render("{{~missing}}|{{~present}}",
                                     {"present": "p"}), "|p")


class SectionTests(unittest.TestCase, _RenderMixin):
    def test_list_iteration_with_item_context(self):
        tpl = "{{#items}}{{name}};{{/items}}"
        self.assertEqual(self.render(tpl, {"items": [{"name": "a"}, {"name": "b"}]}),
                         "a;b;")

    def test_section_falsiness_uses_json_rules(self):
        tpl = "x{{#v}}Y{{/v}}z"
        for v in (None, False, 0, "", []):
            self.assertEqual(self.render(tpl, {"v": v}), "xz", v)

    def test_empty_object_is_truthy(self):
        self.assertEqual(self.render("{{#v}}Y{{/v}}", {"v": {}}), "Y")

    def test_truthy_scalar_renders_once_in_parent_context(self):
        self.assertEqual(self.render("{{#v}}{{g}}{{/v}}",
                                     {"v": 1, "g": "g"}), "g")

    def test_object_section_pushes_context(self):
        self.assertEqual(self.render("{{#o}}{{k}}{{/o}}", {"o": {"k": "v"}}), "v")

    def test_null_list_items_inherit_parent_context(self):
        self.assertEqual(
            self.render("{{#xs}}<{{g}}>{{/xs}}", {"g": "p", "xs": [None, {"g": "q"}]}),
            "<p><q>",
        )

    def test_implicit_iterator_escapes_json_text(self):
        self.assertEqual(
            self.render("{{#xs}}{{.}}{{/xs}}", {"xs": [None]}),
            '{&quot;xs&quot;:[null]}',
        )

    def test_nested_sections(self):
        tpl = "{{#a}}[{{#b}}{{.}}{{/b}}]{{/a}}"
        self.assertEqual(self.render(tpl, {"a": {"b": [1, 2]}}), "[12]")

    def test_inverted_section_renders_on_empty_or_missing(self):
        tpl = "A{{^v}}empty{{/v}}B"
        for v in (None, False, 0, "", []):
            self.assertEqual(self.render(tpl, {"v": v}), "AemptyB", v)
        self.assertEqual(self.render(tpl, {}), "AemptyB")

    def test_inverted_section_skips_truthy_values(self):
        self.assertEqual(self.render("{{^v}}x{{/v}}", {"v": [1]}), "")
        self.assertEqual(self.render("{{^v}}x{{/v}}", {"v": {"k": 1}}), "")

    def test_dotted_section_name(self):
        self.assertEqual(
            self.render("{{#a.b}}{{.}}{{/a.b}}", {"a": {"b": [1, 2]}}), "12",
        )


class CommentTests(unittest.TestCase, _RenderMixin):
    def test_inline_comment_disappears(self):
        self.assertEqual(self.render("a{{! note }}b", {}), "ab")

    def test_standalone_comment_consumes_its_whole_line(self):
        tpl = "line1\n{{! gone }}\nline2\n"
        self.assertEqual(self.render(tpl, {}), "line1\nline2\n")

    def test_multiline_comment_is_one_standalone_tag(self):
        tpl = "head\n  {{!\n multi\n line }}\ntail"
        self.assertEqual(self.render(tpl, {}), "head\ntail")


class PartialTests(unittest.TestCase, _RenderMixin):
    def test_basic_partial_uses_current_context(self):
        self.assertEqual(
            self.render("{{>g}}!", {"name": "jo"}, {"g": "hi {{name}}"}),
            "hi jo!",
        )

    def test_standalone_partial_gets_indented_on_every_line(self):
        tpl = "|\n  {{>box}}\n"
        partials = {"box": "a\nb\n"}
        self.assertEqual(self.render(tpl, {}, partials), "|\n  a\n  b\n")

    def test_inline_partial_keeps_no_indentation(self):
        self.assertEqual(self.render("x {{>p}} y", {}, {"p": "a\nb"}),
                         "x a\nb y")

    def test_missing_partial_renders_empty(self):
        self.assertEqual(self.render("a{{>ghost}}b", {}), "ab")

    def test_partial_inside_section_iterates_context(self):
        tpl = "{{#xs}}{{>item}}{{/xs}}"
        partials = {"item": "{{n}}\n"}
        self.assertEqual(
            self.render(tpl, {"xs": [{"n": 1}, {"n": 2}]}, partials), "1\n2\n",
        )

    def test_recursive_partial_is_depth_limited(self):
        partials = {"loop": "{{>loop}}"}
        with self.assertRaises(mx.RenderError) as ctx:
            self.render("{{>loop}}", {}, partials, max_partial_depth=3)
        self.assertEqual(ctx.exception.code, "PARTIAL_RECURSION")

    def test_custom_max_partial_depth_is_honored(self):
        partials = {"a": "{{>b}}", "b": "ok"}
        self.assertEqual(self.render("{{>a}}", {}, partials, max_partial_depth=2), "ok")
        with self.assertRaises(mx.RenderError) as ctx:
            self.render("{{>a}}", {}, partials, max_partial_depth=1)
        self.assertEqual(ctx.exception.code, "PARTIAL_RECURSION")

    def test_delimiter_change_does_not_leak_out_of_partial(self):
        partials = {"p": "{{=<< >>=}}<<x>>"}
        self.assertEqual(self.render("{{>p}}{{x}}", {"x": "z"}, partials), "zz")

    def test_partial_indentation_honors_crlf(self):
        self.assertEqual(
            self.render("  {{>p}}", {}, {"p": "a\r\nb\r\n"}),
            "  a\r\n  b\r\n",
        )


class DelimiterTests(unittest.TestCase, _RenderMixin):
    def test_set_delimiter_for_variables(self):
        self.assertEqual(self.render("{{=<% %>=}}<%x%>", {"x": "v"}), "v")

    def test_set_delimiter_standalone_consumes_line(self):
        tpl = "{{=<< >>=}}\n<<x>>\n"
        self.assertEqual(self.render(tpl, {"x": "v"}), "v\n")

    def test_triple_mustache_needs_default_delimiters(self):
        # With custom delimiters the literal {{{...}}} sequence is plain text.
        self.assertEqual(
            self.render("{{=<< >>=}}{{{x}}}", {"x": "v"}), "{{{x}}}",
        )

    def test_bad_delimiter_tag(self):
        with self.assertRaises(mx.RenderError) as ctx:
            self.render("{{= =}}", {})
        self.assertEqual(ctx.exception.code, "BAD_DELIMITERS")
        with self.assertRaises(mx.RenderError) as ctx:
            self.render("{{=a b c=}}", {})
        self.assertEqual(ctx.exception.code, "BAD_DELIMITERS")

    def test_delimiter_scope_ends_with_template(self):
        # A change only affects later tags in the same template/partial.
        self.assertEqual(
            self.render("{{=<< >>=}}<<x>>", {"x": "v"}), "v",
        )
        self.assertEqual(
            self.render("{{=<< >>=}}<<x>> <<=(( ))=>>((y))",
                        {"x": 1, "y": 2}),
            "1 2",
        )

    def test_literal_opening_braces_without_close_are_unclosed(self):
        with self.assertRaises(mx.RenderError) as ctx:
            self.render("a {{ b c", {})
        self.assertEqual(ctx.exception.code, "UNCLOSED_TAG")


class StandaloneWhitespaceTests(unittest.TestCase, _RenderMixin):
    def test_section_tags_are_standalone(self):
        tpl = "before\n{{#v}}\n  {{x}}\n{{/v}}\nafter"
        self.assertEqual(
            self.render(tpl, {"v": [{"x": "a"}, {"x": "b"}]}),
            "before\n  a\n  b\nafter",
        )

    def test_inline_section_tags_keep_whitespace(self):
        tpl = "a {{#v}}{{x}} {{/v}}b"
        self.assertEqual(self.render(tpl, {"v": [{"x": 1}, {"x": 2}]}),
                         "a 1 2 b")

    def test_crlf_line_endings_are_preserved(self):
        tpl = "h\r\n{{#v}}\r\n{{x}}\r\n{{/v}}\r\nt"
        self.assertEqual(self.render(tpl, {"v": {"x": "z"}}), "h\r\nz\r\nt")

    def test_standalone_on_last_line_without_newline(self):
        self.assertEqual(self.render("  {{!c}}", {}), "")


class ErrorTests(unittest.TestCase, _RenderMixin):
    def _code(self, tpl, data=None, partials=None):
        with self.assertRaises(mx.RenderError) as ctx:
            self.render(tpl, data or {}, partials)
        return ctx.exception.code

    def test_bad_tag_codes(self):
        self.assertEqual(self._code("{{#}}"), "BAD_TAG")
        self.assertEqual(self._code("{{a..b}}"), "BAD_TAG")
        self.assertEqual(self._code("{{   }}"), "BAD_TAG")
        self.assertEqual(self._code("{{{a}}"), "UNCLOSED_TAG")
        self.assertEqual(self._code("{{a}"), "UNCLOSED_TAG")

    def test_unclosed_section(self):
        self.assertEqual(self._code("{{#v}}body"), "UNCLOSED_SECTION")

    def test_section_mismatch(self):
        self.assertEqual(self._code("{{#a}}{{/b}}"), "SECTION_MISMATCH")
        self.assertEqual(self._code("{{/a}}"), "SECTION_MISMATCH")

    def test_bad_fixture_validation(self):
        for payload in (
            [],
            {"data": {}},
            {"template": 1},
            {"template": "x"},
            {"template": "x", "data": {}, "partials": {"a": 1}},
            {"template": "x", "data": {}, "max_partial_depth": 0},
            {"template": "x", "data": {}, "max_partial_depth": "3"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(mx.RenderError) as ctx:
                    mx.validate_fixture(payload)
                self.assertEqual(ctx.exception.code, "BAD_FIXTURE")


class CliTests(unittest.TestCase):
    def _run(self, payload):
        fd, path = tempfile.mkstemp(suffix=".json",
                                    dir=os.environ.get("TMPDIR"))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            return subprocess.run(
                [sys.executable, "-B", str(ROOT / "mustachex_check.py"), path],
                cwd=ROOT, capture_output=True, text=True,
            )
        finally:
            os.unlink(path)

    def test_success_exit_code_and_payload(self):
        proc = self._run({"template": "hi {{name}}", "data": {"name": "jo"}})
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout), {"output": "hi jo"})

    def test_template_error_exit_code_and_diagnostic(self):
        proc = self._run({"template": "{{#v}}", "data": {}})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "UNCLOSED_SECTION"})
        self.assertIn("UNCLOSED_SECTION", proc.stderr)

    def test_usage_error_exit_code(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "mustachex_check.py")],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr.lower())


if __name__ == "__main__":
    unittest.main()

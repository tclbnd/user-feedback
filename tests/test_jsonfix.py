import json
import unittest
from pathlib import Path

from jsonfix import repair_json, run_scenario

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class BasicJsonFixTests(unittest.TestCase):
    def test_valid_json_has_no_repairs(self):
        r = repair_json('{"b": 2, "a": 1}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["repairs"], [])
        self.assertEqual(r["canonical_json"], '{"a":1,"b":2}')

    def test_fenced_trailing_comma(self):
        r = repair_json('```json\n{"a": [1, 2,],}\n```')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": [1, 2]})
        self.assertIn("TRAILING_COMMA", r["repairs"])


class StrictFastPathTests(unittest.TestCase):
    def test_strict_input_skips_all_repairs(self):
        for raw in ['[1, 2.5, true, false, null, "x"]', '{"a": {"b": []}}', "  42  "]:
            r = repair_json(raw)
            self.assertTrue(r["ok"], raw)
            self.assertEqual(r["repairs"], [])
            self.assertIsNone(r["error_code"])
            self.assertEqual(r["canonical_json"], json.dumps(
                r["value"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ))

    def test_non_finite_constants_bypass_strict_path(self):
        r = repair_json("[NaN, Infinity, -Infinity]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [None, None, None])
        self.assertEqual(r["repairs"], ["NON_FINITE_NUMBER"])

    def test_empty_input_is_unrepairable(self):
        r = repair_json("   ")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "UNREPAIRABLE")
        self.assertIsNone(r["value"])
        self.assertIsNone(r["canonical_json"])
        self.assertEqual(r["repairs"], ["UNREPAIRABLE"])

    def test_unicode_is_preserved_without_ascii_escaping(self):
        r = repair_json('["中文"]')
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_json"], '["中文"]')


class FenceAndProseTests(unittest.TestCase):
    def test_closed_fence(self):
        r = repair_json('```js\n{"a": 1}\n```')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertIn("STRIPPED_FENCE", r["repairs"])

    def test_truncated_fence_without_closing_ticks(self):
        r = repair_json('```json\n{"a": 1}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertIn("STRIPPED_FENCE", r["repairs"])

    def test_fence_inside_string_is_not_stripped(self):
        r = repair_json('{"md": "```py\\nprint(1)\\n```", "path": "C:\\\\temp\\\\new",}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"]["md"], "```py\nprint(1)\n```")
        self.assertNotIn("STRIPPED_FENCE", r["repairs"])
        self.assertEqual(r["repairs"], ["TRAILING_COMMA"])

    def test_leading_prose_is_stripped_to_first_brace(self):
        r = repair_json('Here you go: {"a": 1}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertIn("STRIPPED_PROSE", r["repairs"])

    def test_leading_prose_to_array(self):
        r = repair_json("answer -> [1, 2]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [1, 2])
        self.assertIn("STRIPPED_PROSE", r["repairs"])

    def test_pure_prose_is_unrepairable(self):
        r = repair_json("Sorry, I cannot fulfill that request.")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "UNREPAIRABLE")

    def test_prose_around_a_fenced_block(self):
        r = repair_json("pre\n```\n[1]\n```\npost")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [1])
        self.assertIn("STRIPPED_FENCE", r["repairs"])
        self.assertNotIn("STRIPPED_PROSE", r["repairs"])


class CommentTests(unittest.TestCase):
    def test_line_hash_and_slash_comments(self):
        r = repair_json('{\n# hash note\n"a": 1, // slash note\n"b": 2}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1, "b": 2})
        self.assertEqual(r["repairs"], ["STRIPPED_COMMENT"])

    def test_block_comment_and_unterminated_block_comment(self):
        r = repair_json('{"a": /* x */ 1 /* unterminated')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertIn("STRIPPED_COMMENT", r["repairs"])
        self.assertIn("AUTO_CLOSED_CONTAINER", r["repairs"])

    def test_comment_looking_text_inside_string_is_kept(self):
        r = repair_json("'https://example.com/a//b/*c*/'")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "https://example.com/a//b/*c*/")
        self.assertNotIn("STRIPPED_COMMENT", r["repairs"])
        self.assertEqual(r["repairs"], ["SINGLE_QUOTED_STRING"])


class StringRepairTests(unittest.TestCase):
    def test_single_quoted_string_with_escaped_quote_and_inner_double_quote(self):
        r = repair_json("'it\\'s \"ok\"'")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], 'it\'s "ok"')
        self.assertEqual(r["repairs"], ["SINGLE_QUOTED_STRING"])
    def test_bare_control_characters_inside_string(self):
        r = repair_json('"line1\nline2\tend"')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "line1\nline2\tend")
        self.assertEqual(r["repairs"], ["UNESCAPED_CONTROL_CHAR"])

    def test_invalid_escape_decodes_to_literal_character(self):
        r = repair_json('"a\\xb"')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "axb")
        self.assertEqual(r["repairs"], ["INVALID_ESCAPE"])

    def test_standard_escapes_are_not_flagged(self):
        r = repair_json('"\\t\\n\\r\\b\\f\\\\\\"\\/\\u0041"')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "\t\n\r\b\f\\\"/A")
        self.assertEqual(r["repairs"], [])

    def test_malformed_unicode_escape_is_invalid(self):
        r = repair_json("'\\u004'")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "u004")
        self.assertIn("INVALID_ESCAPE", r["repairs"])
    def test_unclosed_string_is_auto_closed(self):
        r = repair_json("'abc")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "abc")
        self.assertEqual(set(r["repairs"]), {"SINGLE_QUOTED_STRING", "AUTO_CLOSED_STRING"})

    def test_dangling_backslash_at_eof(self):
        r = repair_json('"abc\\')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], "abc")
        self.assertEqual(set(r["repairs"]), {"INVALID_ESCAPE", "AUTO_CLOSED_STRING"})


class KeyRepairTests(unittest.TestCase):
    def test_unquoted_identifier_keys(self):
        r = repair_json('{$_foo-bar: 1, normal: 2}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"$_foo-bar": 1, "normal": 2})
        self.assertEqual(r["repairs"], ["UNQUOTED_KEY"])

    def test_missing_colon_after_key(self):
        r = repair_json('{"a" 1, "b" 2}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1, "b": 2})


class LiteralAndNumberTests(unittest.TestCase):
    def test_python_and_js_literals(self):
        r = repair_json("[True, False, None, undefined, true, false, null]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [True, False, None, None, True, False, None])
        self.assertEqual(r["repairs"], ["NONSTANDARD_LITERAL"])

    def test_signed_non_finite_numbers_become_null(self):
        r = repair_json("[NaN, Infinity, -Infinity]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [None, None, None])
        self.assertEqual(r["repairs"], ["NON_FINITE_NUMBER"])

    def test_nonstandard_number_shapes(self):
        r = repair_json("[+42, .5, 5., 1.2e+, 007]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [42, 0.5, 5.0, 1.2, 7])
        self.assertEqual(r["repairs"], ["NONSTANDARD_NUMBER"])

    def test_standard_numbers_are_not_flagged(self):
        r = repair_json("[0, -3, 1.5, 1e3, -2.25E-2]")
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], [0, -3, 1.5, 1000.0, -0.0225])
        self.assertEqual(r["repairs"], [])


class CommaAndTruncationTests(unittest.TestCase):
    def test_trailing_commas_in_object_and_array(self):
        r = repair_json('{"a": [1, 2,], "b": 3,}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": [1, 2], "b": 3})
        self.assertEqual(r["repairs"], ["TRAILING_COMMA"])

    def test_missing_comma_between_members_and_elements(self):
        r = repair_json('{"items": [{"id": 1 "name": "x"}, {"id": 2 "name": "y"}]}')
        self.assertTrue(r["ok"])
        self.assertEqual(
            r["value"],
            {"items": [{"id": 1, "name": "x"}, {"id": 2, "name": "y"}]},
        )
        self.assertEqual(r["repairs"], ["MISSING_COMMA"])

    def test_unclosed_object_and_array(self):
        r = repair_json('{"a": [1, 2')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": [1, 2]})
        self.assertEqual(r["repairs"], ["AUTO_CLOSED_CONTAINER"])

    def test_key_without_value_at_eof_gets_null(self):
        r = repair_json('{"a": 1, "b"')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1, "b": None})
        self.assertEqual(
            set(r["repairs"]), {"AUTO_FILLED_NULL", "AUTO_CLOSED_CONTAINER"}
        )

    def test_key_colon_without_value_at_eof_gets_null(self):
        r = repair_json('{"a": 1, "b":')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1, "b": None})
        self.assertEqual(
            set(r["repairs"]), {"AUTO_FILLED_NULL", "AUTO_CLOSED_CONTAINER"}
        )

    def test_key_without_value_before_comma_gets_null(self):
        r = repair_json('{"a":, "b": 2}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": None, "b": 2})
        self.assertIn("AUTO_FILLED_NULL", r["repairs"])

    def test_nested_truncation_closes_all_containers(self):
        r = repair_json('{"a": [1, {"b": 2')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": [1, {"b": 2}]})
        self.assertEqual(r["repairs"], ["AUTO_CLOSED_CONTAINER"])


class TrailingTextTests(unittest.TestCase):
    def test_junk_after_top_level_value(self):
        r = repair_json('{"a": 1} oops trailing words')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertEqual(r["repairs"], ["TRAILING_TEXT"])

    def test_comment_after_value_is_not_trailing_text(self):
        r = repair_json('{"a": 1} // fine')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": 1})
        self.assertEqual(r["repairs"], ["STRIPPED_COMMENT"])


class ContractTests(unittest.TestCase):
    def test_repairs_are_deduplicated_and_sorted(self):
        r = repair_json('```json\n{\n// c\na: [1, 2,],\n}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["repairs"], sorted(r["repairs"]))
        self.assertEqual(len(r["repairs"]), len(set(r["repairs"])))
        for tag in ("STRIPPED_FENCE", "STRIPPED_COMMENT", "UNQUOTED_KEY", "TRAILING_COMMA"):
            self.assertIn(tag, r["repairs"])

    def test_canonical_json_roundtrip(self):
        r = repair_json("{'z': 1, 'a': [True, None]}")
        self.assertTrue(r["ok"])
        self.assertEqual(
            r["canonical_json"],
            json.dumps(r["value"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
        self.assertEqual(json.loads(r["canonical_json"]), r["value"])

    def test_run_scenario_processes_every_operation(self):
        results = run_scenario([
            {"op": "repair", "raw": "{'a': 1}"},
            {"op": "repair", "raw": "??? not json at all"},
        ])
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["ok"])
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["error_code"], "UNREPAIRABLE")


class StrictFixtureIntegrationTests(unittest.TestCase):
    def test_strict_fixture_repairs_match_spec(self):
        payload = json.loads((FIXTURES / "strict_jsonfix.json").read_text(encoding="utf-8"))
        results = run_scenario(payload["operations"])
        self.assertEqual([r["ok"] for r in results], [True, True, True, False])

        self.assertEqual(
            set(results[0]["repairs"]),
            {
                "STRIPPED_FENCE", "STRIPPED_COMMENT", "SINGLE_QUOTED_STRING",
                "UNQUOTED_KEY", "UNESCAPED_CONTROL_CHAR", "NONSTANDARD_LITERAL",
                "NON_FINITE_NUMBER", "NONSTANDARD_NUMBER", "TRAILING_COMMA",
            },
        )
        self.assertEqual(
            results[0]["value"]["flags"], [True, False, None, None, None, None]
        )
        self.assertEqual(results[0]["value"]["nums"], [42, 0.5, 5.0, 1.2])

        self.assertEqual(
            set(results[1]["repairs"]),
            {
                "SINGLE_QUOTED_STRING", "MISSING_COMMA",
                "AUTO_CLOSED_CONTAINER", "AUTO_FILLED_NULL",
            },
        )
        self.assertEqual(
            results[1]["value"],
            {"items": [
                {"id": 1, "name": 'it\'s "ok"'},
                {"id": 2, "pending": None},
            ]},
        )

        self.assertEqual(results[2]["repairs"], ["TRAILING_COMMA"])
        self.assertEqual(results[2]["value"]["path"], "C:\temp\new")

        self.assertEqual(results[3]["error_code"], "UNREPAIRABLE")

    def test_basic_fixture_still_passes(self):
        payload = json.loads((FIXTURES / "basic_jsonfix.json").read_text(encoding="utf-8"))
        results = run_scenario(payload["operations"])
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(results[0]["repairs"], [])
        self.assertEqual(
            set(results[1]["repairs"]), {"STRIPPED_FENCE", "TRAILING_COMMA"}
        )


if __name__ == "__main__":
    unittest.main()

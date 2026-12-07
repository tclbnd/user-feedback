import json
import subprocess
import sys
import unittest
from decimal import Decimal
from pathlib import Path

from icumsg import MessageError, evaluate, format_message


ROOT = Path(__file__).resolve().parents[1]


class PreviewTests(unittest.TestCase):
    def render(self, pattern, args, locale="en"):
        return format_message(pattern, args, locale)

    def assert_code(self, code, pattern, args, locale="en"):
        with self.assertRaises(MessageError) as ctx:
            self.render(pattern, args, locale)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(str(ctx.exception), code)

    def test_named_argument(self):
        self.assertEqual(self.render("Hello {name}.", {"name": "Mei"}), "Hello Mei.")

    def test_position_argument(self):
        self.assertEqual(self.render("{1} / {0}", ["Daily", "Inbox"]), "Inbox / Daily")

    def test_plain_choice(self):
        pattern = "{tier,select,preview{Preview} other{Live}}"
        self.assertEqual(self.render(pattern, {"tier": "team"}), "Live")
        self.assertEqual(self.render(pattern, {"tier": "preview"}), "Preview")

    def test_apostrophe_and_literal_braces(self):
        pattern = "It's '{draft}' for {name}."
        self.assertEqual(
            self.render(pattern, {"name": "Lan"}),
            "It's {draft} for Lan.",
        )
        self.assertEqual(self.render("It''s {name}.", {"name": "Lan"}), "It's Lan.")
        self.assertEqual(self.render("'{name}'", {"name": "value"}), "{name}")
        self.assertEqual(self.render("You're welcome", {}), "You're welcome")

    def test_nested_strict_notification(self):
        payload = json.loads((ROOT / "fixtures" / "strict_icumsg.json").read_text(encoding="utf-8"))
        case = next(item for item in payload["cases"] if item["id"] == "guests")
        self.assertEqual(
            evaluate(case, payload["locale"]),
            "Ops: 4 guests, 22nd / 4",
        )

    def test_clrd_cardinal_and_ordinal_categories(self):
        cardinal = "{n, plural, zero {zero} one {one} two {two} few {few} many {many} other {other}}"
        self.assertEqual(self.render(cardinal, {"n": 23}, "ru"), "few")
        self.assertEqual(self.render(cardinal, {"n": 2}, "pl"), "few")
        self.assertEqual(self.render(cardinal, {"n": 5}, "pl"), "many")
        self.assertEqual(self.render(cardinal, {"n": 3}, "ar"), "few")
        self.assertEqual(self.render(cardinal, {"n": 11}, "ar"), "many")
        self.assertEqual(self.render(cardinal, {"n": 0}, "ar"), "zero")
        self.assertEqual(self.render(cardinal, {"n": 0}, "fr"), "one")
        self.assertEqual(self.render(cardinal, {"n": 1.5}, "fr"), "one")

        ordinal = "{n, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}"
        self.assertEqual(self.render(ordinal, {"n": 22}, "en"), "22nd")
        self.assertEqual(self.render(ordinal, {"n": 11}, "en"), "11th")
        self.assertEqual(self.render(ordinal, {"n": 23}, "en"), "23rd")
        self.assertEqual(
            self.render("{n, selectordinal, one {#er} other {#e}}", {"n": 1}, "fr"),
            "1er",
        )
        self.assertEqual(self.render(cardinal, {"n": 23}, "ru-RU"), "few")
        self.assertEqual(self.render(cardinal, {"n": 23}, "EN"), "other")

    def test_offset_and_explicit_selectors(self):
        pattern = "{n, plural, offset:1 =0 {zero} one {one:#} other {other:#}}"
        self.assertEqual(self.render(pattern, {"n": 1}), "other:0")
        self.assertEqual(self.render(pattern, {"n": 2}), "one:1")
        self.assertEqual(self.render(pattern, {"n": 3}), "other:2")

        # Explicit selectors use the original value; # uses the offset value.
        explicit = "{n, plural, offset:1 =1 {eq:#} one {one:#} other {other:#}}"
        self.assertEqual(self.render(explicit, {"n": 1}), "eq:0")
        self.assertEqual(self.render(explicit, {"n": 2}), "one:1")

        decimal_pattern = "{n, plural, =1.5 {exact #} one {one} other {other #}}"
        self.assertEqual(
            self.render(decimal_pattern, {"n": Decimal("1.50")}),
            "exact 1.5",
        )

    def test_value_types(self):
        self.assertEqual(self.render("{a}|{b}|{c}", {"a": "x", "b": True, "c": None}), "x|true|null")
        self.assertEqual(self.render("{n}", {"n": 1234567}, "en"), "1,234,567")
        self.assertEqual(self.render("{n}", {"n": 1234.5}, "fr"), "1 234,5")

    def test_diagnostics(self):
        self.assert_code("MISSING_ARGUMENT", "{missing}", {})
        self.assert_code("MISSING_OTHER", "{x, select, a {A}}", {"x": "a"})
        self.assert_code(
            "DUPLICATE_SELECTOR",
            "{x, select, a {A} a {B} other {O}}",
            {"x": "a"},
        )
        self.assert_code(
            "DUPLICATE_SELECTOR",
            "{n, plural, one {#} one {#} other {#}}",
            {"n": 1},
        )
        self.assert_code("INVALID_ARGUMENT", "{x, select, a {A} other {O}}", {"x": 1})
        self.assert_code("INVALID_ARGUMENT", "{n, plural, one {#} other {#}}", {"n": "1"})
        self.assert_code("UNSUPPORTED_LOCALE", "Hello", {}, "de")
        self.assert_code("INVALID_OFFSET", "{n, plural, offset:x one {#} other {#}}", {"n": 1})
        self.assert_code("SYNTAX_ERROR", "{n, number, integer}", {"n": 1})
        self.assert_code("UNCLOSED_BRACE", "{", {})
        self.assert_code("SYNTAX_ERROR", "}", {})

        deep_pattern = "{n, plural, other {" * 180 + "#" + "}" * 360
        self.assert_code("DEPTH_LIMIT", deep_pattern, {"n": 1})

    def test_cli_replays_strict_fixture(self):
        result = subprocess.run(
            [sys.executable, "-B", "icumsg_check.py", "fixtures/strict_icumsg.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        by_id = {row["id"]: row for row in report["results"]}
        self.assertTrue(by_id["draft"]["ok"])
        self.assertEqual(by_id["draft"]["result"], "It's {draft} for Lan.")
        self.assertEqual(by_id["guests"]["result"], "Ops: 4 guests, 22nd / 4")
        self.assertTrue(by_id["quota"]["ok"])
        self.assertEqual(by_id["fallback"], {"id": "fallback", "ok": False, "error": "MISSING_OTHER"})
        self.assertEqual(by_id["next"]["result"], "23 приглашения")


if __name__ == "__main__":
    unittest.main()

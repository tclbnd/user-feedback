"""Unit tests for the RFC 5646 tag parser (bcp47x.tags)."""
import unittest

from bcp47x import Bcp47Error, canonicalize_tag, parse_tag


class ValidLangtagTest(unittest.TestCase):
    def test_simple_language_only(self):
        r = parse_tag("EN")
        self.assertTrue(r["valid_tag"], r["error"])
        self.assertEqual(r["kind"], "langtag")
        self.assertEqual(r["formatted"], "en")
        self.assertEqual(r["canonical"], "en")
        self.assertEqual(r["parts"]["language"], "en")

    def test_full_tag_structure(self):
        r = parse_tag("zh-gan-Hans-CN-1996-pinyin-u-ca-gregory-x-priv")
        self.assertTrue(r["valid_tag"], r["error"])
        parts = r["parts"]
        self.assertEqual(parts["language"], "zh")
        self.assertEqual(parts["extlangs"], ["gan"])
        self.assertEqual(parts["script"], "Hans")
        self.assertEqual(parts["region"], "CN")
        self.assertEqual(parts["variants"], ["1996", "pinyin"])
        self.assertEqual(parts["extensions"], {"u": ["ca", "gregory"]})
        self.assertEqual(parts["privateuse"], "x-priv")
        self.assertEqual(
            r["formatted"],
            "zh-gan-Hans-CN-1996-pinyin-u-ca-gregory-x-priv",
        )

    def test_long_language_subtags(self):
        self.assertTrue(parse_tag("qaaa")["valid_tag"])
        r = parse_tag("qaaaq-x-y")
        self.assertTrue(r["valid_tag"], r["error"])
        self.assertEqual(r["parts"]["language"], "qaaaq")
        self.assertEqual(r["parts"]["privateuse"], "x-y")
        # extlangs are not allowed after a 4+ letter primary subtag
        bad = parse_tag("qaaa-abc")
        self.assertFalse(bad["valid_tag"])

    def test_three_digit_region(self):
        r = parse_tag("es-419")
        self.assertTrue(r["valid_tag"])
        self.assertEqual(r["parts"]["region"], "419")
        self.assertEqual(r["formatted"], "es-419")

    def test_numeric_leading_variant(self):
        r = parse_tag("de-DE-1901")
        self.assertTrue(r["valid_tag"])
        self.assertEqual(r["parts"]["variants"], ["1901"])

    def test_extlang_up_to_three(self):
        r = parse_tag("sgn-ase-bfi")
        self.assertTrue(r["valid_tag"], r["error"])
        self.assertEqual(r["parts"]["extlangs"], ["ase", "bfi"])

    def test_multiple_extensions_keep_input_order_in_formatted(self):
        r = parse_tag("en-u-ca-gregory-a-bb")
        self.assertTrue(r["valid_tag"], r["error"])
        self.assertEqual(r["formatted"], "en-u-ca-gregory-a-bb")
        self.assertEqual(
            r["canonical"], "en-a-bb-u-ca-gregory"
        )

    def test_extension_contents_preserve_order(self):
        r = parse_tag("en-u-co-phonebk-ca-gregory")
        self.assertEqual(
            r["parts"]["extensions"],
            {"u": ["co", "phonebk", "ca", "gregory"]},
        )


class CaseNormalizationTest(unittest.TestCase):
    def test_case_conventions(self):
        r = parse_tag("EN-latn-us")
        self.assertEqual(r["formatted"], "en-Latn-US")

    def test_variant_lowercased(self):
        r = parse_tag("sl-ROZAJ")
        self.assertEqual(r["formatted"], "sl-rozaj")

    def test_extension_singleton_lowercased(self):
        r = parse_tag("EN-U-Ca-Gregory")
        self.assertEqual(r["formatted"], "en-u-ca-gregory")

    def test_private_use_lowercased(self):
        r = parse_tag("x-KLINGON-ABC")
        self.assertEqual(r["kind"], "privateuse")
        self.assertEqual(r["formatted"], "x-klingon-abc")
        self.assertIsNone(r["parts"]["language"])


class InvalidTagTest(unittest.TestCase):
    def assert_invalid(self, tag):
        r = parse_tag(tag)
        self.assertFalse(r["valid_tag"], "expected invalid: %s" % tag)
        self.assertIsNone(r["formatted"])
        self.assertIsNone(r["parts"])
        self.assertIsNotNone(r["error"])
        return r

    def test_empty_and_non_string(self):
        self.assert_invalid("")
        with self.assertRaises(Bcp47Error):
            parse_tag(123)

    def test_illegal_characters_and_empty_subtags(self):
        self.assert_invalid("en-")
        self.assert_invalid("-en")
        self.assert_invalid("en--us")
        self.assert_invalid("en_us")
        self.assert_invalid("en-ün")

    def test_subtag_length_limits(self):
        self.assert_invalid("a")
        self.assert_invalid("abcdefghi")
        self.assert_invalid("en-abcdefghi")
        self.assert_invalid("en-123456789")
        self.assert_invalid("en-x-toolongsubtag")

    def test_bad_primary_subtag(self):
        self.assert_invalid("123")
        self.assert_invalid("1-en")

    def test_duplicate_variant_rejected(self):
        r = self.assert_invalid("sl-rozaj-rozaj")
        self.assertIn("duplicate variant", r["error"])

    def test_duplicate_extension_singleton_rejected(self):
        r = self.assert_invalid("en-u-ca-u-nu")
        self.assertIn("duplicate extension singleton", r["error"])

    def test_extension_requires_content(self):
        self.assert_invalid("en-u")
        self.assert_invalid("en-u-a-b")  # singleton 'a' cannot be content

    def test_extlang_max_three(self):
        self.assert_invalid("zh-aaa-bbb-ccc-ddd")

    def test_out_of_order_subtags(self):
        self.assert_invalid("en-US-Hans")
        self.assert_invalid("en-Latn-419-Hans")

    def test_script_and_region_shape(self):
        # 'lat' is a legitimate 3-letter language; these shapes are not:
        self.assert_invalid("en-12")
        self.assert_invalid("en-Latn-12")
        self.assert_invalid("en-123456789")

    def test_private_use_requires_part(self):
        self.assert_invalid("x")
        self.assert_invalid("en-x")


class PrivateUseTest(unittest.TestCase):
    def test_pure_private_use(self):
        r = parse_tag("x-foo-bar-123")
        self.assertEqual(r["kind"], "privateuse")
        self.assertEqual(r["formatted"], "x-foo-bar-123")
        self.assertEqual(r["canonical"], "x-foo-bar-123")
        self.assertEqual(r["parts"]["privateuse"], "x-foo-bar-123")

    def test_private_use_tail(self):
        r = parse_tag("en-US-x-twain")
        self.assertEqual(r["kind"], "langtag")
        self.assertEqual(r["parts"]["privateuse"], "x-twain")
        self.assertTrue(r["formatted"].endswith("-x-twain"))


class GrandfatheredTest(unittest.TestCase):
    def test_irregular_with_preferred_value(self):
        r = parse_tag("I-KLINGON")
        self.assertEqual(r["kind"], "grandfathered")
        self.assertEqual(r["formatted"], "i-klingon")
        self.assertEqual(r["canonical"], "tlh")
        self.assertIsNone(r["parts"]["language"])

    def test_irregular_sgn_with_preferred_value(self):
        r = parse_tag("sgn-be-fr")
        self.assertEqual(r["kind"], "grandfathered")
        self.assertEqual(r["formatted"], "sgn-BE-FR")
        self.assertEqual(r["canonical"], "sfb")

    def test_regular_with_preferred_value(self):
        r = parse_tag("no-bok")
        self.assertEqual(r["kind"], "grandfathered")
        self.assertEqual(r["canonical"], "nb")
        r2 = parse_tag("zh-min-nan")
        self.assertEqual(r2["canonical"], "nan")

    def test_without_preferred_value_keeps_display_form(self):
        r = parse_tag("i-default")
        self.assertEqual(r["kind"], "grandfathered")
        self.assertEqual(r["formatted"], "i-default")
        self.assertEqual(r["canonical"], "i-default")
        r2 = parse_tag("zh-min")
        self.assertEqual(r2["canonical"], "zh-min")

    def test_all_grandfathered_entries_parse(self):
        entries = [
            "en-gb-oed", "i-ami", "i-bnn", "i-default", "i-enochian",
            "i-hak", "i-klingon", "i-lux", "i-mingo", "i-navajo",
            "i-pwn", "i-tao", "i-tay", "i-tsu", "sgn-be-fr",
            "sgn-be-nl", "sgn-ch-de", "art-lojban", "cel-gaulish",
            "no-bok", "no-nyn", "zh-guoyu", "zh-hakka", "zh-min",
            "zh-min-nan", "zh-xiang",
        ]
        for entry in entries:
            r = parse_tag(entry)
            self.assertEqual(r["kind"], "grandfathered", entry)
            self.assertTrue(r["valid_tag"], entry)


class CanonicalizeTest(unittest.TestCase):
    def test_canonical_sorts_extensions(self):
        self.assertEqual(
            canonicalize_tag("en-z-zzz-a-aaa-b-bbb"),
            "en-a-aaa-b-bbb-z-zzz",
        )

    def test_canonical_grandfathered_mapping(self):
        self.assertEqual(canonicalize_tag("i-klingon"), "tlh")
        self.assertEqual(canonicalize_tag("art-lojban"), "jbo")

    def test_canonical_invalid_raises(self):
        with self.assertRaises(Bcp47Error):
            canonicalize_tag("not a tag")


if __name__ == "__main__":
    unittest.main()

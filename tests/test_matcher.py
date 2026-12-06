"""Unit tests for RFC 4647 filtering and lookup (bcp47x.matcher)."""
import unittest

from bcp47x import (
    Bcp47Error,
    basic_filter,
    extended_filter,
    lookup_tag,
)


class BasicFilterTest(unittest.TestCase):
    def test_prefix_match_on_subtag_boundary(self):
        tags = ["de-Deva", "de-DE", "de-DE-1996", "de-CH"]
        self.assertEqual(
            basic_filter(["de-de"], tags), ["de-DE", "de-DE-1996"]
        )

    def test_wildcard_matches_every_tag(self):
        tags = ["en-US", "fr-FR", "x-private"]
        self.assertEqual(basic_filter(["*"], tags), tags)

    def test_does_not_match_partial_subtag(self):
        # "de-de" must not match a subtag that merely starts with the text
        self.assertEqual(basic_filter(["de-de"], ["de-Deva"]), [])

    def test_range_priority_and_dedup_preserve_first_spelling(self):
        tags = ["en-US", "en-us", "en-GB"]
        self.assertEqual(
            basic_filter(["en-gb", "en"], tags), ["en-GB", "en-US"]
        )

    def test_case_insensitive_matching(self):
        self.assertEqual(
            basic_filter(["EN-us"], ["en-US", "en-GB"]), ["en-US"]
        )

    def test_invalid_range_raises(self):
        with self.assertRaises(Bcp47Error):
            basic_filter(["en_"], ["en-US"])
        with self.assertRaises(Bcp47Error):
            basic_filter([""], ["en-US"])

    def test_invalid_tag_raises(self):
        with self.assertRaises(Bcp47Error):
            basic_filter(["en"], ["not a tag"])


class ExtendedFilterTest(unittest.TestCase):
    def test_inserts_matching_subtags(self):
        tags = [
            "de-DE",
            "de-Latn-DE",
            "de-Latf-DE-1996",
            "de-x-DE",
            "de-u-co-phonebk-DE",
        ]
        self.assertEqual(
            extended_filter(["de-DE"], tags),
            ["de-DE", "de-Latn-DE", "de-Latf-DE-1996"],
        )

    def test_single_character_subtag_blocks_tail(self):
        # the 'u' extension and everything after it cannot satisfy a range
        tags = ["de-u-co-phonebk-DE", "de-x-DE"]
        self.assertEqual(extended_filter(["de-DE"], tags), [])
        self.assertEqual(extended_filter(["de-de"], ["de-u-de"]), [])

    def test_leading_wildcard(self):
        tags = ["de-DE", "de-Latn-DE", "fr-Latn-DE"]
        self.assertEqual(
            extended_filter(["*-DE"], tags),
            ["de-DE", "de-Latn-DE", "fr-Latn-DE"],
        )

    def test_wildcard_between_subtags(self):
        # RFC 4647 section 3.3.2 normative algorithm.  Step 2 truncates a tag
        # at its first singleton subtag before matching, so tags whose only
        # qualifying subtag sits behind an extension/private-use marker do
        # not match even though the RFC's illustrative table is looser.
        tags = [
            "de-DE",
            "de-Latn-DE",
            "de-Latf-DE-1996",
            "de-DE-x-goethe",
            "de-x-DE",
            "de-Deva",
        ]
        self.assertEqual(
            extended_filter(["de-*-DE"], tags),
            ["de-DE", "de-Latn-DE", "de-Latf-DE-1996", "de-DE-x-goethe"],
        )

    def test_singleton_truncation_is_normative(self):
        # 'de' and 'Deva' both precede the 'x' marker, hence they match;
        # the trailing 'DE' behind 'x' is invisible to extended matching.
        self.assertEqual(
            extended_filter(["de-Deva"], ["de-Deva", "de-Deva-DE",
                                          "de-Deva-x-DE"]),
            ["de-Deva", "de-Deva-DE", "de-Deva-x-DE"],
        )
        self.assertEqual(extended_filter(["de-DE"], ["de-x-DE"]), [])
        self.assertEqual(
            extended_filter(["de-*-DE"], ["de-x-DE", "de-Deva-x-DE"]), []
        )

    def test_wildcard_only_matches_all(self):
        tags = ["en-US", "zh-Hant"]
        self.assertEqual(extended_filter(["*"], tags), tags)

    def test_range_order_and_dedup(self):
        tags = ["en-US", "en-GB"]
        self.assertEqual(
            extended_filter(["en-GB", "en"], tags), ["en-GB", "en-US"]
        )

    def test_invalid_extended_range(self):
        # '*' is allowed at any position in extended ranges; bad characters
        # and empty subtags are the grammar violations
        with self.assertRaises(Bcp47Error):
            extended_filter(["en-US_"], ["en-US"])
        with self.assertRaises(Bcp47Error):
            extended_filter(["en-"], ["en-US"])
        with self.assertRaises(Bcp47Error):
            extended_filter(["en-abcdefghi"], ["en-US"])


class LookupTest(unittest.TestCase):
    def test_direct_match(self):
        r = lookup_tag(["en-US"], ["en-US", "en"])
        self.assertEqual(r["matched"], "en-US")
        self.assertFalse(r["used_default"])
        self.assertEqual(r["tried"], ["en-us"])

    def test_truncation_chain(self):
        r = lookup_tag(
            ["zh-Hant-CN-x-private1-private2"],
            ["en-US", "zh-Hant", "zh-Hant-CN-x-other"],
        )
        self.assertEqual(r["matched"], "zh-Hant")
        self.assertFalse(r["used_default"])
        self.assertEqual(
            r["tried"],
            [
                "zh-hant-cn-x-private1-private2",
                "zh-hant-cn-x-private1",
                "zh-hant-cn-x",
                "zh-hant-cn",
                "zh-hant",
            ],
        )

    def test_trailing_singleton_truncation_rfc_example(self):
        # RFC 4647 section 3.4 example range
        r = lookup_tag(
            ["zh-Hant-CN-x-private1-private2"], ["none-matching"]
        )
        self.assertEqual(
            r["tried"],
            [
                "zh-hant-cn-x-private1-private2",
                "zh-hant-cn-x-private1",
                "zh-hant-cn-x",
                "zh-hant-cn",
                "zh-hant",
                "zh",
            ],
        )

    def test_extension_singleton_removed_with_content(self):
        r = lookup_tag(["en-u-ca-gregory"], ["en"])
        # en-u-ca-gregory -> en-u-ca -> en-u -> en; a marker still attached
        # to 'en-' is a candidate, only a lone bare singleton would be skipped
        self.assertEqual(r["matched"], "en")
        self.assertEqual(
            r["tried"], ["en-u-ca-gregory", "en-u-ca", "en-u", "en"]
        )

    def test_lone_bare_singleton_is_never_a_candidate(self):
        # truncating x-foo leaves the bare marker 'x', which is skipped
        r = lookup_tag(["x-foo"], ["en"], default="en")
        self.assertEqual(r["tried"], ["x-foo"])
        self.assertTrue(r["used_default"])

    def test_wildcard_range_is_skipped(self):
        r = lookup_tag(
            ["*", "zh-Hant-CN-x-private1-private2"],
            ["en-US", "zh-Hant", "zh-Hant-CN-x-other"],
            default="en-US",
        )
        self.assertEqual(r["matched"], "zh-Hant")
        self.assertFalse(r["used_default"])
        self.assertEqual(r["tried"][0], "*")

    def test_default_returned_when_nothing_matches(self):
        r = lookup_tag(["fr-FR"], ["en-US"], default="en-US")
        self.assertTrue(r["used_default"])
        self.assertEqual(r["matched"], "en-US")

    def test_default_null_when_omitted(self):
        r = lookup_tag(["fr-FR"], ["en-US"])
        self.assertIsNone(r["matched"])
        self.assertTrue(r["used_default"])

    def test_invalid_default_raises(self):
        with self.assertRaises(Bcp47Error):
            lookup_tag(["en"], ["en"], default="not a tag")

    def test_invalid_range_raises(self):
        with self.assertRaises(Bcp47Error):
            lookup_tag(["en_"], ["en"])

    def test_first_range_priority(self):
        r = lookup_tag(["de-DE", "en"], ["de", "en"])
        self.assertEqual(r["matched"], "de")

    def test_matching_is_case_insensitive_and_preserves_spelling(self):
        r = lookup_tag(["EN-us"], ["en-US"])
        self.assertEqual(r["matched"], "en-US")


if __name__ == "__main__":
    unittest.main()

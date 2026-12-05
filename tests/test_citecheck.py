import json
import unittest
from pathlib import Path

from citecheck import CiteSchemaError, audit_citations, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class BasicCiteTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(load_fixture("basic_cite.json"))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertTrue(r["all_grounded"])
        self.assertEqual(r["used_source_ids"], ["doc1"])
        self.assertEqual(r["claims"][0]["support"], 0.75)
        self.assertEqual(r["renumbered_answer"], "Redis supports streams [1].")


class StrictFixtureRegressionTest(unittest.TestCase):
    """End-to-end regression for every fault reported on strict_cite."""

    def setUp(self):
        self.results = evaluate_case(load_fixture("strict_cite.json"))["results"]

    def test_overall_shape(self):
        first, second = self.results
        self.assertTrue(first["all_grounded"])
        self.assertFalse(second["all_grounded"])

    def test_abbreviation_decimal_and_code_immune_splitting(self):
        first = self.results[0]
        # Dr. / v3.2 / 128k do not fragment the claim; inline code and
        # fenced code brackets are never parsed as citations.
        self.assertEqual(len(first["claims"]), 2)
        self.assertEqual(
            first["claims"][0]["text"],
            "Dr. Chen released Llama v3.2 with 128k context using "
            "`tokens[99]` [3, 2][2].",
        )
        self.assertEqual(
            first["claims"][1]["text"],
            "FlashAttention reduces GPU memory overhead.[3]",
        )
        self.assertEqual(first["malformed_citations"], [])
        self.assertEqual(first["out_of_range"], [])

    def test_first_use_renumbering_and_adjacent_merge(self):
        first = self.results[0]
        self.assertEqual(first["used_source_ids"], ["s3", "s2"])
        self.assertEqual(
            first["renumbered_answer"],
            "Dr. Chen released Llama v3.2 with 128k context using "
            "`tokens[99]` [1, 2]. FlashAttention reduces GPU memory "
            "overhead.[1]\n```python\nx = arr[100]\n```",
        )

    def test_out_of_range_and_hallucinated_claim(self):
        second = self.results[1]
        self.assertEqual(second["out_of_range"], [5])
        self.assertEqual(second["claims"][0]["cited"], [1])
        self.assertEqual(second["claims"][0]["issues"], ["OUT_OF_RANGE"])
        self.assertEqual(
            second["claims"][1]["issues"], ["UNSUPPORTED_CLAIM"]
        )
        self.assertEqual(second["claims"][1]["support"], 0.0)
        self.assertIsNone(second["renumbered_answer"])


class SentenceSplittingTest(unittest.TestCase):
    SOURCES = [
        {"id": "s1", "text": "Dr. Chen released Llama v3.2"},
        {"id": "s2", "text": "FlashAttention helps GPUs"},
        {"id": "s3", "text": "apple banana"},
    ]

    def test_abbreviations_and_dotted_versions_keep_one_claim(self):
        r = audit_citations("Dr. Chen released Llama v3.2.1 [1].", self.SOURCES)
        self.assertEqual(len(r["claims"]), 1)
        self.assertTrue(r["all_grounded"])

    def test_all_documented_abbreviations_are_protected(self):
        answer = (
            "Mr. Smith and Mrs. Smith met Ms. Jane and Prof. Lee at "
            "Acme Inc. (Foo Ltd.), e.g. chips, i.e. snacks, etc. vs. cola [1]."
        )
        r = audit_citations(answer, self.SOURCES)
        self.assertEqual(len(r["claims"]), 1)
        self.assertEqual(r["claims"][0]["cited"], [1])

    def test_abbreviation_matching_is_case_insensitive(self):
        r = audit_citations("DR. Who travels [1].", self.SOURCES)
        self.assertEqual(len(r["claims"]), 1)

    def test_real_sentence_end_still_splits(self):
        r = audit_citations(
            "First claim here [1]. Second claim here [2].", self.SOURCES
        )
        self.assertEqual(len(r["claims"]), 2)
        self.assertEqual(
            [c["text"] for c in r["claims"]],
            ["First claim here [1].", "Second claim here [2]."],
        )

    def test_newline_and_cjk_punctuation_split_claims(self):
        r = audit_citations(
            "苹果很好吃。香蕉也不错[1]。\nFlashAttention helps GPUs [2].",
            self.SOURCES,
        )
        self.assertEqual(len(r["claims"]), 3)
        self.assertEqual(r["claims"][0]["text"], "苹果很好吃。")
        self.assertEqual(r["claims"][1]["cited"], [1])
        self.assertEqual(r["claims"][2]["cited"], [2])

    def test_citation_after_final_punctuation_owned_by_previous_sentence(self):
        r = audit_citations("Done.[1] Next sentence [2].", self.SOURCES)
        self.assertEqual(r["claims"][0]["text"], "Done.[1]")
        self.assertEqual(r["claims"][0]["cited"], [1])
        self.assertEqual(r["claims"][1]["cited"], [2])

    def test_period_inside_inline_code_does_not_split(self):
        r = audit_citations("call `a.b()` now [1].", self.SOURCES)
        self.assertEqual(len(r["claims"]), 1)


class CodeImmunityTest(unittest.TestCase):
    SOURCES = [
        {"id": "s1", "text": "alpha beta"},
        {"id": "s2", "text": "gamma delta"},
    ]

    def test_inline_code_brackets_are_not_citations(self):
        r = audit_citations("Use `arr[0]` and `x[12]` here [1].", self.SOURCES)
        self.assertEqual(r["claims"][0]["cited"], [1])
        self.assertEqual(r["malformed_citations"], [])
        self.assertEqual(r["out_of_range"], [])

    def test_fenced_code_block_is_skipped(self):
        answer = "before [1]\n```\nx = a[2]\n```\nafter [2]"
        r = audit_citations(answer, self.SOURCES)
        self.assertEqual([c["text"] for c in r["claims"]],
                         ["before [1]", "after [2]"])
        self.assertEqual(r["renumbered_answer"], answer)

    def test_tilde_fence_and_unmatched_backtick(self):
        r = audit_citations("~~~\nx[3]\n~~~\na ` b [1].", self.SOURCES)
        self.assertEqual(r["claims"][0]["text"], "a ` b [1].")
        self.assertEqual(r["claims"][0]["cited"], [1])
        self.assertEqual(r["renumbered_answer"], "~~~\nx[3]\n~~~\na ` b [1].")

    def test_code_fence_with_info_string(self):
        answer = "```python\nprint([1, 2])\n```\nplain [1]."
        r = audit_citations(answer, self.SOURCES)
        self.assertEqual(len(r["claims"]), 1)
        self.assertEqual(r["claims"][0]["cited"], [1])


class CitationParsingTest(unittest.TestCase):
    SOURCES = [{"id": f"s{i}", "text": f"token {i}"} for i in range(1, 6)]

    def test_composite_range_expands(self):
        r = audit_citations("token 1 token 3 [1, 3-5].", self.SOURCES)
        self.assertEqual(r["claims"][0]["cited"], [1, 3, 4, 5])

    def test_zero_is_malformed(self):
        r = audit_citations("word [0].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[0]"])
        self.assertIn("MALFORMED_CITATION", r["claims"][0]["issues"])
        self.assertFalse(r["all_grounded"])
        self.assertIsNone(r["renumbered_answer"])

    def test_leading_zero_is_malformed(self):
        r = audit_citations("word [01].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[01]"])

    def test_reversed_range_is_malformed(self):
        r = audit_citations("word [3-1].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[3-1]"])

    def test_empty_item_and_dangling_hyphen_are_malformed(self):
        r = audit_citations("word [1,,2] then [1-].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[1,,2]", "[1-]"])

    def test_empty_brackets_are_malformed(self):
        r = audit_citations("word [].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[]"])

    def test_malformed_records_dedup_in_appearance_order(self):
        r = audit_citations("[00] middle [3-1] tail [00].", self.SOURCES)
        self.assertEqual(r["malformed_citations"], ["[00]", "[3-1]"])

    def test_out_of_range_detection(self):
        r = audit_citations("word [7].", self.SOURCES[:2])
        self.assertEqual(r["out_of_range"], [7])
        self.assertEqual(r["claims"][0]["issues"], ["OUT_OF_RANGE"])
        self.assertIsNone(r["renumbered_answer"])

    def test_out_of_range_sorted_dedup(self):
        r = audit_citations("word [9, 7-9].", self.SOURCES[:2])
        self.assertEqual(r["out_of_range"], [7, 8, 9])

    def test_non_citation_brackets_are_ignored(self):
        r = audit_citations("See [note] and [1a] but nothing else.",
                            self.SOURCES)
        self.assertEqual(r["malformed_citations"], [])
        self.assertEqual(r["out_of_range"], [])
        self.assertEqual(r["claims"][0]["issues"], ["MISSING_CITATION"])

    def test_partial_malformed_group_still_tracks_legal_sources(self):
        r = audit_citations("word [1,,2].", self.SOURCES)
        self.assertTrue(r["claims"][0]["issues"], ["MALFORMED_CITATION"])
        self.assertEqual(r["used_source_ids"], ["s1", "s2"])


class TokenSupportTest(unittest.TestCase):
    def test_stopwords_are_excluded(self):
        r = audit_citations(
            "the quick brown fox [1].",
            [{"id": "s1", "text": "the quick brown fox"}],
        )
        # Content tokens: quick, brown, fox, 1 (the citation numeral is an
        # [a-z0-9]+ token too); "the" is a stopword and removed.
        self.assertEqual(r["claims"][0]["support"], 0.75)

    def test_partial_support_ratio_and_rounding(self):
        sources = [{"id": "s1", "text": "quick brown fox"}]
        r = audit_citations("quick wolf [1].", sources)
        # Tokens quick, wolf, 1; only quick is covered (source has no
        # numeral "1") -> 1/3, rounded to four decimals.
        self.assertEqual(r["claims"][0]["support"], 0.3333)
        self.assertFalse(r["claims"][0]["grounded"])

    def test_below_threshold_is_unsupported_claim(self):
        sources = [{"id": "s1", "text": "quick brown fox"}]
        r = audit_citations("quick wolf lion [1].", sources, min_support=0.6)
        # Only quick is covered among quick, wolf, lion, 1 -> 0.25.
        self.assertEqual(r["claims"][0]["support"], 0.25)
        self.assertFalse(r["claims"][0]["grounded"])
        self.assertEqual(r["claims"][0]["issues"], ["UNSUPPORTED_CLAIM"])

    def test_missing_citation_on_bare_claim(self):
        r = audit_citations(
            "Plain claim without source.",
            [{"id": "s1", "text": "unrelated content"}],
        )
        claim = r["claims"][0]
        self.assertEqual(claim["cited"], [])
        self.assertEqual(claim["support"], 0.0)
        self.assertEqual(claim["issues"], ["MISSING_CITATION"])

    def test_cjk_each_character_is_a_token(self):
        r = audit_citations(
            "苹果香蕉[1].", [{"id": "s1", "text": "苹果很好吃"}]
        )
        # CJK tokens 苹, 果, 香, 蕉 plus numeral 1; only 苹 and 果 covered.
        self.assertEqual(r["claims"][0]["support"], 0.4)

    def test_nfkc_normalization_matches_full_width_letters(self):
        r = audit_citations(
            "Ｑｕｉｃｋ run [1].", [{"id": "s1", "text": "quick run"}]
        )
        # NFKC folds full-width letters to ASCII; tokens quick, run, 1 all
        # covered by the (NFKC-normalized) source union.
        self.assertEqual(r["claims"][0]["support"], 0.6667)

    def test_sentence_without_content_tokens_is_not_a_claim(self):
        r = audit_citations(
            "Hello world [1]. !!! ???",
            [{"id": "s1", "text": "hello world"}],
        )
        # The second segment holds only punctuation (no [a-z0-9]/CJK token).
        self.assertEqual(len(r["claims"]), 1)

    def test_support_uses_union_of_cited_sources(self):
        sources = [
            {"id": "s1", "text": "alpha beta"},
            {"id": "s2", "text": "gamma delta"},
        ]
        r = audit_citations("alpha gamma zeta eta [1, 2].", sources)
        # alpha and gamma covered among alpha, gamma, zeta, eta, 1, 2 -> 2/6.
        self.assertEqual(r["claims"][0]["support"], 0.3333)

    def test_issues_sorted_alphabetically(self):
        r = audit_citations(
            "totally unrelated words [0, 9].",
            [{"id": "s1", "text": "alpha"}],
        )
        self.assertEqual(
            r["claims"][0]["issues"],
            ["MALFORMED_CITATION", "OUT_OF_RANGE"],
        )


class RenumberingTest(unittest.TestCase):
    SOURCES = [
        {"id": "s1", "text": "one"},
        {"id": "s2", "text": "two"},
        {"id": "s3", "text": "three"},
        {"id": "s4", "text": "four"},
    ]

    def test_first_use_order(self):
        r = audit_citations("ref [3]. then [1] then [2].", self.SOURCES)
        self.assertEqual(r["used_source_ids"], ["s3", "s1", "s2"])
        self.assertEqual(
            r["renumbered_answer"], "ref [1]. then [2] then [3]."
        )

    def test_adjacent_groups_without_gap_merge(self):
        r = audit_citations("a [2][1]. b [3].", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "a [1, 2]. b [3].")

    def test_adjacent_groups_with_whitespace_gap_merge(self):
        r = audit_citations("a [2] [1].", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "a [1, 2].")

    def test_groups_separated_by_text_stay_apart(self):
        r = audit_citations("a [2], [1].", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "a [1], [2].")

    def test_range_expands_then_renumbers(self):
        r = audit_citations("[2-4] then [3].", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "[1, 2, 3] then [2].")

    def test_code_region_text_is_preserved(self):
        r = audit_citations("`x[1]` [2].", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "`x[1]` [1].")

    def test_no_citations_returns_unchanged_text(self):
        r = audit_citations("plain prose only.", self.SOURCES)
        self.assertEqual(r["renumbered_answer"], "plain prose only.")


class SchemaValidationTest(unittest.TestCase):
    def test_bad_thresholds(self):
        for bad in (0, 1.01, -0.5, "0.4", True, False, float("nan")):
            with self.subTest(bad=bad):
                with self.assertRaises(CiteSchemaError):
                    audit_citations("hi [1].", [{"id": "a", "text": "hi"}],
                                    min_support=bad)

    def test_bad_sources(self):
        for bad in ([{"text": "no id"}], [{"id": "", "text": "x"}],
                    [{"id": "x", "text": 1}], "not-a-list",
                    [{"id": "dup"}, {"id": "dup"}]):
            with self.subTest(bad=bad):
                with self.assertRaises(CiteSchemaError):
                    audit_citations("hi", bad)

    def test_bad_answer(self):
        with self.assertRaises(CiteSchemaError):
            audit_citations(123, [{"id": "a", "text": "x"}])

    def test_evaluate_case_validation(self):
        for payload in (
            {},
            {"name": "", "operations": []},
            {"name": "x"},
            {"name": "x", "operations": []},
            {"name": "x", "operations": [{"op": "other"}]},
            {"name": "x", "operations": [{"op": "audit", "answer": "a"}]},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(CiteSchemaError):
                    evaluate_case(payload)

    def test_empty_sources_are_allowed_but_claim_unsupported(self):
        r = audit_citations("hello world", [])
        self.assertEqual(r["claims"][0]["issues"], ["MISSING_CITATION"])
        self.assertFalse(r["all_grounded"])


class CliEntrypointTest(unittest.TestCase):
    def test_no_args_returns_usage_exit_code(self):
        from citecheck_check import main

        self.assertEqual(main([]), 2)

    def test_valid_fixture_returns_zero(self):
        from citecheck_check import main

        code = main([str(FIXTURES / "basic_cite.json")])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()


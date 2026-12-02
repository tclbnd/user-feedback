"""Regression tests for wordpiecelib."""
import json
import unittest
from pathlib import Path

from wordpiecelib import (
    BasicTokenizer,
    BertTokenizer,
    WordPieceError,
    WordPieceTokenizer,
    evaluate_case,
)

ROOT = Path(__file__).resolve().parent.parent

MULTILINGUAL_VOCAB = {
    "[PAD]": 0,
    "[UNK]": 1,
    "[CLS]": 2,
    "[SEP]": 3,
    "[MASK]": 4,
    "play": 5,
    "##ing": 6,
    "cafe": 7,
    "naive": 8,
    "un": 9,
    "##aff": 10,
    "##able": 11,
    "中": 12,
    "文": 13,
    "测": 14,
    "试": 15,
    "㐀": 16,
    "!": 17,
    "+": 18,
    "。": 19,
    "a": 20,
    "b": 21,
    "100": 22,
    "$": 23,
    "ok": 24,
    "istanbul": 25,
}


def load_case(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


def make_tokenizer(**overrides):
    options = {
        "vocab": dict(MULTILINGUAL_VOCAB),
        "do_lower_case": True,
        "never_split": ["[MASK]"],
        "max_input_chars_per_word": 12,
    }
    options.update(overrides)
    return BertTokenizer(**options)


class BasicWordPieceTest(unittest.TestCase):
    def test_basic_english_tokenize_and_decode(self):
        report = evaluate_case(load_case("basic_english.json"))
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][0]["tokens"], ["hello", "world"])
        self.assertEqual(report["results"][1]["ids"], [4, 6])
        self.assertEqual(report["results"][3]["text"], "hello world")

    def test_basic_english_single_sequence_encode(self):
        report = evaluate_case(load_case("basic_english.json"))
        self.assertTrue(report["valid"])
        enc = report["results"][2]
        self.assertEqual(enc["tokens"], ["[CLS]", "hello", "world", "[SEP]"])
        self.assertEqual(enc["token_type_ids"], [0, 0, 0, 0])
        self.assertEqual(enc["attention_mask"], [1, 1, 1, 1])
        self.assertEqual(enc["offsets"], [[0, 0], [0, 5], [6, 11], [0, 0]])


class BasicTokenizerCleaningTest(unittest.TestCase):
    def test_multilingual_fixture_basic_tokens(self):
        report = evaluate_case(load_case("multilingual_pair.json"))
        self.assertTrue(report["valid"])
        result = report["results"][0]
        self.assertEqual(
            result["tokens"],
            ["cafe", "[MASK]", "!", "playing", "中", "文", "㐀", "。", "$", "100"],
        )
        self.assertEqual(result["offsets"][0], [0, 4])
        self.assertEqual(result["offsets"][1], [5, 11])

    def test_control_characters_removed_and_offsets_span_raw(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize("a\u0000b�c​de")
        # NUL / U+FFFD / Cf (ZWSP) / Co (private use) are discarded.
        self.assertEqual(tokens, ["abcde"])
        self.assertEqual(offsets, [[0, 9]])

    def test_unicode_whitespace_separators(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize(
            "a b　c d\te\nf\rg"
        )
        self.assertEqual(tokens, ["a", "b", "c", "d", "e", "f", "g"])
        self.assertEqual(
            offsets,
            [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9], [10, 11], [12, 13]],
        )

    def test_empty_and_whitespace_only_text(self):
        tokenizer = make_tokenizer()
        self.assertEqual(tokenizer.basic_tokenize(""), ([], []))
        self.assertEqual(tokenizer.basic_tokenize(" \t　\x00"), ([], []))


class BasicTokenizerCjkPunctuationTest(unittest.TestCase):
    def test_cjk_characters_isolated(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize("中文测试。")
        self.assertEqual(tokens, ["中", "文", "测", "试", "。"])
        self.assertEqual(offsets, [[0, 1], [1, 2], [2, 3], [3, 4], [4, 5]])

    def test_cjk_extension_a_range(self):
        tokenizer = make_tokenizer()
        tokens, _ = tokenizer.basic_tokenize("㐀x")
        self.assertEqual(tokens, ["㐀", "x"])

    def test_cjk_disabled_keeps_word_intact(self):
        tokenizer = make_tokenizer(tokenize_chinese_chars=False)
        tokens, _ = tokenizer.basic_tokenize("中文")
        self.assertEqual(tokens, ["中文"])

    def test_ascii_and_unicode_punctuation_split(self):
        tokenizer = make_tokenizer()
        tokens, _ = tokenizer.basic_tokenize("well-known!$100。")
        self.assertEqual(tokens, ["well", "-", "known", "!", "$", "100", "。"])

    def test_punctuation_dropped_when_accent_stripping_empties_it(self):
        tokenizer = make_tokenizer()
        # Combining marks alone are stripped and should not yield empty tokens.
        tokens, _ = tokenizer.basic_tokenize("áb")
        self.assertEqual(tokens, ["ab"])


class BasicTokenizerCaseAccentTest(unittest.TestCase):
    def test_accent_stripping_after_lowercase(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize("Café")
        self.assertEqual(tokens, ["cafe"])
        self.assertEqual(offsets, [[0, 4]])

    def test_strip_accents_false_keeps_diacritics(self):
        tokenizer = make_tokenizer(strip_accents=False)
        tokens, _ = tokenizer.basic_tokenize("Café")
        self.assertEqual(tokens, ["café"])

    def test_lowercase_expansion_maps_back_to_one_raw_char(self):
        tokenizer = make_tokenizer()
        tokens, _ids, offsets, _unk = tokenizer.tokenize("İstanbul")
        self.assertEqual(tokens, ["istanbul"])
        self.assertEqual(offsets, [[0, 8]])

    def test_do_lower_case_false_keeps_case(self):
        tokenizer = make_tokenizer(do_lower_case=False)
        tokens, _ = tokenizer.basic_tokenize("Café PLAIN")
        self.assertEqual(tokens, ["Café", "PLAIN"])

    def test_context_sensitive_lowercase_keeps_offsets(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize("ΟΔΟΣ")
        self.assertEqual(tokens, ["οδος"])
        self.assertEqual(offsets, [[0, 4]])


class NeverSplitTest(unittest.TestCase):
    def test_never_split_kept_intact_and_never_lowercased(self):
        tokenizer = make_tokenizer()
        tokens, offsets = tokenizer.basic_tokenize("x [MASK] y")
        self.assertEqual(tokens, ["x", "[MASK]", "y"])
        self.assertEqual(offsets[1], [2, 8])

    def test_never_split_matches_longest_first(self):
        tokenizer = make_tokenizer(never_split=["[MASK]", "[MASK]ED"])
        tokens, _ = tokenizer.basic_tokenize("[MASK]ED [MASK]")
        self.assertEqual(tokens, ["[MASK]ED", "[MASK]"])

    def test_never_split_absent_from_vocab_maps_to_unk_with_raw_offset(self):
        tokenizer = make_tokenizer(never_split=["[MASK]", "[NOPE]"])
        tokens, ids, offsets, unk_count = tokenizer.tokenize("a [NOPE] b")
        self.assertEqual(tokens, ["a", "[UNK]", "b"])
        self.assertEqual(ids, [20, 1, 21])
        self.assertEqual(offsets[1], [2, 8])
        self.assertEqual(unk_count, 1)

    def test_never_split_with_punctuation_is_not_split(self):
        tokenizer = make_tokenizer(never_split=["[MASK]!"])
        tokens, _ = tokenizer.basic_tokenize("go[MASK]!stop")
        self.assertEqual(tokens, ["go", "[MASK]!", "stop"])


class WordPieceTokenizerTest(unittest.TestCase):
    def test_greedy_longest_prefix_match(self):
        tokenizer = WordPieceTokenizer(MULTILINGUAL_VOCAB)
        self.assertEqual(tokenizer.tokenize_word("playing"), ["play", "##ing"])

    def test_whole_word_match_preferred(self):
        vocab = {"[UNK]": 0, "play": 1, "playing": 2, "##ing": 3}
        tokenizer = WordPieceTokenizer(vocab)
        self.assertEqual(tokenizer.tokenize_word("playing"), ["playing"])

    def test_unmatched_substring_falls_back_to_single_unk(self):
        tokenizer = WordPieceTokenizer(MULTILINGUAL_VOCAB)
        self.assertEqual(tokenizer.tokenize_word("unaffz"), ["[UNK]"])

    def test_first_substring_failure_falls_back_to_single_unk(self):
        tokenizer = WordPieceTokenizer(MULTILINGUAL_VOCAB)
        self.assertEqual(tokenizer.tokenize_word("zzzun"), ["[UNK]"])

    def test_too_long_word_emits_unk(self):
        tokenizer = WordPieceTokenizer(MULTILINGUAL_VOCAB, max_input_chars_per_word=5)
        self.assertEqual(tokenizer.tokenize_word("istanbul"), ["[UNK]"])

    def test_empty_word_yields_no_pieces(self):
        tokenizer = WordPieceTokenizer(MULTILINGUAL_VOCAB)
        self.assertEqual(tokenizer.tokenize_word(""), [])


class TokenizeOffsetTest(unittest.TestCase):
    def test_multilingual_fixture_tokenize(self):
        report = evaluate_case(load_case("multilingual_pair.json"))
        self.assertTrue(report["valid"])
        result = report["results"][1]
        self.assertEqual(
            result["tokens"],
            ["cafe", "play", "##ing", "un", "##aff", "##able", "[UNK]", "[MASK]", "中", "文"],
        )
        self.assertEqual(result["ids"], [7, 5, 6, 9, 10, 11, 1, 4, 12, 13])
        self.assertEqual(result["unk_count"], 1)
        self.assertEqual(result["offsets"][1], [5, 9])
        self.assertEqual(result["offsets"][2], [10, 13])

    def test_subword_offsets_map_to_raw_spans(self):
        tokenizer = make_tokenizer()
        _, _, offsets, _ = tokenizer.tokenize("playing")
        self.assertEqual(offsets, [[0, 4], [4, 7]])

    def test_unk_fallback_spans_entire_word(self):
        tokenizer = make_tokenizer()
        _, _, offsets, _ = tokenizer.tokenize("unaffz")
        self.assertEqual(offsets, [[0, 6]])

    def test_offsets_with_removed_controls_inside_word(self):
        tokenizer = make_tokenizer()
        _, _, offsets, _ = tokenizer.tokenize("un​affable")
        self.assertEqual(offsets, [[0, 2], [3, 6], [6, 10]])


class EncodePairTest(unittest.TestCase):
    def test_multilingual_pair_truncation(self):
        report = evaluate_case(load_case("multilingual_pair.json"))
        self.assertTrue(report["valid"])
        enc = report["results"][2]
        self.assertEqual(
            enc["tokens"],
            ["[CLS]", "cafe", "play", "##ing", "[SEP]", "中", "文", "测", "试", "[SEP]"],
        )
        self.assertEqual(enc["token_type_ids"], [0, 0, 0, 0, 0, 1, 1, 1, 1, 1])
        self.assertEqual(enc["attention_mask"], [1] * 10)
        self.assertEqual(enc["num_truncated_tokens"], 3)
        self.assertEqual(enc["offsets"][0], [0, 0])
        self.assertEqual(enc["offsets"][4], [0, 0])

    def test_empty_second_sequence_adds_second_sep(self):
        tokenizer = make_tokenizer()
        enc = tokenizer.encode_pair("ok", "")
        self.assertEqual(enc["tokens"], ["[CLS]", "ok", "[SEP]", "[SEP]"])
        self.assertEqual(enc["token_type_ids"], [0, 0, 0, 1])

    def test_padding(self):
        tokenizer = make_tokenizer()
        enc = tokenizer.encode_pair("ok", None, max_length=6, pad_to_max_length=True)
        self.assertEqual(
            enc["tokens"], ["[CLS]", "ok", "[SEP]", "[PAD]", "[PAD]", "[PAD]"]
        )
        self.assertEqual(enc["attention_mask"], [1, 1, 1, 0, 0, 0])
        self.assertEqual(enc["token_type_ids"], [0] * 6)
        self.assertEqual(enc["offsets"][3:], [[0, 0], [0, 0], [0, 0]])

    def test_no_special_tokens(self):
        tokenizer = make_tokenizer()
        enc = tokenizer.encode_pair("ok", "a b", add_special_tokens=False)
        self.assertEqual(enc["tokens"], ["ok", "a", "b"])
        self.assertEqual(enc["token_type_ids"], [0, 1, 1])
        self.assertEqual(enc["attention_mask"], [1, 1, 1])
        self.assertEqual(enc["num_truncated_tokens"], 0)

    def test_only_first_truncates_a(self):
        tokenizer = make_tokenizer()
        enc = tokenizer.encode_pair(
            "a b ok", "istanbul ok a b", max_length=9, truncation="only_first"
        )
        self.assertEqual(enc["num_truncated_tokens"], 1)
        self.assertEqual(enc["tokens"][:5], ["[CLS]", "a", "b", "[SEP]", "istanbul"])

    def test_only_second_truncates_b(self):
        tokenizer = make_tokenizer()
        enc = tokenizer.encode_pair(
            "a b ok", "istanbul ok a b", max_length=9, truncation="only_second"
        )
        self.assertEqual(enc["num_truncated_tokens"], 1)
        self.assertEqual(enc["tokens"][-2:], ["a", "[SEP]"])

    def test_only_first_raises_when_budget_impossible(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.encode_pair(
                "a b ok", "istanbul ok a b", max_length=5, truncation="only_first"
            )

    def test_only_second_raises_when_budget_impossible(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.encode_pair(
                "a b ok", "istanbul ok a b", max_length=5, truncation="only_second"
            )

    def test_max_length_below_special_count_raises(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.encode_pair("ok", None, max_length=1)

    def test_pad_requires_max_length(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.encode_pair("ok", None, pad_to_max_length=True)

    def test_invalid_truncation_raises(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.encode_pair("ok", None, truncation="bogus")


class DecodeTest(unittest.TestCase):
    def test_multilingual_fixture_decode(self):
        report = evaluate_case(load_case("multilingual_pair.json"))
        self.assertTrue(report["valid"])
        result = report["results"][3]
        self.assertEqual(result["tokens"], ["play", "##ing", "!"])
        self.assertEqual(result["text"], "playing !")

    def test_decode_without_skipping(self):
        tokenizer = make_tokenizer()
        tokens, text = tokenizer.decode([2, 5, 6, 3])
        self.assertEqual(tokens, ["[CLS]", "play", "##ing", "[SEP]"])
        self.assertEqual(text, "[CLS] playing [SEP]")

    def test_decode_unknown_id_raises(self):
        tokenizer = make_tokenizer()
        with self.assertRaises(WordPieceError):
            tokenizer.decode([999])


class VocabValidationTest(unittest.TestCase):
    def base_case(self, vocab):
        return {
            "name": "bad_vocab",
            "vocab": vocab,
            "operations": [{"op": "basic_tokenize", "text": "x"}],
        }

    def test_non_contiguous_ids_rejected(self):
        report = evaluate_case(self.base_case({"[UNK]": 0, "x": 2}))
        self.assertFalse(report["valid"])
        self.assertIn("contiguous", report["error"])

    def test_duplicate_ids_rejected(self):
        report = evaluate_case(self.base_case({"[UNK]": 0, "x": 0}))
        self.assertFalse(report["valid"])

    def test_boolean_ids_rejected(self):
        report = evaluate_case(self.base_case({"[UNK]": 0, "x": True}))
        self.assertFalse(report["valid"])

    def test_empty_vocab_key_rejected(self):
        report = evaluate_case(self.base_case({"[UNK]": 0, "": 1}))
        self.assertFalse(report["valid"])

    def test_missing_unk_rejected(self):
        report = evaluate_case(self.base_case({"x": 0}))
        self.assertFalse(report["valid"])

    def test_missing_cls_token_rejected_for_special_encode(self):
        case = {
            "name": "missing_cls",
            "vocab": {"[UNK]": 0, "[SEP]": 1, "x": 2},
            "operations": [{"op": "encode_pair", "text_a": "x"}],
        }
        report = evaluate_case(case)
        self.assertFalse(report["valid"])


class CliIntegrationTest(unittest.TestCase):
    def test_cli_reports_all_fixtures(self):
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "wp_tokenize.py"),
             str(ROOT / "fixtures/basic_english.json"),
             str(ROOT / "fixtures/multilingual_pair.json")],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertTrue(all(report["valid"] for report in reports))


if __name__ == "__main__":
    unittest.main()

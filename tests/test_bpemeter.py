"""Unit tests for the byte-level BPE tokenizer, decoder, and budget meter."""
import json
import unittest
from pathlib import Path

from bpemeter import (
    BpeError,
    ByteLevelBPE,
    bytes_to_unicode,
    evaluate_case,
)

ROOT = Path(__file__).resolve().parent.parent


def _load_fixture(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


def _fixture_tokenizer(name):
    case = _load_fixture(name)
    return ByteLevelBPE(
        case["vocab"],
        case["merges"],
        case.get("special_tokens"),
        case.get("split_mode", "gpt2_ascii"),
    )


def _byte_vocab(extra_symbols=()):
    """Build a valid GPT-2 base vocab plus optional extra merged symbols."""

    vocab = {ch: b for b, ch in bytes_to_unicode().items()}
    next_id = 256
    for symbol in extra_symbols:
        vocab[symbol] = next_id
        next_id += 1
    return vocab


class ByteMapTest(unittest.TestCase):
    def test_bijection_size(self):
        mapping = bytes_to_unicode()
        self.assertEqual(len(mapping), 256)
        self.assertEqual(len(set(mapping.values())), 256)
        self.assertEqual(set(mapping), set(range(256)))

    def test_reverse_mapping_roundtrip(self):
        mapping = bytes_to_unicode()
        reverse = {ch: b for b, ch in mapping.items()}
        for byte, char in mapping.items():
            self.assertEqual(reverse[char], byte)

    def test_known_values(self):
        mapping = bytes_to_unicode()
        self.assertEqual(mapping[32], "Ġ")  # 'Ġ' marks a leading space
        self.assertEqual(mapping[33], "!")
        self.assertEqual(mapping[126], "~")
        self.assertEqual(mapping[127], "ġ")  # 'ġ'
        self.assertEqual(mapping[160], "ł")  # 'ł'
        self.assertEqual(mapping[173], "Ń")  # 'Ń'
        self.assertEqual(mapping[255], "ÿ")  # 'ÿ'

    def test_byte_map_check_operation(self):
        report = evaluate_case(_load_fixture("multilingual_chat.json"))
        self.assertTrue(report["valid"])
        check = report["results"][0]
        self.assertEqual(check["bijection_size"], 256)
        self.assertEqual(check["mapped"]["0"], "Ā")
        self.assertEqual(check["mapped"]["32"], "Ġ")
        self.assertEqual(check["mapped"]["255"], "ÿ")


class AsciiFixtureTest(unittest.TestCase):
    def test_encode_decode(self):
        report = evaluate_case(_load_fixture("basic_ascii.json"))
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][0]["tokens"], ["hi"])
        self.assertEqual(report["results"][0]["ids"], [256])
        self.assertEqual(report["results"][1]["text"], "hi")

    def test_chat_budget(self):
        report = evaluate_case(_load_fixture("basic_ascii.json"))
        budget = report["results"][2]
        self.assertEqual(budget["total_tokens"], 8)
        self.assertEqual(budget["messages_tokens"], [5])
        self.assertFalse(budget["truncated"])


class MergeOrderTest(unittest.TestCase):
    def test_smallest_rank_wins_over_leftmost(self):
        # "b c" outranks "a b", so "abc" must merge b+c first even though the
        # leftmost candidate pair appears first.
        vocab = _byte_vocab(["ab", "bc"])
        tok = ByteLevelBPE(vocab, ["b c", "a b"])
        ids, tokens = tok.encode("abc")
        self.assertEqual(tokens, ["a", "bc"])
        self.assertEqual(tok.decode(ids)[0], "abc")

    def test_chain_merges_apply_iteratively(self):
        vocab = _byte_vocab(["ab", "abc"])
        tok = ByteLevelBPE(vocab, ["a b", "ab c"])
        _, tokens = tok.encode("abc")
        self.assertEqual(tokens, ["abc"])

    def test_merge_list_and_string_forms_match(self):
        vocab = _byte_vocab(["ab"])
        as_strings = ByteLevelBPE(vocab, ["a b"])
        as_lists = ByteLevelBPE(vocab, [["a", "b"]])
        self.assertEqual(as_strings.encode("ab")[0], as_lists.encode("ab")[0])

    def test_merge_without_rank_does_not_apply(self):
        vocab = _byte_vocab(["ab"])
        tok = ByteLevelBPE(vocab, [])
        self.assertEqual(tok.encode("ab")[1], ["a", "b"])


class UnicodeRoundTripTest(unittest.TestCase):
    def test_multilingual_encode_ids(self):
        report = evaluate_case(_load_fixture("multilingual_chat.json"))
        self.assertTrue(report["valid"])
        encoded = report["results"][1]
        self.assertEqual(
            encoded["ids"],
            [256, 256, 32, 105, 116, 263, 32, 264, 173, 265, 266, 501, 262, 500],
        )
        self.assertEqual(
            encoded["tokens"],
            ["aa", "aa", "Ġ", "i", "t", "'s", "Ġ", "ä¸", "Ń", "ðŁ", "ļĢ",
             "<|endoftext|>", "low", "<|end|>"],
        )
        self.assertEqual(encoded["byte_count"], len(
            "aaaa it's 中🚀<|endoftext|>low<|end|>".encode("utf-8")
        ))

    def test_contiguous_bytes_decode_as_utf8(self):
        report = evaluate_case(_load_fixture("multilingual_chat.json"))
        decoded = report["results"][2]
        self.assertEqual(decoded["text"], "中🚀")
        self.assertEqual(decoded["byte_count"], 7)

    def test_torn_utf8_raises_in_strict_mode(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        with self.assertRaises(BpeError):
            tok.decode([264], errors="strict")

    def test_torn_utf8_replaces_in_replace_mode(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        text, _ = tok.decode([264], errors="replace")
        self.assertEqual(text, "�")

    def test_emoji_bytes_are_complete_pair(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, tokens = tok.encode("🚀")
        self.assertEqual(tokens, ["ðŁ", "ļĢ"])
        self.assertEqual(tok.decode(ids)[0], "🚀")

    def test_special_token_decodes_verbatim(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        text, byte_count = tok.decode([501])
        self.assertEqual(text, "<|endoftext|>")
        self.assertEqual(byte_count, len("<|endoftext|>"))

    def test_normal_and_special_mix(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        text, _ = tok.decode([264, 173, 501, 265, 266])
        self.assertEqual(text, "中<|endoftext|>🚀")


class SpecialTokenTest(unittest.TestCase):
    def test_default_rejects_special_token(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        with self.assertRaises(BpeError):
            tok.encode("<|endoftext|>")

    def test_disallowed_text_encodes_token_as_plain_text(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, _ = tok.encode("<|end|>", allowed_special="none",
                            disallowed_special="text")
        self.assertNotIn(500, ids)
        self.assertEqual(tok.decode(ids)[0], "<|end|>")

    def test_allow_all_emits_special_id(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, tokens = tok.encode("<|endoftext|>", allowed_special="all")
        self.assertEqual(ids, [501])
        self.assertEqual(tokens, ["<|endoftext|>"])

    def test_allow_list_only_permits_listed_tokens(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, _ = tok.encode("<|end|><|endoftext|>",
                            allowed_special=["<|end|>"],
                            disallowed_special="text")
        self.assertEqual(ids[0], 500)
        self.assertNotIn(501, ids)
        self.assertEqual(tok.decode(ids)[0], "<|end|><|endoftext|>")

    def test_allow_list_raises_on_unlisted_token(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        with self.assertRaises(BpeError):
            tok.encode("<|im_start|>", allowed_special=["<|end|>"],
                       disallowed_special="raise")

    def test_longest_match_wins_for_prefix_tokens(self):
        vocab = _byte_vocab()
        tok = ByteLevelBPE(vocab, [], {
            "<|e|>": 500,
            "<|e|><|f|>": 501,
            "<|b|>": 502,
        })
        ids, tokens = tok.encode("<|e|><|f|>", allowed_special="all")
        self.assertEqual(ids, [501])
        self.assertEqual(tokens, ["<|e|><|f|>"])

    def test_unknown_allowed_name_is_harmless(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, _ = tok.encode("hi", allowed_special=["<|not-real|>"])
        self.assertEqual(tok.decode(ids)[0], "hi")

    def test_invalid_allowed_special_rejected(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        with self.assertRaises(BpeError):
            tok.encode("hi", allowed_special="some")
        with self.assertRaises(BpeError):
            tok.encode("hi", disallowed_special="ignore")

    def test_special_present_in_allow_list_but_text_mode_still_encodes_it(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        ids, _ = tok.encode("x<|end|>", allowed_special=["<|end|>"],
                            disallowed_special="raise")
        self.assertEqual(ids[-1], 500)


class ChatBudgetTest(unittest.TestCase):
    def test_multilingual_drop_and_truncate(self):
        report = evaluate_case(_load_fixture("multilingual_chat.json"))
        self.assertTrue(report["valid"])
        budget = report["results"][3]
        self.assertEqual(budget["dropped_indices"], [1])
        self.assertEqual(budget["kept_count"], 2)
        self.assertTrue(budget["truncated"])
        self.assertEqual(budget["last_content"], "中")
        self.assertEqual(budget["total_tokens"], 15)
        self.assertEqual(budget["messages_tokens"], [6, 6])

    def test_message_costs_sum_to_total_tokens(self):
        budget = evaluate_case(
            _load_fixture("multilingual_chat.json")
        )["results"][3]
        self.assertEqual(
            sum(budget["messages_tokens"]) + 3, budget["total_tokens"]
        )

    def test_truncation_never_splits_a_character(self):
        budget = evaluate_case(_load_fixture("multilingual_chat.json"))["results"][3]
        self.assertNotIn("�", budget["last_content"])
        self.assertNotEqual(budget["last_content"], "中\ud83d")

    def test_preserve_system_false_drops_system_first(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        op = {
            "op": "chat_budget",
            "max_tokens": 8,
            "preserve_system": False,
            "tokens_per_message": 3,
            "reply_primer": 3,
            "messages": [
                {"role": "system", "content": "ok"},
                {"role": "user", "content": "old history"},
                {"role": "user", "content": "中🚀"},
            ],
        }
        result = tok.chat_budget(op)
        self.assertEqual(result["dropped_indices"][0], 0)
        self.assertLessEqual(result["total_tokens"], 8)

    def test_fixed_overhead_exceeding_budget_errors(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        op = {
            "op": "chat_budget",
            "max_tokens": 2,
            "reply_primer": 3,
            "messages": [],
        }
        with self.assertRaises(BpeError):
            tok.chat_budget(op)

    def test_no_drop_when_within_budget(self):
        tok = _fixture_tokenizer("basic_ascii.json")
        op = {
            "op": "chat_budget",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
        }
        result = tok.chat_budget(op)
        self.assertEqual(result["dropped_indices"], [])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["last_content"], "hi")

    def test_name_tokens_are_charged(self):
        tok = _fixture_tokenizer("basic_ascii.json")
        op = {
            "op": "chat_budget",
            "max_tokens": 64,
            "tokens_per_message": 3,
            "tokens_per_name": 1,
            "messages": [{"role": "user", "content": "hi", "name": "user"}],
        }
        result = tok.chat_budget(op)
        # 3 overhead + 1 role + 1 name cost + 1 name token + 1 content.
        self.assertEqual(result["messages_tokens"], [7])

    def test_invalid_budget_fields_rejected(self):
        tok = _fixture_tokenizer("basic_ascii.json")
        for op in (
            {"op": "chat_budget", "max_tokens": -1, "messages": []},
            {"op": "chat_budget", "max_tokens": True, "messages": []},
            {"op": "chat_budget", "max_tokens": 4, "preserve_system": 1,
             "messages": []},
            {"op": "chat_budget", "max_tokens": 4,
             "messages": [{"role": "user"}]},
        ):
            with self.assertRaises(BpeError):
                tok.chat_budget(op)


class ValidationTest(unittest.TestCase):
    def test_vocab_must_cover_all_bytes(self):
        vocab = _byte_vocab()
        del vocab["Ā"]
        with self.assertRaises(BpeError):
            ByteLevelBPE(vocab, [])

    def test_duplicate_vocab_ids_rejected(self):
        vocab = _byte_vocab()
        vocab["aa"] = vocab["a"]
        with self.assertRaises(BpeError):
            ByteLevelBPE(vocab, [])

    def test_merge_unknown_symbol_rejected(self):
        with self.assertRaises(BpeError):
            ByteLevelBPE(_byte_vocab(), ["a zz"])

    def test_merge_missing_product_rejected(self):
        with self.assertRaises(BpeError):
            ByteLevelBPE(_byte_vocab(), ["a b"])

    def test_duplicate_merge_rejected(self):
        vocab = _byte_vocab(["ab"])
        with self.assertRaises(BpeError):
            ByteLevelBPE(vocab, ["a b", ["a", "b"]])

    def test_special_id_collision_rejected(self):
        with self.assertRaises(BpeError):
            ByteLevelBPE(_byte_vocab(), [], {"<|x|>": 5})

    def test_unsupported_split_mode_rejected(self):
        with self.assertRaises(BpeError):
            ByteLevelBPE(_byte_vocab(), [], split_mode="words")

    def test_invalid_case_report(self):
        report = evaluate_case({"name": "bad", "vocab": {}})
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertEqual(report["results"], [])

    def test_decode_unknown_id(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        with self.assertRaises(BpeError):
            tok.decode([999999])


class PretokenizationTest(unittest.TestCase):
    def test_leading_space_attaches_to_word(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        _, tokens = tok.encode(" low")
        self.assertEqual(tokens, ["Ġ", "low"])

    def test_punctuation_is_separate_pretoken(self):
        tok = _fixture_tokenizer("multilingual_chat.json")
        _, tokens = tok.encode("low!")
        self.assertEqual(tokens, ["low", "!"])

    def test_raw_mode_keeps_whole_text_as_one_segment(self):
        vocab = _byte_vocab(["ab"])
        tok = ByteLevelBPE(vocab, ["a b"], split_mode="raw")
        _, tokens = tok.encode("ab")
        self.assertEqual(tokens, ["ab"])


if __name__ == "__main__":
    unittest.main()

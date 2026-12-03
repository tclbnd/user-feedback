"""Unit tests for ctxtrim: estimation, validation, merging, and atomic trimming."""
import json
import unittest
from pathlib import Path

from ctxtrim import (
    ContextTrimError, estimate_message_tokens, estimate_part_tokens,
    estimate_text_tokens, evaluate_case, group_atomic_blocks,
    merge_consecutive_messages, normalize_config, trim_conversation,
    validate_messages,
)

ROOT = Path(__file__).resolve().parent.parent


def load_fixture(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


def trim_case(messages, config):
    return {"operations": [{"op": "trim", "messages": messages, "config": config}]}


class TokenFormulaTest(unittest.TestCase):
    def test_empty_text_is_zero(self):
        self.assertEqual(estimate_text_tokens(""), 0)

    def test_ascii_ceil_div_four(self):
        self.assertEqual(estimate_text_tokens("abcd"), 1)
        self.assertEqual(estimate_text_tokens("abcde"), 2)
        self.assertEqual(estimate_text_tokens("Hello world!"), 3)

    def test_utf8_chinese_billed_by_bytes(self):
        # 10 CJK chars -> 30 UTF-8 bytes -> ceil(30/4) = 8, not ceil(10/4) = 3.
        self.assertEqual(estimate_text_tokens("你是严谨的工程助手。"), 8)
        self.assertEqual(estimate_text_tokens("分析两张日志截图"), 6)

    def test_image_part_tokens(self):
        low = {"type": "image_url", "image_url": {"url": "https://x/1.png", "detail": "low"}}
        high = {"type": "image_url", "image_url": {"url": "https://x/2.png", "detail": "high"}}
        auto = {"type": "image_url", "image_url": {"url": "https://x/3.png", "detail": "auto"}}
        defaulted = {"type": "image_url", "image_url": {"url": "https://x/4.png"}}
        self.assertEqual(estimate_part_tokens(low), 85)
        self.assertEqual(estimate_part_tokens(high), 255)
        self.assertEqual(estimate_part_tokens(auto), 255)
        self.assertEqual(estimate_part_tokens(defaulted), 255)

    def test_image_part_custom_config(self):
        cfg = normalize_config({"image_low_tokens": 10, "image_high_tokens": 20})
        part = {"type": "image_url", "image_url": {"url": "https://x/1.png", "detail": "low"}}
        self.assertEqual(estimate_part_tokens(part, cfg), 10)

    def test_message_token_components(self):
        cfg = normalize_config(None)
        msg = {"role": "user", "name": "ops", "content": "abcd"}
        # 4 overhead + (1 + 1 name) + 1 content
        self.assertEqual(estimate_message_tokens(msg, cfg), 7)

    def test_tool_calls_and_tool_id_overhead(self):
        cfg = normalize_config(None)
        call = {"id": "c1", "name": "scan", "arguments": "{\"p\":\"/\"}"}
        assistant = {"role": "assistant", "content": None, "tool_calls": [call]}
        # 4 overhead + 6 + 1 (name "scan") + 3 (arguments, 9 bytes)
        self.assertEqual(estimate_message_tokens(assistant, cfg), 14)
        tool = {"role": "tool", "tool_call_id": "c1", "content": "done"}
        # 4 overhead + 1 content + 2 + 1 (tool_call_id "c1")
        self.assertEqual(estimate_message_tokens(tool, cfg), 8)


class ConfigValidationTest(unittest.TestCase):
    def test_integer_options_reject_bool_and_float(self):
        for key, bad in (("max_tokens", True), ("max_tokens", 1.5),
                         ("reserve_output_tokens", False), ("reserve_output_tokens", 0.5),
                         ("message_overhead", 4.0), ("reply_priming_tokens", True),
                         ("image_low_tokens", 1.0), ("image_high_tokens", False)):
            with self.assertRaises(ContextTrimError, msg=key):
                normalize_config({key: bad})

    def test_bounds_and_strategy(self):
        with self.assertRaises(ContextTrimError):
            normalize_config({"max_tokens": 0})
        with self.assertRaises(ContextTrimError):
            normalize_config({"reserve_output_tokens": -1})
        with self.assertRaises(ContextTrimError):
            normalize_config({"image_low_tokens": 0})
        with self.assertRaises(ContextTrimError):
            normalize_config({"strategy": "random"})
        with self.assertRaises(ContextTrimError):
            normalize_config({"merge_consecutive": "yes"})
        with self.assertRaises(ContextTrimError):
            normalize_config({"merge_separator": 3})

    def test_trim_requires_max_tokens(self):
        with self.assertRaises(ContextTrimError):
            normalize_config(None, require_max_tokens=True)

    def test_reserve_exceeding_max_tokens_rejected(self):
        rep = evaluate_case(trim_case([], {"max_tokens": 5, "reserve_output_tokens": 6}))
        self.assertFalse(rep["valid"])
        self.assertIn("available_budget", rep["error"])

    def test_reserve_equal_to_max_tokens_allowed(self):
        rep = evaluate_case(trim_case([], {"max_tokens": 5, "reserve_output_tokens": 5,
                                           "reply_priming_tokens": 0}))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["available_budget"], 0)


class MessageValidationTest(unittest.TestCase):
    def assert_invalid(self, messages, fragment=None):
        with self.assertRaises(ContextTrimError) as ctx:
            validate_messages(messages)
        if fragment:
            self.assertIn(fragment, str(ctx.exception))

    def test_empty_list_allowed(self):
        self.assertEqual(validate_messages([]), [])

    def test_default_ids_and_uniqueness(self):
        items = validate_messages([{"role": "user", "content": "hi"}])
        self.assertEqual(items[0]["id"], "m0")
        # Explicit id colliding with a positional default id is rejected.
        self.assert_invalid([{"role": "user", "content": "a"},
                             {"role": "user", "content": "b", "id": "m0"}],
                            "duplicate message id")

    def test_role_and_name_rules(self):
        self.assert_invalid([{"role": "bot", "content": "x"}], "role")
        self.assert_invalid([{"role": "user", "content": "x", "name": ""}], "name")
        self.assert_invalid([{"role": "user", "content": "x", "name": 7}], "name")

    def test_content_schema_by_role(self):
        self.assert_invalid([{"role": "system", "content": None}], "content")
        self.assert_invalid([{"role": "developer",
                              "content": [{"type": "text", "text": "x"}]}], "content")
        self.assert_invalid([{"role": "tool", "tool_call_id": "c", "content": None}], "content")
        self.assert_invalid([{"role": "user", "content": []}], "non-empty")
        self.assert_invalid([{"role": "assistant", "content": None}], "content")
        # assistant with tool_calls may carry null content
        ok = [{"role": "assistant", "content": None,
               "tool_calls": [{"id": "c", "name": "f", "arguments": "{}"}]},
              {"role": "tool", "tool_call_id": "c", "content": "r"}]
        self.assertEqual(len(validate_messages(ok)), 2)

    def test_part_schema(self):
        self.assert_invalid([{"role": "user", "content": [{"type": "text"}]}], "text")
        self.assert_invalid([{"role": "user", "content": [{"type": "image_url",
                             "image_url": {"url": ""}}]}], "url")
        self.assert_invalid([{"role": "user", "content": [{"type": "image_url",
                             "image_url": {"url": "u", "detail": "medium"}}]}], "detail")
        self.assert_invalid([{"role": "user", "content": [{"type": "audio"}]}], "unknown")

    def test_tool_call_id_rules(self):
        self.assert_invalid([{"role": "tool", "content": "r"}], "tool_call_id")
        self.assert_invalid([{"role": "user", "content": "x", "tool_call_id": "c"}],
                            "forbidden")

    def test_tool_calls_rules(self):
        self.assert_invalid([{"role": "user", "content": "x",
                              "tool_calls": [{"id": "c", "name": "f", "arguments": "{}"}]}],
                            "only allowed on assistant")
        self.assert_invalid([{"role": "assistant", "content": None,
                              "tool_calls": [{"id": "", "name": "f", "arguments": "{}"}]}],
                            "non-empty string id")
        self.assert_invalid([{"role": "assistant", "content": None,
                              "tool_calls": [{"id": "c", "name": "f", "arguments": {}}]}],
                            "string arguments")


class ToolChainIntegrityTest(unittest.TestCase):
    def assert_chain_error(self, messages, fragment):
        with self.assertRaises(ContextTrimError) as ctx:
            validate_messages(messages)
        self.assertIn(fragment, str(ctx.exception))

    @staticmethod
    def chain(tool_ids=("c1",), responses=("c1",)):
        calls = [{"id": c, "name": "f", "arguments": "{}"} for c in tool_ids]
        msgs = [{"role": "assistant", "content": None, "tool_calls": calls}]
        msgs += [{"role": "tool", "tool_call_id": t, "content": "r"} for t in responses]
        return msgs

    def test_valid_chain_any_order(self):
        msgs = self.chain(("a", "b"), ("b", "a"))
        self.assertEqual(len(validate_messages(msgs)), 3)

    def test_orphan_tool_message(self):
        self.assert_chain_error([{"role": "tool", "tool_call_id": "c1", "content": "r"}],
                                "orphan tool message")

    def test_unknown_tool_call_id(self):
        self.assert_chain_error(self.chain(("c1",), ("nope",)), "do not match")

    def test_missing_tool_response(self):
        self.assert_chain_error(self.chain(("c1", "c2"), ("c1",)), "missing tool responses")

    def test_duplicate_tool_response_id(self):
        self.assert_chain_error(self.chain(("c1", "c2"), ("c1", "c1")), "duplicate")

    def test_interleaved_message_breaks_chain(self):
        msgs = self.chain(("c1",), ())
        msgs.insert(1, {"role": "user", "content": "interrupt"})
        msgs.append({"role": "tool", "tool_call_id": "c1", "content": "r"})
        self.assert_chain_error(msgs, "missing tool responses")

    def test_globally_duplicate_tool_call_id(self):
        msgs = self.chain(("c1",), ("c1",)) + self.chain(("c1",), ("c1",))
        self.assert_chain_error(msgs, "duplicate tool_call id")


class MergeTest(unittest.TestCase):
    def test_merge_chain_and_separator(self):
        msgs = [{"id": "u1", "role": "user", "content": "a"},
                {"id": "u2", "role": "user", "content": "b"},
                {"id": "u3", "role": "user", "content": "c"}]
        merged, groups = merge_consecutive_messages(validate_messages(msgs), " | ")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], "u1")
        self.assertEqual(merged[0]["content"], "a | b | c")
        self.assertEqual(groups, [["u1", "u2", "u3"]])

    def test_merge_boundaries(self):
        # name mismatch, multimodal content, tool_calls, and tool role all block merging.
        msgs = [{"id": "u1", "role": "user", "content": "a"},
                {"id": "u2", "role": "user", "name": "bob", "content": "b"},
                {"id": "u3", "role": "user", "name": "bob",
                 "content": [{"type": "text", "text": "c"}]},
                {"id": "a1", "role": "assistant", "content": "x"},
                {"id": "a2", "role": "assistant", "content": "y",
                 "tool_calls": [{"id": "c", "name": "f", "arguments": "{}"}]},
                {"id": "t1", "role": "tool", "tool_call_id": "c", "content": "r"}]
        merged, groups = merge_consecutive_messages(validate_messages(msgs))
        self.assertEqual([m["id"] for m in merged], ["u1", "u2", "u3", "a1", "a2", "t1"])
        self.assertEqual(groups, [])


class AtomicGroupTest(unittest.TestCase):
    def test_tool_group_is_single_block(self):
        msgs = validate_messages([
            {"id": "u1", "role": "user", "content": "q"},
            {"id": "a1", "role": "assistant", "content": None,
             "tool_calls": [{"id": "c1", "name": "f", "arguments": "{}"},
                            {"id": "c2", "name": "g", "arguments": "{}"}]},
            {"id": "t2", "role": "tool", "tool_call_id": "c2", "content": "r2"},
            {"id": "t1", "role": "tool", "tool_call_id": "c1", "content": "r1"},
        ])
        blocks = group_atomic_blocks(msgs, normalize_config(None))
        self.assertEqual([b["kind"] for b in blocks], ["message", "tool_group"])
        self.assertEqual([m["id"] for m in blocks[1]["messages"]], ["a1", "t2", "t1"])
        self.assertEqual(blocks[1]["tokens"],
                         sum(estimate_message_tokens(m) for m in blocks[1]["messages"]))


class TrimPipelineTest(unittest.TestCase):
    def setUp(self):
        self.strict = evaluate_case(load_fixture("strict_context.json"))
        self.assertTrue(self.strict["valid"], self.strict["error"])

    def test_estimate_utf8_and_images(self):
        r = self.strict["results"][0]
        self.assertEqual(r["op"], "estimate")
        self.assertEqual([m["tokens"] for m in r["messages"]], [12, 352, 29, 8, 9])
        self.assertEqual(r["total_tokens"], 413)
        self.assertEqual(r["atomic_block_count"], 3)
        self.assertEqual(r["messages"][0]["pinned"], True)

    def test_developer_pinned_and_reserve_deducted(self):
        r = self.strict["results"][1]
        self.assertEqual(r["available_budget"], 50)
        self.assertEqual(r["pinned_tokens"], 15)
        # developer message pinned at top alongside system, tool group dropped atomically.
        self.assertEqual([m["id"] for m in r["messages"]], ["sys0", "dev1", "u_last"])
        self.assertEqual([m["pinned"] for m in r["messages"]], [True, True, False])
        self.assertEqual(r["dropped_message_ids"], ["a1", "t1"])
        self.assertEqual(r["dropped_block_count"], 1)
        self.assertEqual(r["total_tokens"], 26)

    def test_keep_first_user_protects_and_drops_atomically(self):
        r = self.strict["results"][2]
        self.assertEqual([m["id"] for m in r["messages"]], ["s0", "u1", "u2"])
        self.assertEqual(r["dropped_message_ids"], ["a_mid", "t_mid"])
        self.assertTrue(r["first_user_preserved"])
        self.assertEqual(r["total_tokens"], 23)

    def test_keep_first_user_last_resort_drop(self):
        r = self.strict["results"][3]
        self.assertEqual([m["id"] for m in r["messages"]], ["s0"])
        self.assertEqual(r["dropped_message_ids"], ["u1"])
        self.assertFalse(r["first_user_preserved"])
        self.assertEqual(r["total_tokens"], 8)

    def test_merge_consecutive_with_boundaries(self):
        r = self.strict["results"][4]
        self.assertEqual(r["merged_groups"], [["u1", "u2"], ["a1", "a2"]])
        self.assertEqual(r["input_message_count"], 10)
        self.assertEqual(r["post_merge_message_count"], 6)
        self.assertEqual(r["kept_message_count"], 8)
        self.assertEqual(r["dropped_message_ids"], [])
        self.assertEqual(r["total_tokens"], 71)
        ids = [m["id"] for m in r["messages"]]
        self.assertEqual(ids, ["s0", "s1", "u1", "u_named", "u_mm", "a1", "a_tc", "t_m"])
        merged_u = r["messages"][2]
        self.assertEqual(merged_u["content"], "Part one | Part two")
        self.assertEqual(merged_u["tokens"], 9)

    def test_multi_call_tool_group_atomic_drop(self):
        r = self.strict["results"][5]
        self.assertEqual([m["id"] for m in r["messages"]], ["s0", "u_fin"])
        self.assertEqual(r["dropped_message_ids"], ["a_multi", "t_b", "t_a"])
        self.assertEqual(r["dropped_block_count"], 1)
        self.assertEqual(r["dropped_message_count"], 3)
        self.assertEqual(r["total_tokens"], 16)

    def test_pinned_overflow_rejected(self):
        messages = [{"id": "s", "role": "system", "content": "x" * 100},
                    {"id": "u", "role": "user", "content": "hi"}]
        rep = evaluate_case(trim_case(messages, {"max_tokens": 10}))
        self.assertFalse(rep["valid"])
        self.assertIn("pinned", rep["error"])

    def test_first_user_preserved_null_without_user(self):
        messages = [{"id": "s", "role": "system", "content": "Pin."},
                    {"id": "a", "role": "assistant", "content": "ok"}]
        rep = evaluate_case(trim_case(messages, {"max_tokens": 50}))
        self.assertTrue(rep["valid"])
        self.assertIsNone(rep["results"][0]["first_user_preserved"])

    def test_invalid_chain_marks_case_invalid(self):
        messages = [{"id": "t", "role": "tool", "tool_call_id": "c", "content": "r"}]
        rep = evaluate_case(trim_case(messages, {"max_tokens": 50}))
        self.assertFalse(rep["valid"])
        self.assertEqual(rep["results"], [])
        self.assertIn("orphan", rep["error"])


class EvaluateCaseTest(unittest.TestCase):
    def test_basic_estimate(self):
        rep = evaluate_case(load_fixture("basic_context.json"))
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["op"], "estimate")
        self.assertEqual(r0["message_count"], 3)
        self.assertEqual(r0["total_tokens"], 30)

    def test_basic_fifo_trim(self):
        rep = evaluate_case(load_fixture("basic_context.json"))
        self.assertTrue(rep["valid"])
        r1 = rep["results"][1]
        self.assertEqual(r1["dropped_message_ids"], ["u1"])
        self.assertEqual([m["id"] for m in r1["messages"]], ["sys1", "a1", "u2"])
        self.assertEqual(r1["total_tokens"], 26)

    def test_non_dict_case_and_empty_operations(self):
        self.assertFalse(evaluate_case(None)["valid"])
        rep = evaluate_case({"operations": []})
        self.assertFalse(rep["valid"])
        self.assertIn("non-empty", rep["error"])

    def test_default_name_from_stem(self):
        rep = evaluate_case({"operations": [{"op": "estimate", "messages": []}]},
                            default_name="stem_name")
        self.assertEqual(rep["name"], "stem_name")
        self.assertTrue(rep["valid"])

    def test_unknown_op_rejected(self):
        rep = evaluate_case({"operations": [{"op": "trim_harder", "messages": []}]})
        self.assertFalse(rep["valid"])
        self.assertIn("unknown op", rep["error"])


if __name__ == "__main__":
    unittest.main()


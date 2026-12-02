"""Unit tests for ssetool: WHATWG SSE parsing, concurrent tool-call
reassembly, and usage/cost attribution."""
import json
import unittest
from pathlib import Path

from ssetool import SseError, evaluate_case, parse_sse_stream, reassemble_stream

ROOT = Path(__file__).resolve().parent.parent


def delta_frame(delta, finish=None, fid="r1", model="m", usage=None):
    choice = {"index": 0, "delta": delta}
    if finish is not None:
        choice["finish_reason"] = finish
    frame = {"id": fid, "model": model, "choices": [choice]}
    if usage is not None:
        frame["usage"] = usage
    return frame


def stream_chunks(*frames, done=True, tail_usage=None):
    chunks = [f"data: {json.dumps(f)}\n\n" for f in frames]
    if tail_usage is not None:
        chunks.append(f"data: {json.dumps(tail_usage)}\n\n")
    if done:
        chunks.append("data: [DONE]\n\n")
    return chunks


def llm_case(chunks, **kw):
    case = {"name": "t", "mode": "llm_stream", "chunks": chunks}
    case.update(kw)
    return case


class SseParserTest(unittest.TestCase):
    def test_bom_split_across_chunks(self):
        sse = parse_sse_stream([b"\xef", b"\xbb", b"\xbfdata: hi\n\n"])
        self.assertEqual(sse["events"], [{"event": "message", "data": "hi", "id": ""}])

    def test_only_leading_bom_stripped(self):
        sse = parse_sse_stream(["﻿﻿data: x\n\n".encode("utf-8")])
        # Second BOM becomes part of the field name ("﻿data"), which is
        # an unknown field and therefore ignored.
        self.assertEqual(sse["events"], [])

    def test_multibyte_utf8_split_across_chunks(self):
        raw = "data: 北京\n\n".encode("utf-8")
        sse = parse_sse_stream([raw[:8], raw[8:9], raw[9:]])
        self.assertEqual(sse["events"][0]["data"], "北京")

    def test_invalid_utf8_replaced_not_raised(self):
        sse = parse_sse_stream([b"data: \xff\xfe\n\n"])
        self.assertEqual(sse["events"][0]["data"], "��")

    def test_crlf_split_across_chunks_not_double_dispatched(self):
        sse = parse_sse_stream([b"data: a\r", b"\ndata: b\r", b"\n\n"])
        self.assertEqual(sse["event_count"], 1)
        self.assertEqual(sse["events"][0]["data"], "a\nb")

    def test_cr_only_line_terminator(self):
        sse = parse_sse_stream([b"data: a\r\rdata: b\r\r"])
        self.assertEqual([e["data"] for e in sse["events"]], ["a", "b"])

    def test_comments_counted(self):
        sse = parse_sse_stream([b": heartbeat\n:open\ndata: x\n\n"])
        self.assertEqual(sse["comments_ignored"], 2)
        self.assertEqual(sse["event_count"], 1)

    def test_single_space_strip_and_tab_preserved(self):
        sse = parse_sse_stream(["data:  x\ndata:\ty\n\n".encode("utf-8")])
        self.assertEqual(sse["events"][0]["data"], " x\n\ty")

    def test_field_without_colon_means_empty_value(self):
        sse = parse_sse_stream([b"data\n\n"])
        self.assertEqual(sse["events"], [{"event": "message", "data": "", "id": ""}])

    def test_id_with_nul_ignored_and_id_committed_on_blank(self):
        sse = parse_sse_stream([b"id: good\n\nid: ba\x00d\ndata: x\n\n"])
        self.assertEqual(sse["last_event_id"], "good")
        self.assertEqual(sse["events"][0]["id"], "good")

    def test_retry_only_ascii_digits(self):
        sse = parse_sse_stream([b"retry: 3000\nretry: abc\nretry: 12x\nretry:\ndata: x\n\n"])
        self.assertEqual(sse["retry_ms"], 3000)

    def test_eof_discards_unterminated_buffers(self):
        sse = parse_sse_stream([b"data: dispatched\n\nid: late\ndata: pending\n"])
        self.assertEqual(sse["event_count"], 1)
        self.assertEqual(sse["last_event_id"], "")

    def test_event_buffer_reset_and_case_sensitive_fields(self):
        sse = parse_sse_stream([b"event: stale\n\nData: x\ndata: y\n\n"])
        self.assertEqual(sse["events"], [{"event": "message", "data": "y", "id": ""}])

    def test_raw_chunks_must_be_bytes(self):
        with self.assertRaises(SseError):
            parse_sse_stream(["data: x\n\n"])


class FixtureTest(unittest.TestCase):
    def test_basic_chat_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_chat.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["message"]["content"], "Checking weather.")
        self.assertEqual(len(report["message"]["tool_calls"]), 1)
        self.assertEqual(report["message"]["tool_calls"][0]["arguments"], {"city": "Tokyo"})
        self.assertEqual(report["usage"]["total_tokens"], 164)
        self.assertEqual(report["attribution"]["cost_pico_usd"], 74000000)
        self.assertEqual(report["attribution"]["cost_micro_usd"], 74)

    def test_parallel_tools_stream_fixture(self):
        case = json.loads((ROOT / "fixtures/parallel_tools_stream.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])

        sse = report["sse"]
        self.assertEqual(sse["event_count"], 6)
        self.assertEqual(sse["comments_ignored"], 1)
        self.assertEqual(sse["last_event_id"], "seq-10")
        self.assertEqual(sse["retry_ms"], 2500)
        self.assertEqual(sse["passthrough_events"], [{"event": "ping", "data": "ok", "id": "seq-10"}])

        msg = report["message"]
        self.assertEqual(msg["response_id"], "chatcmpl-par-09")
        self.assertEqual(msg["model"], "gpt-4.1")
        self.assertEqual(msg["role"], "assistant")
        self.assertEqual(msg["content"], "正在并行检索：北京天气与汇率 🚀")
        self.assertEqual(msg["finish_reason"], "tool_calls")
        self.assertTrue(msg["done"])
        self.assertEqual(
            [(t["index"], t["id"], t["name"], t["chunk_count"]) for t in msg["tool_calls"]],
            [(0, "call_wx_0", "lookup_weather", 2), (1, "call_fx_1", "convert_currency", 2)],
        )
        self.assertEqual(msg["tool_calls"][0]["arguments"], {"city": "北京", "unit": "celsius"})
        self.assertEqual(
            msg["tool_calls"][1]["arguments"], {"from": "USD", "to": "CNY", "amount": 100}
        )

        self.assertEqual(
            report["usage"],
            {
                "prompt_tokens": 500, "uncached_prompt_tokens": 300, "cached_tokens": 200,
                "completion_tokens": 53, "visible_completion_tokens": 40,
                "reasoning_tokens": 13, "total_tokens": 553,
            },
        )
        attr = report["attribution"]
        self.assertEqual(attr["visible_output_bytes"], 149)
        self.assertEqual(attr["unattributed_output_tokens"], 0)
        self.assertEqual(
            [(it["target"], it["utf8_bytes"], it["attributed_tokens"]) for it in attr["items"]],
            [("content", 47, 13), ("tool_call:0", 48, 13), ("tool_call:1", 54, 14)],
        )
        self.assertEqual(attr["cost_pico_usd"], 1470000000)
        self.assertEqual(attr["cost_micro_usd"], 1470)


class ToolCallReassemblyTest(unittest.TestCase):
    def test_interleaved_slots_reassemble_independently(self):
        chunks = stream_chunks(
            delta_frame({"tool_calls": [
                {"index": 0, "id": "c0", "function": {"name": "f0", "arguments": "{\"a\":"}},
                {"index": 1, "id": "c1", "function": {"name": "f1", "arguments": "{\"b\":"}},
            ]}),
            delta_frame({"tool_calls": [
                {"index": 1, "function": {"arguments": "2}"}},
                {"index": 0, "function": {"arguments": "1}"}},
            ]}, finish="tool_calls"),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        tools = report["message"]["tool_calls"]
        self.assertEqual([t["index"] for t in tools], [0, 1])
        self.assertEqual(tools[0]["arguments"], {"a": 1})
        self.assertEqual(tools[1]["arguments"], {"b": 2})
        self.assertEqual([t["chunk_count"] for t in tools], [2, 2])

    def test_null_and_empty_metadata_on_later_chunks_ok(self):
        chunks = stream_chunks(
            delta_frame({"tool_calls": [
                {"index": 0, "id": "c0", "function": {"name": "f", "arguments": "{\"a\":"}}]}),
            delta_frame({"tool_calls": [
                {"index": 0, "id": None, "function": {"name": "", "arguments": "1}"}}]},
                finish="tool_calls"),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["message"]["tool_calls"][0]["id"], "c0")
        self.assertEqual(report["message"]["tool_calls"][0]["name"], "f")

    def test_non_contiguous_indices_rejected(self):
        chunks = stream_chunks(
            delta_frame({"tool_calls": [
                {"index": 1, "id": "c1", "function": {"name": "f", "arguments": "{}"}}]},
                finish="tool_calls"),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("contiguous", report["error"])

    def test_negative_and_non_integer_index_rejected(self):
        for bad in (-1, "0", 1.5, True):
            chunks = stream_chunks(
                delta_frame({"tool_calls": [
                    {"index": bad, "id": "c", "function": {"name": "f", "arguments": "{}"}}]},
                    finish="tool_calls"),
            )
            report = evaluate_case(llm_case(chunks))
            self.assertFalse(report["valid"], f"index {bad!r} should be rejected")

    def test_conflicting_tool_id_or_name_rejected(self):
        for clash in ({"id": "other"}, {"function": {"name": "other", "arguments": "1}"}}):
            chunks = stream_chunks(
                delta_frame({"tool_calls": [
                    {"index": 0, "id": "c0", "function": {"name": "f", "arguments": "{\"a\":"}}]}),
                delta_frame({"tool_calls": [dict({"index": 0}, **clash)]}, finish="tool_calls"),
            )
            report = evaluate_case(llm_case(chunks))
            self.assertFalse(report["valid"], f"{clash} should be rejected")

    def test_arguments_must_parse_to_object(self):
        for bad_args in ("[1,2]", "\"str\"", "123", "{\"a\":"):
            chunks = stream_chunks(
                delta_frame({"tool_calls": [
                    {"index": 0, "id": "c", "function": {"name": "f", "arguments": bad_args}}]},
                    finish="tool_calls"),
            )
            report = evaluate_case(llm_case(chunks))
            self.assertFalse(report["valid"], f"args {bad_args!r} should be rejected")

    def test_tool_calls_finish_with_zero_tools_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "hi"}, finish="tool_calls"))
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("zero tool calls", report["error"])


class StreamLifecycleTest(unittest.TestCase):
    def test_missing_done_rejected_by_default(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop"), done=False)
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("[DONE]", report["error"])

    def test_require_done_false_allows_early_eof(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop"), done=False)
        report = evaluate_case(llm_case(chunks, require_done=False))
        self.assertTrue(report["valid"], report["error"])
        self.assertFalse(report["message"]["done"])

    def test_event_after_done_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop"))
        chunks.append(f"data: {json.dumps(delta_frame({'content': 'y'}))}\n\n")
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("after [DONE]", report["error"])

    def test_passthrough_event_after_done_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop"))
        chunks.append("event: ping\ndata: late\n\n")
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])

    def test_duplicate_done_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop"))
        chunks.append("data: [DONE]\n\n")
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("duplicate", report["error"])

    def test_missing_finish_reason_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "x"}))
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("finish_reason", report["error"])

    def test_delta_after_finish_rejected(self):
        chunks = stream_chunks(
            delta_frame({"content": "x"}, finish="stop"),
            delta_frame({"content": "y"}),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("after finish_reason", report["error"])

    def test_malformed_json_frame_rejected(self):
        report = evaluate_case(llm_case(["data: {not json}\n\n", "data: [DONE]\n\n"]))
        self.assertFalse(report["valid"])
        self.assertIn("invalid json", report["error"])

    def test_non_object_frame_rejected(self):
        report = evaluate_case(llm_case(["data: [1,2]\n\n", "data: [DONE]\n\n"]))
        self.assertFalse(report["valid"])

    def test_conflicting_metadata_rejected(self):
        for kw in ({"fid": "other"}, {"model": "other"}):
            chunks = stream_chunks(
                delta_frame({"content": "a"}),
                delta_frame({"content": "b"}, finish="stop", **kw),
            )
            report = evaluate_case(llm_case(chunks))
            self.assertFalse(report["valid"], f"{kw} should be rejected")

    def test_conflicting_role_rejected(self):
        chunks = stream_chunks(
            delta_frame({"role": "assistant"}),
            delta_frame({"role": "system"}, finish="stop"),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("role", report["error"])

    def test_passthrough_events_collected(self):
        chunks = ["event: ping\ndata: ok\n\n"] + stream_chunks(
            delta_frame({"content": "x"}, finish="stop"))
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(
            report["sse"]["passthrough_events"], [{"event": "ping", "data": "ok", "id": ""}])

    def test_event_filter_routes_custom_types(self):
        chunks = [
            "event: chunk\n" + f"data: {json.dumps(delta_frame({'content': 'x'}, finish='stop'))}\n\n",
            "event: chunk\ndata: [DONE]\n\n",
        ]
        report = evaluate_case(llm_case(chunks, event_filter=["chunk"]))
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["message"]["content"], "x")


class UsageAttributionTest(unittest.TestCase):
    USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def test_null_usage_ignored_and_standalone_usage_frame(self):
        null_usage_frame = dict(delta_frame({"content": "he"}), usage=None)
        chunks = stream_chunks(
            null_usage_frame,
            delta_frame({"content": "y"}, finish="stop"),
            tail_usage={"id": "r1", "model": "m", "choices": [], "usage": self.USAGE},
        )
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["message"]["content"], "hey")
        self.assertEqual(report["usage"]["total_tokens"], 15)

    def test_duplicate_usage_rejected(self):
        chunks = stream_chunks(
            delta_frame({"content": "x"}, finish="stop", usage=self.USAGE),
            tail_usage={"id": "r1", "model": "m", "choices": [], "usage": self.USAGE},
        )
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("usage", report["error"])

    def test_total_tokens_mismatch_rejected(self):
        bad = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99}
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop", usage=bad))
        report = evaluate_case(llm_case(chunks))
        self.assertFalse(report["valid"])
        self.assertIn("total_tokens", report["error"])

    def test_cached_and_reasoning_token_split(self):
        usage = {
            "prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140,
            "prompt_tokens_details": {"cached_tokens": 30},
            "completion_tokens_details": {"reasoning_tokens": 15},
        }
        chunks = stream_chunks(delta_frame({"content": "abcd"}, finish="stop", usage=usage))
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        u = report["usage"]
        self.assertEqual(u["uncached_prompt_tokens"], 70)
        self.assertEqual(u["visible_completion_tokens"], 25)

    def test_largest_remainder_tie_breaks_in_item_order(self):
        # content "a" (1 byte) vs tool_call:0 name "f" + args "" ... use 1-byte
        # weights on both items and a single visible token: tie goes to content.
        chunks = stream_chunks(
            delta_frame({"content": "a", "tool_calls": [
                {"index": 0, "id": "c", "function": {"name": "", "arguments": "{}"}}]},
                finish="tool_calls",
                usage={"prompt_tokens": 0, "completion_tokens": 1, "total_tokens": 1}),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        items = report["attribution"]["items"]
        # content: 1 byte; tool_call:0: 0 (name) + 2 ("{}") = 2 bytes → no tie,
        # token goes to the larger remainder (tool_call:0).
        self.assertEqual([it["attributed_tokens"] for it in items], [0, 1])

    def test_largest_remainder_exact_tie_goes_to_content(self):
        # 2 bytes content vs 2 bytes tool args, 1 visible token → content wins.
        chunks = stream_chunks(
            delta_frame({"content": "ab", "tool_calls": [
                {"index": 0, "id": "c", "function": {"name": "", "arguments": "{}"}}]},
                finish="tool_calls",
                usage={"prompt_tokens": 0, "completion_tokens": 1, "total_tokens": 1}),
        )
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        items = report["attribution"]["items"]
        self.assertEqual([it["attributed_tokens"] for it in items], [1, 0])

    def test_zero_output_bytes_all_unattributed(self):
        chunks = stream_chunks(
            delta_frame({}, finish="stop",
                        usage={"prompt_tokens": 0, "completion_tokens": 7, "total_tokens": 7}))
        report = evaluate_case(llm_case(chunks))
        self.assertTrue(report["valid"], report["error"])
        attr = report["attribution"]
        self.assertEqual(attr["visible_output_bytes"], 0)
        self.assertEqual(attr["unattributed_output_tokens"], 7)
        self.assertEqual(attr["items"][0]["attributed_tokens"], 0)

    def test_cost_rate_defaults_and_half_up_rounding(self):
        usage = {
            "prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4,
            "prompt_tokens_details": {"cached_tokens": 1},
            "completion_tokens_details": {"reasoning_tokens": 1},
        }
        # visible = 0 → unattributed path; cost still exact:
        # pico = 2*10 + 1*10 (cached defaults to input) + 0*20 + 1*20
        #      (reasoning defaults to output) = 50 → micro = (50+500000)//1e6 = 1? no: 0.
        chunks = stream_chunks(
            delta_frame({}, finish="stop", usage=usage),
        )
        report = evaluate_case(llm_case(
            chunks, pricing={"input_per_m": 10, "output_per_m": 20}))
        self.assertTrue(report["valid"], report["error"])
        attr = report["attribution"]
        self.assertEqual(attr["cost_pico_usd"], 50)
        self.assertEqual(attr["cost_micro_usd"], 0)

    def test_cost_micro_rounds_half_up(self):
        usage = {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1}
        chunks = stream_chunks(delta_frame({}, finish="stop", usage=usage))
        report = evaluate_case(llm_case(
            chunks, pricing={"input_per_m": 500000, "output_per_m": 0}))
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["attribution"]["cost_pico_usd"], 500000)
        self.assertEqual(report["attribution"]["cost_micro_usd"], 1)


class CaseValidationTest(unittest.TestCase):
    def test_basic_sse_only_text_event(self):
        case = {
            "name": "simple_sse",
            "mode": "sse_only",
            "chunks": ["id: 1\nevent: notice\ndata: hello\n\n"],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["events"], [{"event": "notice", "data": "hello", "id": "1"}])
        self.assertEqual(report["sse"]["last_event_id"], "1")

    def test_both_payload_kinds_rejected(self):
        report = evaluate_case({"chunks": ["data: x\n\n"], "chunks_b64": ["ZGF0YTogeQo="]})
        self.assertFalse(report["valid"])
        self.assertIn("exactly one", report["error"])

    def test_missing_payload_rejected(self):
        report = evaluate_case({"name": "empty"})
        self.assertFalse(report["valid"])

    def test_invalid_base64_rejected(self):
        report = evaluate_case({"chunks_b64": ["!!!not-base64!!!"]})
        self.assertFalse(report["valid"])
        self.assertIn("base64", report["error"])

    def test_invalid_event_filter_rejected(self):
        report = evaluate_case(llm_case(["data: [DONE]\n\n"], event_filter=[]))
        self.assertFalse(report["valid"])

    def test_invalid_pricing_rejected(self):
        chunks = stream_chunks(delta_frame({"content": "x"}, finish="stop", usage=self.USAGE))
        report = evaluate_case(llm_case(chunks, pricing={"input_per_m": -1, "output_per_m": 0}))
        self.assertFalse(report["valid"])

    USAGE = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}


if __name__ == "__main__":
    unittest.main()

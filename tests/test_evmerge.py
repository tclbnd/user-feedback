import json
import unittest
from pathlib import Path

from evmerge import evaluate_case, parse_tool_input

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def start(output_tokens=0, input_tokens=1):
    return {
        "type": "message_start",
        "message": {
            "id": "m",
            "model": "x",
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        },
    }


def ping():
    return {"type": "ping"}


def block_start(index, block):
    return {"type": "content_block_start", "index": index, "content_block": block}


def text_block(index, text=""):
    return block_start(index, {"type": "text", "text": text})


def reasoning_block(index, reasoning=""):
    return block_start(index, {"type": "reasoning", "reasoning": reasoning})


def tool_block(index, call_id, name):
    return block_start(
        index,
        {"type": "tool_use", "id": call_id, "name": name, "input": {}},
    )


def delta(index, value):
    return {"type": "content_block_delta", "index": index, "delta": value}


def text_delta(index, text):
    return delta(index, {"type": "text_delta", "text": text})


def reasoning_delta(index, reasoning):
    return delta(index, {"type": "reasoning_delta", "reasoning": reasoning})


def json_delta(index, partial_json):
    return delta(index, {"type": "input_json_delta", "partial_json": partial_json})


def block_stop(index):
    return {"type": "content_block_stop", "index": index}


def message_delta(output_tokens, stop_reason="end_turn", stop_sequence=None):
    return {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": stop_sequence},
        "usage": {"output_tokens": output_tokens},
    }


def message_stop():
    return {"type": "message_stop"}


class BasicStreamTest(unittest.TestCase):
    def test_single_text_block(self):
        rep = load("basic_evmerge.json")
        self.assertEqual(rep["status"], "complete")
        self.assertEqual(rep["message"]["content"], [{"index": 0, "type": "text", "text": "订单 A-1024 已发货。"}])
        self.assertEqual(rep["message"]["usage"], {"input_tokens": 12, "output_tokens": 9})

    def test_missing_message_start(self):
        rep = evaluate_case({"name": "t", "events": [ping(), message_stop()]})
        self.assertEqual((rep["status"], rep["error_code"], rep["error_index"]), ("error", "MISSING_MESSAGE_START", 1))

    def test_delta_type_mismatch(self):
        rep = evaluate_case({"name": "t", "events": [
            start(),
            text_block(0),
            reasoning_delta(0, "x"),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]), ("DELTA_TYPE_MISMATCH", 2))


class ParallelToolMergeRegressionTest(unittest.TestCase):
    """Regression for interleaved parallel tool calls sharing one current slot."""

    def test_interleaved_tool_fragments_are_routed_by_index(self):
        events = [
            start(output_tokens=2),
            tool_block(0, "call_order", "lookup_order"),
            tool_block(1, "call_track", "track_parcel"),
            json_delta(0, '{"order_id":'),
            json_delta(1, '{"carrier": "SF",'),
            json_delta(0, '"A-1024"}'),
            json_delta(1, '"waybill": "SF77"}'),
            block_stop(0),
            block_stop(1),
            message_delta(31, None, None),
            message_delta(57, "tool_use"),
            message_stop(),
        ]

        rep = evaluate_case({"name": "parallel-tool-calls", "events": events})

        self.assertEqual(rep["status"], "complete", rep)
        self.assertIsNone(rep["error_code"])
        self.assertIsNone(rep["error_index"])

        content = rep["message"]["content"]
        self.assertEqual([block["index"] for block in content], [0, 1])
        self.assertEqual(content[0], {
            "index": 0,
            "type": "tool_use",
            "id": "call_order",
            "name": "lookup_order",
            "input": {"order_id": "A-1024"},
        })
        self.assertEqual(content[1], {
            "index": 1,
            "type": "tool_use",
            "id": "call_track",
            "name": "track_parcel",
            "input": {"carrier": "SF", "waybill": "SF77"},
        })

        # The final message_delta is a cumulative usage snapshot.  The two
        # snapshots must replace, not add to, the start value or each other.
        self.assertEqual(
            rep["message"]["usage"],
            {"input_tokens": 1, "output_tokens": 57},
        )
        self.assertEqual(rep["message"]["stop_reason"], "tool_use")

    def test_strict_fixture_merges_all_interleaved_block_types(self):
        rep = load("strict_evmerge.json")

        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual(rep["error_code"], None)
        self.assertEqual(rep["error_index"], None)
        self.assertEqual(rep["message"]["usage"], {"input_tokens": 240, "output_tokens": 57})
        self.assertEqual(rep["message"]["stop_reason"], "tool_use")
        self.assertEqual(rep["message"]["content"], [
            {
                "index": 0,
                "type": "reasoning",
                "reasoning": "需要同时查物流，再决定话术。",
            },
            {
                "index": 1,
                "type": "text",
                "text": "正在查询订单与物流。",
            },
            {
                "index": 2,
                "type": "tool_use",
                "id": "call_a",
                "name": "lookup_order",
                "input": {"order_id": "A-1024"},
            },
            {
                "index": 3,
                "type": "tool_use",
                "id": "call_b",
                "name": "track_parcel",
                "input": {"carrier": "SF", "waybill": "SF77"},
            },
        ])

    def test_parallel_blocks_remain_independent_when_stop_order_reversed(self):
        events = [
            start(),
            tool_block(7, "call_a", "a"),
            text_block(3, "before"),
            tool_block(9, "call_b", "b"),
            json_delta(7, '{"a": 1}'),
            text_delta(3, " middle"),
            json_delta(9, '{"b": 2}'),
            block_stop(9),
            block_stop(3),
            block_stop(7),
            message_delta(12, "tool_use"),
            message_stop(),
        ]

        rep = evaluate_case({"name": "reverse-stop-order", "events": events})

        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual([item["index"] for item in rep["message"]["content"]], [3, 7, 9])
        by_index = {item["index"]: item for item in rep["message"]["content"]}
        self.assertEqual(by_index[3]["text"], "before middle")
        self.assertEqual(by_index[7]["input"], {"a": 1})
        self.assertEqual(by_index[9]["input"], {"b": 2})


class UsageAndStopMergeTest(unittest.TestCase):
    def test_last_cumulative_output_usage_wins(self):
        events = [
            start(output_tokens=10),
            message_delta(20, "end_turn"),
            message_delta(35, "end_turn"),
            message_stop(),
        ]
        rep = evaluate_case({"name": "cumulative-usage", "events": events})
        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual(rep["message"]["usage"]["output_tokens"], 35)

    def test_null_stop_fields_do_not_erase_previous_values(self):
        events = [
            start(),
            message_delta(8, "stop_sequence", "END"),
            message_delta(9, None, None),
            message_stop(),
        ]
        rep = evaluate_case({"name": "stop-merge", "events": events})
        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual(rep["message"]["stop_reason"], "stop_sequence")
        self.assertEqual(rep["message"]["stop_sequence"], "END")

    def test_stop_pair_can_be_merged_from_separate_snapshots(self):
        events = [
            start(),
            message_delta(8, None, "END_SEQUENCE"),
            message_delta(9, "stop_sequence", None),
            message_stop(),
        ]
        rep = evaluate_case({"name": "stop-pair-merge", "events": events})
        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual(rep["message"]["stop_reason"], "stop_sequence")
        self.assertEqual(rep["message"]["stop_sequence"], "END_SEQUENCE")

    def test_usage_regression_is_protocol_error(self):
        events = [
            start(output_tokens=10),
            message_delta(20, "end_turn"),
            message_delta(15, "end_turn"),
            message_stop(),
        ]
        rep = evaluate_case({"name": "usage-regression", "events": events})
        self.assertEqual((rep["status"], rep["error_code"], rep["error_index"]),
                         ("error", "USAGE_REGRESSED", 2))


class StrictRfc8259ToolInputTest(unittest.TestCase):
    def test_empty_tool_buffer_becomes_empty_object(self):
        self.assertEqual(parse_tool_input(""), {})
        self.assertEqual(parse_tool_input("{}"), {})

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_tool_input('{"order_id": "A-1", "order_id": "A-2"}')

    def test_non_rfc_constants_are_rejected(self):
        for fragment in ('{"value": NaN}', '{"value": Infinity}', '{"value": -Infinity}'):
            with self.subTest(fragment=fragment):
                with self.assertRaises(ValueError):
                    parse_tool_input(fragment)

    def test_invalid_concatenated_tool_input_reports_code_and_stop_index(self):
        events = [
            start(),
            tool_block(0, "call_bad", "bad_tool"),
            json_delta(0, '{"order_id": '),
            block_stop(0),
            message_delta(1, "tool_use"),
            message_stop(),
        ]
        rep = evaluate_case({"name": "invalid-tool-json", "events": events})
        self.assertEqual((rep["status"], rep["error_code"], rep["error_index"]),
                         ("error", "INVALID_TOOL_INPUT", 3))
        self.assertIsNone(rep["message"])


class EventStateMachineTest(unittest.TestCase):
    def test_duplicate_message_start(self):
        rep = evaluate_case({"name": "dup-start", "events": [start(), start()]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("DUPLICATE_MESSAGE_START", 1))

    def test_duplicate_block_index(self):
        rep = evaluate_case({"name": "dup-block", "events": [
            start(),
            tool_block(0, "a", "a"),
            tool_block(0, "b", "b"),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("DUPLICATE_BLOCK_INDEX", 2))

    def test_delta_for_unknown_block(self):
        rep = evaluate_case({"name": "unknown-block", "events": [
            start(),
            text_delta(4, "x"),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("UNKNOWN_BLOCK", 1))

    def test_delta_after_block_stop_is_closed(self):
        rep = evaluate_case({"name": "closed-block", "events": [
            start(),
            text_block(0),
            block_stop(0),
            text_delta(0, "late"),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("BLOCK_CLOSED", 3))

    def test_unclosed_block_at_message_stop(self):
        rep = evaluate_case({"name": "unclosed", "events": [
            start(),
            text_block(0, "partial"),
            message_stop(),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("UNCLOSED_BLOCK", 2))

    def test_truncated_stream_uses_event_count_index(self):
        rep = evaluate_case({"name": "truncated", "events": [start(), text_block(0)]})
        self.assertEqual((rep["status"], rep["error_code"], rep["error_index"]),
                         ("error", "TRUNCATED", 2))

    def test_missing_stop_reason(self):
        rep = evaluate_case({"name": "missing-reason", "events": [
            start(),
            message_delta(1, None, None),
            message_stop(),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("MISSING_STOP_REASON", 2))

    def test_late_event_after_message_stop(self):
        rep = evaluate_case({"name": "late", "events": [
            start(),
            message_delta(1, "end_turn"),
            message_stop(),
            message_delta(2, "end_turn"),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("LATE_EVENT", 3))

    def test_ping_after_message_stop_is_ignored(self):
        rep = evaluate_case({"name": "trailing-ping", "events": [
            start(),
            message_delta(1, "end_turn"),
            message_stop(),
            ping(),
        ]})
        self.assertEqual(rep["status"], "complete", rep)
        self.assertEqual(rep["message"]["stop_reason"], "end_turn")

    def test_block_event_after_message_delta_is_out_of_order(self):
        rep = evaluate_case({"name": "out-of-order", "events": [
            start(),
            text_block(0),
            block_stop(0),
            message_delta(1, "end_turn"),
            text_block(1),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("OUT_OF_ORDER", 4))

    def test_stop_sequence_without_sequence_value_is_mismatch(self):
        rep = evaluate_case({"name": "stop-mismatch", "events": [
            start(),
            message_delta(1, "stop_sequence", None),
            message_stop(),
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]),
                         ("STOP_REASON_MISMATCH", 1))


if __name__ == "__main__":
    unittest.main()

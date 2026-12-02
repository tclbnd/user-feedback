"""Tests for RESP2/RESP3 stream parsing and routing."""
import base64
import json
import unittest
from pathlib import Path

from resp3router import RespError, evaluate_case, parse_stream

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def run(raw):
    return evaluate_case({"name": "case", "raw": raw})


class TestRespSmoke(unittest.TestCase):
    def test_parses_basic_resp2_fixture(self):
        case = json.loads((FIXTURES / "basic_resp2.json").read_text(encoding="utf-8"))
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 6)
        self.assertEqual(out["replies"][0], {"type": "simple_string", "value": "OK"})
        self.assertEqual(out["replies"][2], {"type": "integer", "value": 42})
        self.assertEqual(out["replies"][4], {"type": "null"})

    def test_parses_resp3_pipeline_fixture(self):
        case = json.loads((FIXTURES / "resp3_pipeline.json").read_text(encoding="utf-8"))
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 6)
        self.assertEqual(len(out["pushes"]), 1)
        self.assertEqual(len(out["inline_commands"]), 1)
        self.assertEqual(len(out["replies"]), 4)
        push = out["pushes"][0]
        self.assertEqual(push["kind"], "message")
        self.assertEqual([item["value"] for item in push["items"]], ["message", "events", "ping"])
        cmd = out["inline_commands"][0]
        self.assertEqual(cmd["command"], "SET")
        self.assertEqual(cmd["args"], ["greeting", "hello\nworld", "raw'"])

        array = out["replies"][0]
        self.assertEqual(array["type"], "array")
        self.assertEqual(array["items"][0], {"type": "boolean", "value": True})
        attrs = array["attributes"]
        self.assertEqual(attrs[0][0], {"type": "simple_string", "value": "key-popularity"})
        self.assertEqual(attrs[0][1]["type"], "map")
        big = array["items"][1]
        self.assertEqual(big["type"], "big_number")
        self.assertEqual(big["value"], "99999999999999999999999999")
        self.assertEqual(
            big["attributes"],
            [[{"type": "simple_string", "value": "ttl"}, {"type": "integer", "value": 3600}]],
        )

        streamed = out["replies"][1]
        self.assertEqual(streamed, {"type": "bulk_string", "value": "Hello RESP3", "streamed": True})

        map_node = out["replies"][2]
        self.assertEqual(map_node["type"], "map")
        self.assertTrue(map_node["streamed"])
        self.assertEqual(map_node["entries"][0][1]["type"], "verbatim_string")
        self.assertEqual(map_node["entries"][0][1]["format"], "mkd")
        self.assertEqual(map_node["entries"][0][1]["value"], "# Title")
        self.assertEqual(map_node["entries"][1][1]["type"], "set")
        self.assertTrue(map_node["entries"][1][1]["streamed"])

        err = out["replies"][3]
        self.assertEqual(err["type"], "blob_error")
        self.assertEqual(err["code"], "SYNTAX")
        self.assertEqual(err["message"], "bad\ninput")

    def test_rejects_truncated_bulk_string(self):
        out = evaluate_case({"name": "trunc", "raw": "$5\r\nhi\r\n"})
        self.assertFalse(out["valid"])
        self.assertTrue(out["error"])


class TestScalarTypes(unittest.TestCase):
    def test_null(self):
        out = run("_\r\n")
        self.assertEqual(out["frames"], [{"type": "null"}])

    def test_null_must_be_empty(self):
        out = run("_x\r\n")
        self.assertFalse(out["valid"])

    def test_booleans(self):
        out = run("#t\r\n#f\r\n")
        self.assertEqual(
            out["frames"],
            [{"type": "boolean", "value": True}, {"type": "boolean", "value": False}],
        )

    def test_boolean_rejects_other_values(self):
        for wire in ("#T\r\n", "#1\r\n", "#\r\n"):
            out = run(wire)
            self.assertFalse(out["valid"], wire)

    def test_doubles(self):
        out = run(",1.5\r\n,-0.0\r\n,inf\r\n,-inf\r\n,nan\r\n,+1.25e3\r\n")
        self.assertEqual(
            out["frames"],
            [
                {"type": "double", "value": 1.5},
                {"type": "double", "value": 0.0},
                {"type": "double", "value": "inf"},
                {"type": "double", "value": "-inf"},
                {"type": "double", "value": "nan"},
                {"type": "double", "value": 1250.0},
            ],
        )

    def test_double_overflow_stays_json_safe(self):
        out = run(",1e400\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["frames"][0]["value"], "inf")

    def test_double_rejects_garbage(self):
        for wire in (",\r\n", ",abc\r\n", ",1.2.3\r\n"):
            self.assertFalse(run(wire)["valid"], wire)

    def test_big_number(self):
        out = run("(-123456789012345678901234567890\r\n")
        self.assertEqual(out["frames"], [{"type": "big_number", "value": "-123456789012345678901234567890"}])

    def test_big_number_explicit_plus_is_preserved(self):
        out = run("(+42\r\n")
        self.assertEqual(out["frames"], [{"type": "big_number", "value": "+42"}])

    def test_big_number_rejects_bad_syntax(self):
        for wire in ("(1.5\r\n", "(12x\r\n", "()\r\n"):
            self.assertFalse(run(wire)["valid"], wire)

    def test_integer_range(self):
        out = run(":9223372036854775807\r\n:-9223372036854775808\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["frames"][0]["value"], 9223372036854775807)
        self.assertEqual(out["frames"][1]["value"], -9223372036854775808)
        out = run(":9223372036854775808\r\n")
        self.assertFalse(out["valid"])
        self.assertIn("range", out["error"])

    def test_integer_rejects_plus_and_junk(self):
        for wire in (":+1\r\n", ":1.5\r\n", ":\r\n"):
            self.assertFalse(run(wire)["valid"], wire)


class TestStringsAndErrors(unittest.TestCase):
    def test_bulk_string_utf8_and_binary(self):
        out = run("$3\r\ncaf\r\n")
        self.assertEqual(out["frames"][0], {"type": "bulk_string", "value": "caf"})
        out = evaluate_case(
            {
                "name": "bin",
                "raw_b64": base64.b64encode(b"$1\r\n\xff\r\n").decode("ascii"),
            }
        )
        self.assertTrue(out["valid"])
        self.assertEqual(out["frames"][0]["value_b64"], base64.b64encode(b"\xff").decode("ascii"))

    def test_null_bulk_forms(self):
        out = run("$-1\r\n_\r\n")
        self.assertEqual(out["frames"], [{"type": "null"}, {"type": "null"}])

    def test_verbatim_string(self):
        out = run("=15\r\ntxt:hello world\r\n")
        self.assertEqual(
            out["frames"],
            [{"type": "verbatim_string", "format": "txt", "value": "hello world"}],
        )

    def test_verbatim_requires_format_separator(self):
        out = run("=9\r\ntxtXhello\r\n")
        self.assertFalse(out["valid"])

    def test_simple_error(self):
        out = run("-ERR no such key\r\n")
        self.assertEqual(
            out["frames"],
            [{"type": "simple_error", "code": "ERR", "message": "no such key", "raw": "ERR no such key"}],
        )

    def test_blob_error_binary(self):
        out = run("!4\r\nERR!\r\n")
        self.assertEqual(out["frames"][0]["code"], "ERR!")

    def test_streamed_string(self):
        out = run("$?\r\n;2\r\nab\r\n;2\r\ncd\r\n;0\r\n")
        self.assertEqual(
            out["frames"],
            [{"type": "bulk_string", "value": "abcd", "streamed": True}],
        )

    def test_streamed_string_requires_semicolons(self):
        out = run("$?\r\n3\r\nab\r\n;0\r\n")
        self.assertFalse(out["valid"])

    def test_streamed_string_never_terminates(self):
        out = run("$?\r\n;3\r\nab\r\n")
        self.assertFalse(out["valid"])


class TestAggregates(unittest.TestCase):
    def test_array_and_set(self):
        out = run("*2\r\n:1\r\n:2\r\n~2\r\n+a\r\n+b\r\n")
        self.assertEqual(out["frames"][0]["items"], [{"type": "integer", "value": 1}, {"type": "integer", "value": 2}])
        self.assertEqual(out["frames"][1]["type"], "set")
        self.assertEqual(len(out["frames"][1]["items"]), 2)

    def test_streamed_array_and_set(self):
        out = run("*?\r\n:1\r\n:2\r\n.\r\n~?\r\n:7\r\n.\r\n")
        self.assertTrue(out["valid"])
        self.assertTrue(out["frames"][0]["streamed"])
        self.assertEqual(len(out["frames"][0]["items"]), 2)
        self.assertTrue(out["frames"][1]["streamed"])

    def test_streamed_aggregate_requires_terminator(self):
        out = run("*?\r\n:1\r\n")
        self.assertFalse(out["valid"])

    def test_map(self):
        out = run("%1\r\n+a\r\n:1\r\n")
        self.assertEqual(
            out["frames"],
            [{"type": "map", "entries": [[{"type": "simple_string", "value": "a"}, {"type": "integer", "value": 1}]]}],
        )

    def test_streamed_map(self):
        out = run("%?\r\n+a\r\n:1\r\n+b\r\n:2\r\n.\r\n")
        self.assertEqual(out["frames"][0]["type"], "map")
        self.assertTrue(out["frames"][0]["streamed"])
        self.assertEqual(len(out["frames"][0]["entries"]), 2)

    def test_streamed_map_key_without_value(self):
        out = run("%?\r\n+a\r\n.\r\n")
        self.assertFalse(out["valid"])

    def test_map_null_spelling_rejected(self):
        out = run("%-1\r\n")
        self.assertFalse(out["valid"])

    def test_truncated_aggregate(self):
        out = run("*2\r\n:1\r\n")
        self.assertFalse(out["valid"])

    def test_negative_length_rejected(self):
        out = run("*-2\r\n")
        self.assertFalse(out["valid"])

    def test_huge_count_rejected_without_hanging(self):
        out = run("*1000000000\r\n:1\r\n")
        self.assertFalse(out["valid"])
        self.assertIn("cannot fit", out["error"])

    def test_huge_integer_syntax_rejected(self):
        out = run(":" + "1" * 400 + "\r\n")
        self.assertFalse(out["valid"])

    def test_huge_length_prefixed_bulk_rejected(self):
        out = run("$1000000000\r\n")
        self.assertFalse(out["valid"])


class TestAttributes(unittest.TestCase):
    def test_attribute_attaches_to_next_target(self):
        out = run("|1\r\n+meta\r\n#t\r\n:42\r\n")
        self.assertEqual(out["frame_count"], 1)
        node = out["frames"][0]
        self.assertEqual(node["type"], "integer")
        self.assertEqual(node["attributes"], [[{"type": "simple_string", "value": "meta"}, {"type": "boolean", "value": True}]])

    def test_attribute_on_aggregate_element(self):
        out = run("*2\r\n|1\r\n+x\r\n:1\r\n+y\r\n:2\r\n")
        array = out["frames"][0]
        self.assertNotIn("attributes", array)
        self.assertEqual(array["items"][0]["attributes"][0][0]["value"], "x")
        self.assertNotIn("attributes", array["items"][1])

    def test_attribute_without_target_rejected(self):
        out = run("|1\r\n+a\r\n+b\r\n")
        self.assertFalse(out["valid"])

    def test_multiple_attributes_merge_into_target(self):
        out = run("|1\r\n+a\r\n:1\r\n|1\r\n+b\r\n:2\r\n:9\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 1)
        node = out["frames"][0]
        self.assertEqual(node["type"], "integer")
        keys = [pair[0]["value"] for pair in node["attributes"]]
        self.assertEqual(keys, ["a", "b"])

    def test_empty_attribute_frame_is_not_emitted(self):
        out = run("|0\r\n:1\r\n")
        self.assertEqual(out["frames"], [{"type": "integer", "value": 1}])

    def test_attribute_null_count_rejected(self):
        out = run("|-1\r\n:1\r\n")
        self.assertFalse(out["valid"])


class TestPush(unittest.TestCase):
    def test_push_routed(self):
        out = run(">4\r\n+pubsub\r\n+subscribe\r\n+chan\r\n:1\r\n")
        self.assertEqual(len(out["pushes"]), 1)
        self.assertEqual(out["pushes"][0]["kind"], "pubsub")
        self.assertEqual(len(out["frames"]), 1)
        self.assertEqual(out["replies"], [])

    def test_push_requires_text_kind(self):
        out = run(">2\r\n:1\r\n:2\r\n")
        self.assertFalse(out["valid"])

    def test_push_requires_items(self):
        out = run(">0\r\n")
        self.assertFalse(out["valid"])

    def test_nested_push_inside_array_is_not_top_level(self):
        out = run("*1\r\n>2\r\n+a\r\n+b\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["pushes"], [])
        self.assertEqual(out["frames"][0]["items"][0]["type"], "push")


class TestInlineCommands(unittest.TestCase):
    def test_quoted_and_escaped_arguments(self):
        out = run('SET "a b" \'c d\' e\r\n')
        self.assertEqual(out["inline_commands"][0]["command"], "SET")
        self.assertEqual(out["inline_commands"][0]["args"], ["a b", "c d", "e"])

    def test_hex_and_common_escapes(self):
        out = run('ECHO "a\\x41\\n\\t"\r\n')
        self.assertEqual(out["inline_commands"][0]["args"], ["aA\n\t"])

    def test_backslash_quote_in_single_quotes(self):
        out = run("ECHO 'it\\'s ok'\r\n")
        self.assertEqual(out["inline_commands"][0]["args"], ["it's ok"])

    def test_unbalanced_quotes_rejected(self):
        for wire in ('ECHO "abc\r\n', "ECHO 'abc\r\n", 'ECHO "x"y\r\n'):
            out = run(wire)
            self.assertFalse(out["valid"], wire)

    def test_blank_lines_ignored(self):
        out = run("\r\nPING\r\n\r\n")
        self.assertEqual(out["frame_count"], 1)
        self.assertEqual(out["inline_commands"][0]["command"], "PING")

    def test_inline_command_accepts_bare_lf(self):
        out = run("PING\r\nSET k v\n")
        self.assertTrue(out["valid"])
        self.assertEqual([cmd["command"] for cmd in out["inline_commands"]], ["PING", "SET"])
        self.assertEqual(out["inline_commands"][1]["args"], ["k", "v"])

    def test_command_upper_cased(self):
        out = run("ping hello\r\n")
        self.assertEqual(out["inline_commands"][0]["command"], "PING")
        self.assertEqual(out["inline_commands"][0]["args"], ["hello"])

    def test_inline_mixed_with_replies(self):
        out = run(":1\r\n\r\nPING\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 2)
        self.assertEqual(out["frames"][0], {"type": "integer", "value": 1})
        self.assertEqual(out["inline_commands"][0]["command"], "PING")


class TestStreamBoundaries(unittest.TestCase):
    def test_empty_stream(self):
        out = parse_stream(b"")
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 0)

    def test_unsupported_prefix(self):
        out = run("*1\r\n@foo\r\n")
        self.assertFalse(out["valid"])
        self.assertIn("Unsupported RESP prefix", out["error"])

    def test_unknown_leading_byte_is_an_inline_command(self):
        out = run("@foo bar\r\n")
        self.assertTrue(out["valid"])
        self.assertEqual(out["inline_commands"][0]["command"], "@FOO")

    def test_stray_terminator_at_top_level(self):
        out = run(".\r\n")
        self.assertFalse(out["valid"])

    def test_missing_crlf(self):
        out = run("+OK\n")
        self.assertFalse(out["valid"])

    def test_length_crlf_enforced(self):
        out = run("$3\r\nabcX\r\n")
        self.assertFalse(out["valid"])

    def test_evaluate_case_requires_payload(self):
        out = evaluate_case({"name": "empty"})
        self.assertFalse(out["valid"])
        self.assertIn("raw", out["error"])

    def test_evaluate_case_bad_base64(self):
        out = evaluate_case({"name": "bad", "raw_b64": "!!!"})
        self.assertFalse(out["valid"])

    def test_deep_nesting_fails_cleanly(self):
        wire = ("*1\r\n" * 2000) + "_\r\n"
        out = evaluate_case({"name": "deep", "raw": wire})
        self.assertFalse(out["valid"])
        self.assertTrue(out["error"])

    def test_parse_stream_accepts_bytes_and_str(self):
        self.assertEqual(parse_stream(b":7\r\n")["frames"], [{"type": "integer", "value": 7}])
        self.assertEqual(parse_stream(":7\r\n")["frames"], [{"type": "integer", "value": 7}])

    def test_parse_stream_rejects_bad_types(self):
        with self.assertRaises(RespError):
            parse_stream(123)


if __name__ == "__main__":
    unittest.main()

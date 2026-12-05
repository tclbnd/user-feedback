import json
import unittest
from pathlib import Path

from imapset import (
    ImapSetError,
    evaluate_case,
    evaluate_search,
    expand_sequence_set,
    parse_search_query,
    parse_sequence_set,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

MESSAGES = [
    {"uid": 3, "size": 50, "internal_date": "2026-12-01",
     "flags": ["\\Seen"], "headers": {"From": "a@example.com"}, "body": "one"},
    {"uid": 5, "size": 150, "internal_date": "2026-12-04",
     "flags": ["\\Flagged", "$Important"],
     "headers": {"From": "b@example.com", "X-Custom": ""}, "body": "two"},
    {"uid": 12, "size": 300, "internal_date": "2026-12-05",
     "flags": [], "headers": {"From": "c@example.com", "Subject": "中文测试"},
     "body": "three"},
]


class FixtureTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "basic_imap.json").read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["matched"], [1, 2])
        self.assertEqual(rep["results"][1]["matched"], [1])

    def test_strict_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "strict_imap.json").read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["matched"], [3, 5, 12])
        self.assertEqual(rep["results"][1]["matched"], [5, 12])
        self.assertEqual(rep["results"][2]["matched"], [2])


class ParseSequenceSetTest(unittest.TestCase):
    def test_single_and_range(self):
        self.assertEqual(parse_sequence_set("4"), [[4, 4]])
        self.assertEqual(parse_sequence_set("2:5"), [[2, 5]])
        self.assertEqual(parse_sequence_set("1,3,7:9"), [[1, 1], [3, 3], [7, 9]])

    def test_star(self):
        self.assertEqual(parse_sequence_set("*"), [["*", "*"]])
        self.assertEqual(parse_sequence_set("3:*"), [[3, "*"]])
        self.assertEqual(parse_sequence_set("*:3"), [["*", 3]])
        self.assertEqual(parse_sequence_set("1:*,5"), [[1, "*"], [5, 5]])

    def test_reversed_integer_range_normalised(self):
        self.assertEqual(parse_sequence_set("5:3"), [[3, 5]])
        self.assertEqual(parse_sequence_set("9:2,4"), [[2, 9], [4, 4]])

    def test_rejected(self):
        for bad in ["", "0", "01", "1:2:3", "1,,2", ",1", "1,", "a", "-1",
                    "1:", ":2", "*:*:", "1.5", None, 5, ["1"]]:
            with self.assertRaises(ImapSetError, msg=repr(bad)):
                parse_sequence_set(bad)


class ExpandSequenceSetTest(unittest.TestCase):
    def test_seq_mode(self):
        self.assertEqual(expand_sequence_set("1:2", MESSAGES), [1, 2])
        self.assertEqual(expand_sequence_set("2:*", MESSAGES), [2, 3])
        self.assertEqual(expand_sequence_set("*", MESSAGES), [3])
        self.assertEqual(expand_sequence_set("3:1", MESSAGES), [1, 2, 3])
        self.assertEqual(expand_sequence_set("1,1,2:3", MESSAGES), [1, 2, 3])
        self.assertEqual(expand_sequence_set("9", MESSAGES), [])

    def test_uid_mode(self):
        self.assertEqual(expand_sequence_set("1:*", MESSAGES, uid_mode=True), [3, 5, 12])
        self.assertEqual(expand_sequence_set("100:*,5:3", MESSAGES, uid_mode=True), [3, 5, 12])
        self.assertEqual(expand_sequence_set("*", MESSAGES, uid_mode=True), [12])
        self.assertEqual(expand_sequence_set("4:11", MESSAGES, uid_mode=True), [5])

    def test_empty_mailbox(self):
        self.assertEqual(expand_sequence_set("1:*", []), [])
        self.assertEqual(expand_sequence_set("*", [], uid_mode=True), [])

    def test_uid_mode_must_be_strict_bool(self):
        for bad in [0, 1, "true", None]:
            with self.assertRaises(ImapSetError, msg=repr(bad)):
                expand_sequence_set("1", MESSAGES, uid_mode=bad)


class MessageSchemaTest(unittest.TestCase):
    def _bad(self, messages):
        with self.assertRaises(ImapSetError):
            expand_sequence_set("1", messages)

    def test_schema_violations(self):
        self._bad("not-a-list")
        self._bad([{"uid": True, "size": 1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 0, "size": 1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 4294967296, "size": 1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 2, "size": 1, "internal_date": "2026-01-01"},
                   {"uid": 2, "size": 1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 9, "size": 1, "internal_date": "2026-01-01"},
                   {"uid": 4, "size": 1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 1, "size": -1, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 1, "size": 1.5, "internal_date": "2026-01-01"}])
        self._bad([{"uid": 1, "size": 1, "internal_date": "2026-13-01"}])
        self._bad([{"uid": 1, "size": 1, "internal_date": "01/02/2026"}])
        self._bad([{"uid": 1, "size": 1, "internal_date": "2026-01-01",
                    "flags": "\\Seen"}])
        self._bad([{"uid": 1, "size": 1, "internal_date": "2026-01-01",
                    "headers": {"X": 3}}])
        self._bad([{"uid": 1, "size": 1, "internal_date": "2026-01-01",
                    "body": 7}])
        self._bad([{"uid": 1, "size": 1}])

    def test_defaults_fill_in(self):
        msgs = [{"uid": 1, "size": 0, "internal_date": "2026-01-01"}]
        self.assertEqual(evaluate_search("ALL", msgs), [1])
        self.assertEqual(evaluate_search('SUBJECT "x"', msgs), [])


class SearchParseTest(unittest.TestCase):
    def test_prefix_or_and_not(self):
        ast = parse_search_query("OR NOT SEEN FLAGGED")
        self.assertEqual(ast["type"], "or")
        self.assertEqual(ast["a"], {"type": "not", "key": {"type": "key", "name": "SEEN"}})
        self.assertEqual(ast["b"], {"type": "key", "name": "FLAGGED"})

    def test_implicit_and_and_groups(self):
        ast = parse_search_query("SEEN (FLAGGED OR DRAFT DELETED)")
        self.assertEqual(ast["type"], "and")
        self.assertEqual(len(ast["keys"]), 2)
        self.assertEqual(ast["keys"][1]["keys"][1]["type"], "or")

    def test_case_insensitive_keywords(self):
        ast = parse_search_query("or seen nOt flagged")
        self.assertEqual(ast["type"], "or")

    def test_literal_and_quoted(self):
        ast = parse_search_query('SUBJECT {6}\r\n中文 FROM "a\\"b"')
        self.assertEqual(ast["keys"][0]["text"], "中文")
        self.assertEqual(ast["keys"][1]["text"], 'a"b')

    def test_bare_sequence_set_and_uid(self):
        ast = parse_search_query("1:3 UID 4:*")
        self.assertEqual(ast["keys"][0], {"type": "seq_set", "ranges": [[1, 3]]})
        self.assertEqual(ast["keys"][1], {"type": "uid_set", "ranges": [[4, "*"]]})

    def test_dates(self):
        ast = parse_search_query('SINCE 4-Dec-2026 BEFORE "05-DEC-2026"')
        self.assertEqual(ast["keys"][0]["date"], "2026-12-04")
        self.assertEqual(ast["keys"][1]["date"], "2026-12-05")

    def test_rejected(self):
        for bad in ["", "   ", "SEEN)", "(SEEN", "()", "OR SEEN", "NOT",
                    "BOGUSKEY", "LARGER x", "LARGER -1", "SINCE 2026-12-01",
                    "SINCE 31-Feb-2026", "SUBJECT hello", "HEADER X",
                    'SUBJECT "unterminated', "SUBJECT {5}\r\nab",
                    "SUBJECT {2}\r\n中文", "SUBJECT {x}\r\nab", "UID 0"]:
            with self.assertRaises(ImapSetError, msg=repr(bad)):
                parse_search_query(bad)


class SearchEvalTest(unittest.TestCase):
    def test_flags(self):
        self.assertEqual(evaluate_search("ALL", MESSAGES), [1, 2, 3])
        self.assertEqual(evaluate_search("SEEN", MESSAGES), [1])
        self.assertEqual(evaluate_search("UNDELETED", MESSAGES), [1, 2, 3])
        self.assertEqual(evaluate_search("FLAGGED", MESSAGES), [2])
        self.assertEqual(evaluate_search("KEYWORD $important", MESSAGES), [2])
        self.assertEqual(evaluate_search("UNKEYWORD $important", MESSAGES), [1, 3])

    def test_sizes(self):
        self.assertEqual(evaluate_search("LARGER 100", MESSAGES), [2, 3])
        self.assertEqual(evaluate_search("SMALLER 150", MESSAGES), [1])
        self.assertEqual(evaluate_search("LARGER 300", MESSAGES), [])

    def test_dates(self):
        self.assertEqual(evaluate_search("ON 04-Dec-2026", MESSAGES), [2])
        self.assertEqual(evaluate_search("BEFORE 05-Dec-2026", MESSAGES), [1, 2])
        self.assertEqual(evaluate_search("SINCE 05-Dec-2026", MESSAGES), [3])
        self.assertEqual(evaluate_search("OR ON 01-Dec-2026 ON 05-Dec-2026", MESSAGES), [1, 3])
        self.assertEqual(evaluate_search("BEFORE 04-Dec-2026 OR ON 01-Dec-2026 ON 05-Dec-2026",
                                         MESSAGES), [1])

    def test_text_keys(self):
        self.assertEqual(evaluate_search('FROM "b@EXAMPLE"', MESSAGES), [2])
        self.assertEqual(evaluate_search('SUBJECT "中文"', MESSAGES), [3])
        self.assertEqual(evaluate_search('HEADER X-Custom ""', MESSAGES), [2])
        self.assertEqual(evaluate_search('HEADER X-Custom "x"', MESSAGES), [])
        self.assertEqual(evaluate_search('BODY "tw"', MESSAGES), [2])
        self.assertEqual(evaluate_search('TEXT "中文"', MESSAGES), [3])
        self.assertEqual(evaluate_search('TEXT "example.com"', MESSAGES), [1, 2, 3])

    def test_compound(self):
        self.assertEqual(
            evaluate_search("OR (SINCE 04-Dec-2026 HEADER X-Custom \"\") SUBJECT {6}\r\n中文",
                            MESSAGES, uid_mode=True), [5, 12])
        self.assertEqual(
            evaluate_search("OR NOT SEEN FLAGGED BEFORE 05-Dec-2026", MESSAGES), [2])
        self.assertEqual(evaluate_search("NOT NOT SEEN", MESSAGES), [1])

    def test_sequence_set_keys(self):
        self.assertEqual(evaluate_search("2:*", MESSAGES), [2, 3])
        self.assertEqual(evaluate_search("UID 4:*", MESSAGES), [2, 3])
        self.assertEqual(evaluate_search("UID 4:*", MESSAGES, uid_mode=True), [5, 12])
        self.assertEqual(evaluate_search("UID *", MESSAGES, uid_mode=True), [12])

    def test_parsed_ast_reuse(self):
        ast = parse_search_query("SEEN")
        self.assertEqual(evaluate_search(ast, MESSAGES), [1])

    def test_empty_mailbox(self):
        self.assertEqual(evaluate_search("ALL", []), [])
        self.assertEqual(evaluate_search("1:*", []), [])


class EvaluateCaseTest(unittest.TestCase):
    def test_parse_set_op(self):
        rep = evaluate_case({"name": "c", "operations": [
            {"op": "parse_set", "sequence_set": "5:3,*"}]})
        self.assertEqual(rep["results"][0]["ranges"], [[3, 5], ["*", "*"]])

    def test_invalid_cases(self):
        for bad in [None, [], {}, {"name": ""}, {"name": "x"},
                    {"name": "x", "operations": []},
                    {"name": "x", "operations": [{"op": "nope"}]},
                    {"name": "x", "operations": [{"op": "expand", "sequence_set": "1",
                                                  "messages": [], "uid_mode": 1}]}]:
            with self.assertRaises(ImapSetError, msg=repr(bad)):
                evaluate_case(bad)


if __name__ == "__main__":
    unittest.main()

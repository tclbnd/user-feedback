import json
import unittest
from pathlib import Path

from h3prio import (
    H3_GENERAL_PROTOCOL_ERROR,
    H3_ID_ERROR,
    H3_STREAM_CREATION_ERROR,
    SCHEMA_ERROR,
    PriorityError,
    evaluate_case,
    parse_priority_field,
    parse_sf_dictionary,
    priority_from_field,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def case(name, events):
    return evaluate_case({"name": name, "events": events})


def open_ev(sid, size, at=0, priority=None):
    ev = {"op": "open", "at": at, "stream": sid, "size": size}
    if priority is not None:
        ev["priority"] = priority
    return ev


def update_ev(sid, priority, at=0):
    return {"op": "update", "at": at, "stream": sid, "priority": priority}


class BasicSchedulingTest(unittest.TestCase):
    def test_basic_timeline(self):
        rep = load("basic_h3prio.json")
        self.assertEqual(rep["timeline"], [4, 4, 0, 0, 0, 8, 8])
        self.assertEqual(rep["updates"], {"applied": 1, "buffered": 0, "ignored": 0})

    def test_basic_streams(self):
        rep = load("basic_h3prio.json")
        got = [(s["stream"], s["urgency"], s["incremental"], s["finished_at"]) for s in rep["streams"]]
        self.assertEqual(got, [(0, 0, False, 4), (4, 1, False, 1), (8, 3, False, 6)])

    def test_rejects_empty_events(self):
        with self.assertRaises(PriorityError):
            evaluate_case({"name": "t", "events": []})


class StructuredFieldParserTest(unittest.TestCase):
    """RFC 8941 §4.2 dictionary parsing as used by RFC 9218 Priority values."""

    def test_defined_parameters(self):
        self.assertEqual(parse_priority_field("u=2"), {"urgency": 2})
        self.assertEqual(parse_priority_field("u=4, i"), {"urgency": 4, "incremental": True})
        self.assertEqual(parse_priority_field("u=4, i=?1"), {"urgency": 4, "incremental": True})
        self.assertEqual(parse_priority_field("u=4, i=?0"), {"urgency": 4, "incremental": False})
        self.assertEqual(parse_priority_field("i"), {"incremental": True})

    def test_ows_and_parameter_annotations(self):
        # OWS around members is legal per RFC 8941; bare-member parameters
        # (e.g. progressive markers) are tolerated and do not affect "i".
        self.assertEqual(parse_priority_field(" u=1 , i=?0 "),
                         {"urgency": 1, "incremental": False})
        self.assertEqual(parse_priority_field("u=4, i;progressive"),
                         {"urgency": 4, "incremental": True})
        self.assertEqual(parse_priority_field("u=2;rtt=100"), {"urgency": 2})
        self.assertEqual(parse_priority_field(""), {})

    def test_unknown_members_ignored(self):
        # RFC 9218 §4.1: unknown members/parameters must be ignored, not fail.
        value = 'u=2, foo="bar";flag=?1, tok=abc:v2, n=?1, b=:aGVsbG8=:'
        self.assertEqual(parse_priority_field(value), {"urgency": 2})
        members = parse_sf_dictionary("u=2, foo=bar")
        self.assertEqual([k for k, _ in members], ["u", "foo"])

    def test_urgency_boundaries_are_valid(self):
        self.assertEqual(parse_priority_field("u=0")["urgency"], 0)
        self.assertEqual(parse_priority_field("u=7")["urgency"], 7)

    def assert_general_protocol_error(self, value):
        with self.assertRaises(PriorityError) as ctx:
            parse_priority_field(value)
        self.assertEqual(ctx.exception.code, H3_GENERAL_PROTOCOL_ERROR)

    def test_malformed_dictionary_rejected(self):
        for bad in ("U=0", "u=2,", ",u=2", "u=2 i", "u", "u=", "u=?1",
                    "i=1", 'u="2"', "u=2;=?1", "u=1, u=2", "u=1,,i"):
            self.assert_general_protocol_error(bad)

    def test_out_of_range_urgency_rejected(self):
        self.assert_general_protocol_error("u=9")
        self.assert_general_protocol_error("u=-1")
        self.assert_general_protocol_error("u=1.5")

    def test_header_mode_falls_back_but_frame_mode_raises(self):
        # RFC 9218 §5.1: a bad header field is discarded to defaults.
        self.assertEqual(priority_from_field("u=9", strict=False), {})
        self.assertEqual(priority_from_field("U=0", strict=False), {})
        # RFC 9218 §7: a bad PRIORITY_UPDATE payload is a frame error.
        with self.assertRaises(PriorityError):
            priority_from_field("u=9", strict=True)

    def test_rfc8941_grammar_edges(self):
        # 15-digit integers are the maximum; tabs are OWS; escaped quotes in
        # unknown string members round-trip; bare members keep parameters.
        big = "9" * 15
        self.assertEqual(parse_sf_dictionary("z=" + big)[0][1][0], 10 ** 15 - 1)
        # Leading zeros remain valid sf-integers per the §3.2 ABNF.
        self.assertEqual(parse_priority_field("u=00")["urgency"], 0)
        self.assertEqual(parse_priority_field("u=1,\ti=?1"),
                         {"urgency": 1, "incremental": True})
        members = dict((k, v) for k, v in parse_sf_dictionary('x="a\\"b";p=?0, u=0'))
        self.assertEqual(members["x"], ('a"b', {"p": False}))
        members = dict((k, v) for k, v in parse_sf_dictionary("i;progressive"))
        self.assertEqual(members["i"], (True, {"progressive": True}))

    def test_rfc8941_grammar_edge_failures(self):
        for bad in ("u=" + "1" * 16, "u=1.2345", 'x="unterminated',
                    "x=:notbase64~:", "1st=x", "u=?2"):
            self.assert_general_protocol_error(bad)

    def test_separate_urgency_rings_are_independent(self):
        # Two urgencies each interleave their own incremental streams; the
        # lower urgency drains first and each ring keeps its own cursor.
        rep = case("rings", [open_ev(0, 2, priority="u=1, i"),
                             open_ev(4, 2, priority="u=1, i"),
                             open_ev(8, 2, priority="u=2, i"),
                             open_ev(12, 2, priority="u=2, i")])
        self.assertEqual(rep["timeline"], [0, 4, 0, 4, 8, 12, 8, 12])

    def test_all_non_incremental_never_uses_ring(self):
        # With no incremental peers, lowest stream id at the lowest urgency
        # is completed before moving on; round-robin state stays empty.
        rep = case("plain", [open_ev(8, 1, priority="u=2"),
                             open_ev(4, 1, priority="u=2"),
                             open_ev(0, 1, priority="u=1")])
        self.assertEqual(rep["timeline"], [0, 4, 8])


class SameUrgencySchedulingTest(unittest.TestCase):
    """RFC 9218 §10: non-incremental first, incremental round-robin per urgency."""

    def test_incremental_streams_round_robin(self):
        # The progressive-image regression: three incremental images at one
        # urgency must be interleaved, not sent one after another serially.
        rep = case("rr", [open_ev(0, 2, priority="u=1, i"),
                          open_ev(4, 2, priority="u=1, i"),
                          open_ev(8, 2, priority="u=1, i")])
        self.assertEqual(rep["timeline"], [0, 4, 8, 0, 4, 8])

    def test_non_incremental_precedes_incremental(self):
        rep = case("nifirst", [open_ev(0, 2, priority="u=2"),
                               open_ev(4, 2, priority="u=2, i"),
                               open_ev(8, 2, priority="u=2, i")])
        self.assertEqual(rep["timeline"], [0, 0, 4, 8, 4, 8])

    def test_non_incremental_peers_serve_lowest_stream_id_first(self):
        rep = case("serial", [open_ev(8, 2, priority="u=2"),
                              open_ev(4, 2, priority="u=2")])
        self.assertEqual(rep["timeline"], [4, 4, 8, 8])

    def test_round_robin_cursor_remembered_per_urgency(self):
        # u=3 ring serves 4 then 8; a lower-urgency non-incremental stream
        # interrupts for two ticks, then the u=3 ring resumes at 4 (the next
        # stream after the last served 8), it does not restart at 4.
        rep = case("cursor", [open_ev(4, 3, priority="u=3, i"),
                              open_ev(8, 3, priority="u=3, i"),
                              open_ev(0, 2, at=2, priority="u=0")])
        self.assertEqual(rep["timeline"], [4, 8, 0, 0, 4, 8, 4, 8])

    def test_finished_incremental_stream_leaves_ring(self):
        rep = case("leave", [open_ev(0, 1, priority="u=2, i"),
                             open_ev(4, 2, priority="u=2, i"),
                             open_ev(8, 2, priority="u=2, i")])
        self.assertEqual(rep["timeline"], [0, 4, 8, 4, 8])

    def test_idle_ticks_record_null(self):
        rep = case("idle", [open_ev(0, 1),
                            update_ev(4, "u=0", at=2),
                            open_ev(4, 1, at=3)])
        self.assertEqual(rep["timeline"], [0, None, None, 4])


class StrictFixtureTest(unittest.TestCase):
    def test_strict_timeline_and_counters(self):
        rep = load("strict_h3prio.json")
        self.assertTrue(rep["valid"])
        # u=9 header falls back to defaults; buffered update overrides the
        # u=6 header; update on finished stream 0 is ignored; stream 4's
        # update removes its incremental flag wholesale; stream 12's
        # "i;progressive" member is a valid bare incremental member.
        # Non-incremental peers (0/16 at u=3, then 28 among the u=4 set) are
        # drained by lowest stream id before incremental round-robin resumes.
        self.assertEqual(
            rep["timeline"],
            [0, 0, 16, 16, 20, 24, 24, 4, 4, 4, 28, 28, 8, 12, 8, 12, 8],
        )
        self.assertEqual(rep["updates"], {"applied": 1, "buffered": 1, "ignored": 1})

    def test_strict_final_stream_states(self):
        rep = load("strict_h3prio.json")
        got = {(s["stream"]): (s["urgency"], s["incremental"],
                               s["opened_at"], s["finished_at"])
               for s in rep["streams"]}
        self.assertEqual(got, {
            # Stream 0 finished at tick1, so its tick5 update is "ignored"
            # and the final values stay at the original header (u=2).
            0: (2, False, 0, 1),
            4: (4, False, 0, 9),
            8: (4, True, 0, 16),
            12: (4, True, 0, 15),
            16: (3, False, 1, 3),
            20: (0, False, 4, 4),
            24: (3, False, 3, 6),
            28: (4, False, 7, 11),
        })


class PriorityUpdateTest(unittest.TestCase):
    def test_wholesale_replacement_resets_omitted_parameters(self):
        # RFC 9218 §7: the new field value replaces the whole priority; an
        # omitted "i" reverts to the default non-incremental mode.
        rep = case("replace", [open_ev(0, 4, priority="u=2, i=?1"),
                               update_ev(0, "u=2", at=1)])
        stream = rep["streams"][0]
        self.assertEqual(stream["incremental"], False)
        self.assertEqual(stream["urgency"], 2)
        self.assertEqual(rep["updates"]["applied"], 1)

    def test_buffered_update_overrides_request_header_at_open(self):
        rep = case("buffered", [update_ev(8, "u=0"),
                                open_ev(8, 2, at=1, priority="u=5")])
        self.assertEqual(rep["streams"][0]["urgency"], 0)
        self.assertEqual(rep["updates"], {"applied": 0, "buffered": 1, "ignored": 0})

    def test_buffered_update_keeps_only_latest(self):
        rep = case("latest", [update_ev(8, "u=5"),
                              update_ev(8, "u=1"),
                              open_ev(8, 1, at=1, priority="u=6")])
        self.assertEqual(rep["streams"][0]["urgency"], 1)
        self.assertEqual(rep["updates"]["buffered"], 2)

    def test_update_after_completion_is_ignored(self):
        rep = case("ignored", [open_ev(0, 1, priority="u=2"),
                               update_ev(0, "u=0", at=2)])
        self.assertEqual(rep["updates"], {"applied": 0, "buffered": 0, "ignored": 1})

    def test_urgency_update_reorders_live_streams(self):
        rep = case("reorder", [open_ev(0, 3, priority="u=5"),
                               open_ev(4, 3, priority="u=5"),
                               update_ev(4, "u=0", at=1)])
        # tick0: tie at u=5 serves the lowest id (0); from tick1 stream 4 has
        # jumped to u0 and drains before stream 0 gets any more units.
        self.assertEqual(rep["timeline"], [0, 4, 4, 4, 0, 0])
        self.assertEqual(rep["updates"]["applied"], 1)

    def test_incremental_update_joins_round_robin(self):
        rep = case("join", [open_ev(0, 3, priority="u=2"),
                            open_ev(4, 3, priority="u=2, i"),
                            update_ev(0, "u=2, i=?1", at=1)])
        # tick0: non-incremental 0 goes first; after the update both are
        # incremental and the rest of the bytes interleave.
        self.assertEqual(rep["timeline"], [0, 4, 0, 4, 0, 4])

    def test_invalid_frame_payload_is_general_protocol_error(self):
        with self.assertRaises(PriorityError) as ctx:
            case("badframe", [update_ev(0, "u=9")])
        self.assertEqual(ctx.exception.code, H3_GENERAL_PROTOCOL_ERROR)

    def test_wrong_stream_type_is_id_error(self):
        for bad_sid in (1, 2, 3):
            with self.assertRaises(PriorityError) as ctx:
                case("idtype", [update_ev(bad_sid, "u=0")])
            self.assertEqual(ctx.exception.code, H3_ID_ERROR)

    def test_id_error_takes_precedence_before_parsing(self):
        # §7.2 stream type check fails before the field value is even parsed.
        with self.assertRaises(PriorityError) as ctx:
            case("idfirst", [update_ev(3, "u=9")])
        self.assertEqual(ctx.exception.code, H3_ID_ERROR)


class HeaderLeniencyTest(unittest.TestCase):
    def test_bad_header_uses_defaults_without_error(self):
        rep = case("lenient", [open_ev(0, 1, priority="u=9, i"),
                               open_ev(4, 1, priority="U=0")])
        by_id = {s["stream"]: s for s in rep["streams"]}
        self.assertEqual((by_id[0]["urgency"], by_id[0]["incremental"]), (3, False))
        self.assertEqual((by_id[4]["urgency"], by_id[4]["incremental"]), (3, False))

    def test_malformed_header_keeps_order_deterministic(self):
        # A non-conforming header must not randomize scheduling: both streams
        # fall back to defaults and tie-break by stream id.
        rep = case("deterministic", [open_ev(8, 1, priority="u=??"),
                                     open_ev(4, 1, priority="garbage")])
        self.assertEqual(rep["timeline"], [4, 8])


class SchemaValidationTest(unittest.TestCase):
    def assert_schema_error(self, payload):
        with self.assertRaises(PriorityError) as ctx:
            evaluate_case(payload)
        self.assertEqual(ctx.exception.code, SCHEMA_ERROR)

    def test_duplicate_open_is_stream_creation_error(self):
        with self.assertRaises(PriorityError) as ctx:
            case("dup", [open_ev(0, 1), open_ev(0, 1, at=1)])
        self.assertEqual(ctx.exception.code, H3_STREAM_CREATION_ERROR)

    def test_structure_and_value_ranges(self):
        base = [open_ev(0, 1)]
        self.assert_schema_error({"name": "t", "events": [{"op": "close", "at": 0, "stream": 0}]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "at": -1}]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "at": 10001}]})
        self.assert_schema_error({"name": "t", "events": [open_ev(0, 0)]})
        self.assert_schema_error({"name": "t", "events": [open_ev(0, 1001)]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "stream": -1}]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "stream": True}]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "size": True}]})
        self.assert_schema_error({"name": "t", "events": [{**base[0], "priority": 3}]})
        self.assert_schema_error({"name": "t",
                                  "events": [open_ev(0, 1, at=2), open_ev(4, 1, at=1)]})
        self.assert_schema_error({"name": "t", "events": [update_ev(0, None)]})

    def test_missing_name_and_events(self):
        self.assert_schema_error({"name": "", "events": [open_ev(0, 1)]})
        self.assert_schema_error({"name": "t"})


if __name__ == "__main__":
    unittest.main()

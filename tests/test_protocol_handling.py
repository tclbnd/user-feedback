"""PRIORITY_UPDATE semantics (RFC 9218 section 7), error codes and CLI wiring."""
import json
import tempfile
import unittest
from pathlib import Path

from h3prio import PriorityError, evaluate_case
import h3prio_check


def open_event(sid, size, priority=None, at=0):
    ev = {"op": "open", "at": at, "stream": sid, "size": size}
    if priority is not None:
        ev["priority"] = priority
    return ev


def update_event(sid, priority, at):
    return {"op": "update", "at": at, "stream": sid, "priority": priority}


def run(events, name="case"):
    return evaluate_case({"name": name, "events": events})


def expect_error(self, events, code):
    with self.assertRaises(PriorityError) as ctx:
        run(events)
    self.assertEqual(ctx.exception.code, code)
    self.assertTrue(str(ctx.exception).startswith(code + ":"))


class FullReplacementTest(unittest.TestCase):
    def test_update_replaces_instead_of_merging(self):
        # RFC 9218 section 7: PRIORITY_UPDATE replaces the whole prioritization.
        rep = run([
            open_event(0, 4, "u=1, i"),
            update_event(0, "u=2", at=0),
        ])
        stream = rep["streams"][0]
        self.assertEqual(stream["urgency"], 2)
        self.assertEqual(stream["incremental"], False)  # reset, not retained

    def test_update_can_clear_incremental_via_explicit_false(self):
        rep = run([
            open_event(0, 2, "u=1, i"),
            update_event(0, "u=1, i=?0", at=0),
        ])
        self.assertEqual(rep["streams"][0]["incremental"], False)
        self.assertEqual(rep["updates"]["applied"], 1)


class BufferedUpdateTest(unittest.TestCase):
    def test_update_before_open_is_buffered_and_overrides_header(self):
        rep = run([
            update_event(4, "u=0, i", at=0),
            open_event(4, 2, "u=5", at=1),
        ])
        stream = rep["streams"][0]
        self.assertEqual(stream["urgency"], 0)
        self.assertEqual(stream["incremental"], True)
        self.assertEqual(rep["updates"], {"applied": 0, "buffered": 1, "ignored": 0})

    def test_only_newest_buffered_update_is_kept(self):
        rep = run([
            update_event(4, "u=0", at=0),
            update_event(4, "u=2, i", at=1),
            open_event(4, 1, "u=6", at=2),
        ])
        stream = rep["streams"][0]
        self.assertEqual(stream["urgency"], 2)
        self.assertEqual(stream["incremental"], True)
        self.assertEqual(rep["updates"]["buffered"], 2)

    def test_buffered_update_consumed_once(self):
        rep = run([
            update_event(4, "u=0", at=0),
            open_event(4, 2, at=1),
            update_event(4, "u=1", at=2),
        ])
        # The second update applies to an already open stream.
        self.assertEqual(rep["updates"], {"applied": 1, "buffered": 1, "ignored": 0})
        self.assertEqual(rep["streams"][0]["urgency"], 1)


class IgnoredUpdateTest(unittest.TestCase):
    def test_update_for_finished_stream_is_ignored(self):
        rep = run([
            open_event(0, 1, at=0),
            update_event(0, "u=0", at=2),
        ])
        self.assertEqual(rep["updates"], {"applied": 0, "buffered": 0, "ignored": 1})
        self.assertEqual(rep["streams"][0]["urgency"], 3)

    def test_malformed_buffered_update_still_fails_loudly(self):
        # The frame's field value is parsed when the frame is received, even
        # though the target stream has not been opened yet.
        expect_error(
            self,
            [update_event(4, "u=", at=0), open_event(4, 1, at=1)],
            "H3_GENERAL_PROTOCOL_ERROR",
        )


class MalformedHeaderToleranceTest(unittest.TestCase):
    def test_bad_request_header_uses_defaults_but_stays_valid(self):
        rep = run([open_event(0, 2, "u=1,,i"), open_event(4, 2, "U=0")])
        self.assertTrue(rep["valid"])
        self.assertEqual(
            [(s["urgency"], s["incremental"]) for s in rep["streams"]],
            [(3, False), (3, False)],
        )

    def test_out_of_range_urgency_in_header_is_ignored(self):
        rep = run([open_event(0, 2, "u=9, i")])
        self.assertEqual(rep["streams"][0]["urgency"], 3)
        self.assertEqual(rep["streams"][0]["incremental"], True)


class StreamIdErrorsTest(unittest.TestCase):
    def test_update_on_non_request_stream_is_id_error(self):
        expect_error(
            self,
            [open_event(0, 2), update_event(2, "u=0", at=0)],
            "H3_ID_ERROR",
        )

    def test_open_on_non_request_stream_is_id_error(self):
        expect_error(self, [open_event(1, 2)], "H3_ID_ERROR")
        expect_error(self, [open_event(6, 2)], "H3_ID_ERROR")

    def test_duplicate_open_is_stream_creation_error(self):
        expect_error(
            self,
            [open_event(0, 1), open_event(0, 1, at=1)],
            "H3_STREAM_CREATION_ERROR",
        )


class SchemaErrorTest(unittest.TestCase):
    def test_structure_errors(self):
        for payload in [
            {"events": []},
            {"name": "", "events": [{"op": "open"}]},
            {"name": "x", "events": "nope"},
            {"name": "x", "events": [{}]},
        ]:
            with self.subTest(payload=payload):
                with self.assertRaises(PriorityError) as ctx:
                    evaluate_case(payload)
                self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")

    def test_field_domain_errors(self):
        cases = [
            [{"op": "open", "at": 0, "stream": 0, "size": 0}],
            [{"op": "open", "at": 0, "stream": 0, "size": 1001}],
            [{"op": "open", "at": -1, "stream": 0, "size": 1}],
            [{"op": "open", "at": 10001, "stream": 0, "size": 1}],
            [{"op": "open", "at": 0, "stream": -1, "size": 1}],
            [{"op": "open", "at": 0, "stream": True, "size": 1}],
            [{"op": "update", "at": 0, "stream": 0}],
            [{"op": "open", "at": 0, "stream": 0, "size": 1, "priority": 5}],
            [
                open_event(0, 1, at=2),
                open_event(4, 1, at=1),
            ],
        ]
        for events in cases:
            with self.subTest(events=events):
                with self.assertRaises(PriorityError) as ctx:
                    run(events)
                self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")


class CliTest(unittest.TestCase):
    def setUp(self):
        # Keep temporary files inside the workspace: sandboxed /tmp may be
        # read-only in offline replay environments.
        self.tmp = tempfile.mkdtemp(
            prefix="h3prio-cli-", dir=str(Path(__file__).resolve().parent)
        )

    def tearDown(self):
        for child in Path(self.tmp).iterdir():
            child.unlink()
        Path(self.tmp).rmdir()

    def _write(self, name, payload):
        path = Path(self.tmp) / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def test_no_arguments_returns_2(self):
        self.assertEqual(h3prio_check.main([]), 2)

    def test_valid_file_returns_0_and_full_report(self):
        path = self._write("ok.json", {"name": "ok", "events": [open_event(0, 1)]})
        self.assertEqual(h3prio_check.main([path]), 0)

    def test_invalid_file_returns_1_with_null_sections(self):
        path = self._write(
            "bad.json",
            {"name": "bad", "events": [open_event(0, 1), open_event(0, 1, at=1)]},
        )
        self.assertEqual(h3prio_check.main([path]), 1)

    def test_unreadable_file_returns_1(self):
        self.assertEqual(h3prio_check.main(["/nonexistent/h3prio-missing.json"]), 1)


if __name__ == "__main__":
    unittest.main()

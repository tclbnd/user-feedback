import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bargein import CaseError, evaluate_case  # noqa: E402
import bargein_check  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def run(events, **overrides):
    """Evaluate an inline case document built from ``events``."""
    doc = {"name": "unit", "events": events}
    doc.update(overrides)
    return evaluate_case(doc)


# -- event builders -------------------------------------------------------

def start(rid="r1"):
    return {"type": "response.start", "response_id": rid}


def delta(rid, text, audio_ms):
    return {"type": "text.delta", "response_id": rid, "text": text, "audio_ms": audio_ms}


def done(rid="r1"):
    return {"type": "response.done", "response_id": rid}


def playback(rid, nbytes):
    return {"type": "playback", "response_id": rid, "bytes": nbytes}


def call(cid, name="lookup", rid="r1"):
    return {"type": "tool.call", "call_id": cid, "name": name, "response_id": rid}


def subcall(cid, parent, name="sub_query"):
    return {"type": "tool.call", "call_id": cid, "name": name, "parent": parent}


def result(cid, output="ok"):
    return {"type": "tool.result", "call_id": cid, "output": output}


def speech(eid, speech_ms):
    return {"type": "speech", "event_id": eid, "speech_ms": speech_ms}


def user_message(mid, text):
    return {"type": "user.message", "id": mid, "text": text}


def ids(context, type_=None):
    return [item["id"] for item in context if type_ is None or item["type"] == type_]


class BasicCaseTest(unittest.TestCase):
    def test_truncated_reply_keeps_heard_text(self):
        rep = load("basic_bargein.json")
        reply = rep["context"][1]
        self.assertEqual((reply["status"], reply["text"], reply["audio_end_ms"]),
                         ("truncated", "Your order ships on Frid", 1200))
        self.assertEqual(rep["barge_ins"], [{"event_id": "v2", "response_ids": ["r1"]}])

    def test_short_speech_is_ignored(self):
        rep = load("basic_bargein.json")
        self.assertEqual(rep["ignored"], [{"index": 6, "type": "speech", "reason": "TOO_SHORT"}])
        self.assertEqual([x["type"] for x in rep["context"]],
                         ["message", "message", "function_call", "function_call_output", "message"])

    def test_events_required(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "events": []})


class StrictFixtureGoldenTest(unittest.TestCase):
    """End-to-end golden contract for fixtures/strict_bargein.json.

    The fixture packs every corrected rule: exact-min boundary speech, a
    repeated event_id whose first delivery was too short, a reply that is
    done but still playing, a stereo PCM byte rate, parent/child calls,
    late tool results and playback after truncation.
    """

    @classmethod
    def setUpClass(cls):
        cls.rep = load("strict_bargein.json")

    def test_report_header(self):
        self.assertEqual(self.rep["name"], "strict_bargein")
        self.assertTrue(self.rep["valid"])
        self.assertIsNone(self.rep["error"])

    def test_context_order_and_truncated_prefix(self):
        ctx = self.rep["context"]
        self.assertEqual([(item["type"], item["id"]) for item in ctx], [
            ("message", "u0"),
            ("message", "r1"),
            ("function_call", "c0"),
            ("function_call_output", "c0"),
            ("message", "u1"),
            ("message", "u2"),
            ("message", "r3"),
        ])
        self.assertEqual(ctx[1], {
            "type": "message", "id": "r1", "role": "assistant",
            "status": "truncated", "text": "明天上午有三班直飞，最早",
            "audio_end_ms": 1200,
        })
        # A tool result that completed before the barge stays in context.
        self.assertEqual(ctx[3], {
            "type": "function_call_output", "id": "c0", "output": "tier=gold"})
        # The cancelled direct call and its post-barge result are gone.
        self.assertNotIn("c1", ids(ctx, "function_call"))
        self.assertNotIn("c1", ids(ctx, "function_call_output"))
        # The empty-prefix truncated r2 message is removed entirely.
        self.assertNotIn("r2", ids(ctx, "message"))
        # The later untouched turn completes normally.
        self.assertEqual(ctx[-1], {
            "type": "message", "id": "r3", "role": "assistant",
            "status": "completed", "text": "后天上午有两班。",
            "audio_end_ms": None,
        })

    def test_barge_ins_in_event_and_start_order(self):
        self.assertEqual(self.rep["barge_ins"], [
            {"event_id": "v2", "response_ids": ["r1"]},
            {"event_id": "v3", "response_ids": ["r2"]},
        ])

    def test_cancelled_calls_codepoint_sorted(self):
        self.assertEqual(self.rep["cancelled_calls"], ["c1", "c1b"])

    def test_ignored_decisions(self):
        self.assertEqual(self.rep["ignored"], [
            {"index": 13, "type": "speech", "reason": "TOO_SHORT"},
            {"index": 14, "type": "speech", "reason": "DUPLICATE"},
            {"index": 16, "type": "tool.result", "reason": "LATE_EVENT"},
            {"index": 17, "type": "tool.result", "reason": "LATE_EVENT"},
            {"index": 22, "type": "playback", "reason": "LATE_EVENT"},
            {"index": 23, "type": "speech", "reason": "NO_ACTIVE_RESPONSE"},
            {"index": 29, "type": "speech", "reason": "NO_ACTIVE_RESPONSE"},
        ])

    def test_late_tool_output_never_serialized(self):
        # The exact post-barge query results must not leak anywhere in report.
        raw = json.dumps(self.rep, ensure_ascii=False)
        self.assertNotIn("seats=12", raw)
        self.assertNotIn("3 flights", raw)


class BargeThresholdAndIdempotencyTest(unittest.TestCase):
    def test_speech_at_exact_minimum_is_accepted(self):
        # Default audio is 24kHz/1ch/16-bit -> 48 bytes/ms; 9600 bytes = 200ms.
        rep = run([
            start(),
            delta("r1", "ab", 200),
            playback("r1", 9600),
            speech("s", 300),
        ], min_barge_ms=300)
        self.assertEqual(rep["ignored"], [])
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])
        reply = rep["context"][0]
        self.assertEqual((reply["status"], reply["text"], reply["audio_end_ms"]),
                         ("truncated", "ab", 200))

    def test_speech_below_minimum_is_too_short(self):
        rep = run([
            start(),
            delta("r1", "ab", 200),
            speech("s", 299),
        ], min_barge_ms=300)
        self.assertEqual(rep["ignored"], [{"index": 2, "type": "speech",
                                           "reason": "TOO_SHORT"}])
        self.assertEqual(rep["barge_ins"], [])
        reply = rep["context"][0]
        self.assertEqual(reply["status"], "in_progress")
        self.assertEqual(reply["text"], "ab")

    def test_minimum_zero_accepts_zero_duration_speech(self):
        rep = run([start(), delta("r1", "hi", 100), speech("s", 0)],
                  min_barge_ms=0)
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])

    def test_repeated_event_id_after_too_short_is_duplicate(self):
        # Mirrors strict fixture v1: the first delivery is too short, but the
        # same event_id redelivery is idempotent and must not re-adjudicate.
        rep = run([
            start(),
            delta("r1", "abcdef", 600),
            playback("r1", 14400),  # 300ms confirmed
            speech("e", 100),       # index 3 -> TOO_SHORT
            speech("e", 500),       # index 4 -> DUPLICATE
            speech("e2", 500),      # index 5 -> real barge
        ])
        self.assertEqual([(x["index"], x["reason"]) for x in rep["ignored"]],
                         [(3, "TOO_SHORT"), (4, "DUPLICATE")])
        self.assertEqual(rep["barge_ins"], [{"event_id": "e2", "response_ids": ["r1"]}])
        self.assertEqual(rep["context"][0]["text"], "abc")

    def test_repeated_event_id_after_barge_is_duplicate(self):
        rep = run([
            start(),
            delta("r1", "abcdefghij", 1000),
            playback("r1", 24000),  # 500ms
            speech("e", 500),       # barge at index 3
            speech("e", 500),       # duplicate at index 4
        ])
        self.assertEqual(len(rep["barge_ins"]), 1)
        self.assertEqual(rep["ignored"], [{"index": 4, "type": "speech",
                                           "reason": "DUPLICATE"}])
        self.assertEqual(rep["context"][0]["text"], "abcde")


class ActiveResponseTest(unittest.TestCase):
    def test_done_but_audio_still_playing_is_active(self):
        rep = run([
            start(),
            delta("r1", "abcdef", 600),   # 100ms per codepoint
            done(),                        # generation finished
            playback("r1", 14400),        # 300ms confirmed < 600 generated
            speech("s", 500),
        ])
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])
        reply = rep["context"][0]
        self.assertEqual((reply["status"], reply["text"], reply["audio_end_ms"]),
                         ("truncated", "abc", 300))

    def test_done_and_audio_fully_played_is_not_active(self):
        rep = run([
            start(),
            delta("r1", "abcdef", 600),
            done(),
            playback("r1", 28800),        # 600ms == generated audio
            speech("s", 500),
        ])
        self.assertEqual(rep["barge_ins"], [])
        self.assertEqual(rep["ignored"], [{"index": 4, "type": "speech",
                                           "reason": "NO_ACTIVE_RESPONSE"}])
        reply = rep["context"][0]
        self.assertEqual((reply["status"], reply["text"], reply["audio_end_ms"]),
                         ("completed", "abcdef", None))

    def test_playback_past_generated_audio_counts_as_fully_played(self):
        rep = run([
            start(),
            delta("r1", "ab", 200),
            done(),
            playback("r1", 999999),
            speech("s", 500),
        ])
        self.assertEqual(rep["ignored"][-1]["reason"], "NO_ACTIVE_RESPONSE")

    def test_speech_without_any_response(self):
        rep = run([speech("s", 500)])
        self.assertEqual(rep["context"], [])
        self.assertEqual(rep["ignored"], [{"index": 0, "type": "speech",
                                           "reason": "NO_ACTIVE_RESPONSE"}])


class TruncationMathTest(unittest.TestCase):
    def test_channels_are_included_in_pcm_byte_rate(self):
        # 16kHz / stereo / 16-bit -> 64 bytes per ms; 12800 bytes = 200ms.
        rep = run([
            start(),
            delta("r1", "甲乙丙", 300),   # 100ms per codepoint
            playback("r1", 12800),        # 200ms
            speech("s", 500),
        ], audio={"sample_rate": 16000, "channels": 2, "sample_width": 2})
        reply = rep["context"][0]
        self.assertEqual((reply["text"], reply["audio_end_ms"]), ("甲乙", 200))

    def test_per_delta_windows_are_used_not_global_byte_ratio(self):
        # First delta fully heard; cut lands 50ms into the second delta whose
        # two codepoints occupy 200ms -> floor(2 * 50 / 200) = 0 chars.
        rep = run([
            start(),
            delta("r1", "甲乙", 200),
            delta("r1", "丙丁", 200),
            playback("r1", 12000),        # 250ms at 48 bytes/ms
            speech("s", 500),
        ])
        self.assertEqual(rep["context"][0]["text"], "甲乙")
        self.assertEqual(rep["context"][0]["audio_end_ms"], 250)

    def test_floor_keeps_only_fully_reached_codepoint_slots(self):
        rep = run([
            start(),
            delta("r1", "abcd", 100),     # 25ms per codepoint
            playback("r1", 1440),         # 30ms -> floor(4*30/100)=1
            speech("s", 500),
        ])
        self.assertEqual(rep["context"][0]["text"], "a")

    def test_zero_heard_prefix_removes_truncated_message(self):
        rep = run([start(), delta("r1", "hello", 100), speech("s", 500)])
        self.assertEqual(ids(rep["context"], "message"), [])
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])

    def test_cut_is_capped_at_generated_audio(self):
        rep = run([
            start(),
            delta("r1", "ab", 100),
            playback("r1", 10 ** 9),
            speech("s", 500),
        ])
        reply = rep["context"][0]
        self.assertEqual((reply["text"], reply["audio_end_ms"], reply["status"]),
                         ("ab", 100, "truncated"))


class ToolCancellationTest(unittest.TestCase):
    def test_direct_inflight_call_cancelled_and_late_result_dropped(self):
        rep = run([
            start(),
            call("c1", "search"),
            delta("r1", "abcdefghij", 1000),
            playback("r1", 24000),        # 500ms -> first 5 codepoints
            speech("s", 500),             # index 4: barge cancels c1
            result("c1", "SECRET_RESULT"),  # index 5: late
            user_message("u1", "换个条件"),
        ])
        self.assertEqual(rep["cancelled_calls"], ["c1"])
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])
        self.assertEqual(ids(rep["context"], "function_call"), [])
        self.assertEqual(ids(rep["context"], "function_call_output"), [])
        messages = rep["context"]
        self.assertEqual([(m["id"], m["status"], m["text"]) for m in messages
                          if m["type"] == "message"],
                         [("r1", "truncated", "abcde"), ("u1", "completed", "换个条件")])
        self.assertIn({"index": 5, "type": "tool.result", "reason": "LATE_EVENT"},
                      rep["ignored"])
        self.assertNotIn("SECRET_RESULT", json.dumps(rep, ensure_ascii=False))

    def test_completed_call_output_before_barge_is_retained(self):
        rep = run([
            start(),
            call("c1", "lookup"),
            result("c1", "already done"),
            delta("r1", "heard part", 400),
            playback("r1", 4800),        # 100ms -> first 2 codepoints ("he")
            speech("s", 500),
        ])
        self.assertEqual(rep["cancelled_calls"], [])
        self.assertEqual([(i["type"], i["id"], i.get("status")) for i in rep["context"]],
                         [("message", "r1", "truncated"),
                          ("function_call", "c1", "completed"),
                          ("function_call_output", "c1", None)])
        output = [i for i in rep["context"] if i["type"] == "function_call_output"][0]
        self.assertEqual(output["output"], "already done")

    def test_parent_and_sub_calls_cancel_together_and_late_events_logged(self):
        events = [
            start(),                       # 0
            call("root", "search"),        # 1 direct call on r1
            subcall("child_done", "root"),  # 2
            subcall("child_run", "root"),  # 3
            result("child_done", "cached"),  # 4 completed sub-call (no context item)
            delta("r1", "答复内容", 400),  # 5
            speech("s", 500),              # 6 barge
            result("child_run", "late1"),  # 7 LATE
            result("root", "late2"),       # 8 LATE
            subcall("child_new", "root"),  # 9 late sub-call after cancel
        ]
        rep = run(events)
        self.assertEqual(rep["cancelled_calls"], ["child_run", "root"])
        reasons = {(x["index"], x["type"]): x["reason"] for x in rep["ignored"]}
        self.assertEqual(reasons[(7, "tool.result")], "LATE_EVENT")
        self.assertEqual(reasons[(8, "tool.result")], "LATE_EVENT")
        self.assertEqual(reasons[(9, "tool.call")], "LATE_EVENT")
        # Only the direct root call ever had a context item, and it is removed.
        self.assertEqual(ids(rep["context"], "function_call"), [])
        self.assertEqual(ids(rep["context"], "function_call_output"), [])
        raw = json.dumps(rep, ensure_ascii=False)
        self.assertNotIn("late1", raw)
        self.assertNotIn("late2", raw)
        self.assertNotIn("cached", raw)  # sub-call output never enters context

    def test_late_reply_events_after_truncation_are_ignored(self):
        rep = run([
            start(),
            delta("r1", "abc", 300),
            speech("s", 500),             # index 2: barge at cut 0 -> message removed
            delta("r1", "more", 100),     # index 3: LATE
            done("r1"),                   # index 4: LATE
            playback("r1", 4800),         # index 5: LATE
        ])
        self.assertEqual(rep["barge_ins"], [{"event_id": "s", "response_ids": ["r1"]}])
        self.assertEqual(ids(rep["context"], "message"), [])
        self.assertEqual([(x["index"], x["type"], x["reason"]) for x in rep["ignored"]],
                         [(3, "text.delta", "LATE_EVENT"),
                          (4, "response.done", "LATE_EVENT"),
                          (5, "playback", "LATE_EVENT")])


class MultipleActiveResponsesTest(unittest.TestCase):
    def test_all_active_responses_truncated_in_start_order(self):
        rep = run([
            start("r1"),                  # 0
            delta("r1", "甲乙", 200),     # 1
            playback("r1", 4800),         # 2 -> 100ms -> one codepoint heard
            start("r2"),                  # 3 (overlapping reply)
            delta("r2", "丙丁", 200),     # 4 no playback -> cut 0
            speech("s", 500),             # 5 truncates both
        ])
        self.assertEqual(rep["barge_ins"],
                         [{"event_id": "s", "response_ids": ["r1", "r2"]}])
        messages = {m["id"]: m for m in rep["context"] if m["type"] == "message"}
        self.assertEqual(messages["r1"]["status"], "truncated")
        self.assertEqual(messages["r1"]["text"], "甲")
        self.assertNotIn("r2", messages)  # empty prefix removed


class NextTurnContextTest(unittest.TestCase):
    """The reported production symptom: the next turn must not see the
    unheard half-sentence from the interrupted reply."""

    def test_next_turn_context_contains_only_heard_prefix(self):
        rep = run([
            {"type": "user.message", "id": "u0", "text": "帮我查订单"},
            start("r1"),
            call("c1", "query_order"),
            result("c1", "order found"),
            delta("r1", "您的订单明天送达", 700),  # 8 codepoints over 700ms
            playback("r1", 9600),                  # 200ms -> floor(8*200/700)=2 -> "您的"
            speech("b1", 640),                     # barge
            user_message("u1", "能不能改地址"),
            start("r2"),
            delta("r2", "好的，请提供新地址", 600),
            done("r2"),
        ], context=[{"id": "u9", "role": "user", "text": "历史问题"}])
        messages = [(m["id"], m["status"], m["text"])
                    for m in rep["context"] if m["type"] == "message"]
        # Creation order: seed context, the user.message event that opens the
        # turn, the interrupted reply, the barge-in follow-up, then r2.
        self.assertEqual(messages, [
            ("u9", "completed", "历史问题"),
            ("u0", "completed", "帮我查订单"),
            ("r1", "truncated", "您的"),
            ("u1", "completed", "能不能改地址"),
            ("r2", "completed", "好的，请提供新地址"),
        ])
        # The unheard suffix must not be present in the serialized context.
        self.assertNotIn("明天送达", json.dumps(rep["context"], ensure_ascii=False))
        # The completed pre-barge query call/output remain part of history.
        self.assertIn("order found", json.dumps(rep["context"], ensure_ascii=False))


class InputValidationTest(unittest.TestCase):
    def assertCaseError(self, doc):
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_top_level_shape(self):
        self.assertCaseError(["not", "an", "object"])
        self.assertCaseError({"events": [speech("e", 1)]})
        self.assertCaseError({"name": "", "events": [speech("e", 1)]})
        self.assertCaseError({"name": "t", "events": []})
        self.assertCaseError({"name": "t", "events": "nope"})

    def test_unknown_event_type(self):
        self.assertCaseError({"name": "t", "events": [{"type": "nope"}]})

    def test_min_barge_ms_range(self):
        base = {"name": "t", "events": [speech("e", 1)]}
        for bad in (2001, -1, "300", True, None):
            doc = dict(base, min_barge_ms=bad)
            self.assertCaseError(doc)
        self.assertTrue(run([speech("e", 0)], min_barge_ms=0)["valid"])
        self.assertTrue(run([speech("e", 1)], min_barge_ms=2000)["valid"])

    def test_audio_enums(self):
        events = [start()]
        for audio in ({"sample_rate": 44100}, {"channels": 3},
                      {"sample_width": 3}, "stereo"):
            self.assertCaseError({"name": "t", "events": events, "audio": audio})

    def test_context_shape(self):
        self.assertCaseError({"name": "t", "events": [start()],
                              "context": [{"id": "u", "role": "bot", "text": "x"}]})
        self.assertCaseError({"name": "t", "events": [start()],
                              "context": [{"role": "user", "text": "x"}]})

    def test_duplicate_and_undeclared_ids(self):
        self.assertCaseError({"name": "t", "context": [
            {"id": "r1", "role": "user", "text": "x"}], "events": [start()]})
        self.assertCaseError({"name": "t", "events": [
            start(), call("c1"), call("c1", name="other")]})
        self.assertCaseError({"name": "t", "events": [
            delta("rX", "x", 10)]})
        self.assertCaseError({"name": "t", "events": [
            {"type": "tool.call", "call_id": "c1", "name": "n"}]})
        self.assertCaseError({"name": "t", "events": [
            subcall("c2", "missing")]})
        self.assertCaseError({"name": "t", "events": [result("missing")]})

    def test_event_field_constraints(self):
        self.assertCaseError({"name": "t", "events": [
            {"type": "speech", "event_id": "e", "speech_ms": -1}]})
        self.assertCaseError({"name": "t", "events": [
            start(), delta("r1", "x", 0)]})
        self.assertCaseError({"name": "t", "events": [
            start(), playback("r1", -1)]})
        self.assertCaseError({"name": "t", "events": [
            start(), {"type": "tool.result", "call_id": "c1"}]})


class CliCheckTest(unittest.TestCase):
    def _run_cli(self, paths):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bargein_check.main([str(p) for p in paths])
        reports = json.loads(out.getvalue() or "[]")
        return code, reports, err.getvalue()

    def test_no_args_returns_2(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bargein_check.main([])
        self.assertEqual(code, 2)
        self.assertIn("usage", err.getvalue())

    def test_fixture_files_exit_zero_with_ordered_array(self):
        code, reports, _ = self._run_cli([
            FIXTURES / "basic_bargein.json", FIXTURES / "strict_bargein.json"])
        self.assertEqual(code, 0)
        self.assertEqual([r["file"] for r in reports],
                         ["basic_bargein.json", "strict_bargein.json"])
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertEqual(reports[0]["context"][1]["text"], "Your order ships on Frid")
        self.assertEqual(reports[1]["cancelled_calls"], ["c1", "c1b"])

    def test_invalid_file_exit_one_with_null_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad_case.json"
            bad.write_text(json.dumps({"name": "bad_case", "events": []}),
                           encoding="utf-8")
            code, reports, _ = self._run_cli([bad])
        self.assertEqual(code, 1)
        report = reports[0]
        self.assertEqual(report["file"], "bad_case.json")
        self.assertEqual(report["name"], "bad_case")
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        for key in ("context", "barge_ins", "cancelled_calls", "ignored"):
            self.assertIsNone(report[key])

    def test_missing_file_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.json"
            code, reports, _ = self._run_cli([missing])
        self.assertEqual(code, 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIsNone(reports[0]["context"])

    def test_stdout_is_json_array(self):
        code, reports, _ = self._run_cli([FIXTURES / "basic_bargein.json"])
        self.assertEqual(code, 0)
        self.assertIsInstance(reports, list)
        self.assertEqual(len(reports), 1)


class LateLifecycleTest(unittest.TestCase):
    def test_duplicate_tool_result_writes_output_once(self):
        rep = run([
            start(),
            call("c1", "lookup"),
            result("c1", "first"),
            result("c1", "second"),   # index 3: result after completion -> LATE
        ])
        outputs = [i for i in rep["context"] if i["type"] == "function_call_output"]
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["output"], "first")
        self.assertEqual(rep["ignored"], [
            {"index": 3, "type": "tool.result", "reason": "LATE_EVENT"}])

    def test_duplicate_response_done_is_late(self):
        rep = run([start(), done(), done()])
        self.assertEqual(rep["ignored"], [
            {"index": 2, "type": "response.done", "reason": "LATE_EVENT"}])
        reply = rep["context"][0]
        self.assertEqual(reply["status"], "completed")

    def test_report_has_documented_keys(self):
        rep = run([speech("s", 500)])
        self.assertEqual(set(rep.keys()),
                         {"name", "valid", "error", "context",
                          "barge_ins", "cancelled_calls", "ignored"})
        self.assertIs(rep["valid"], True)
        self.assertIsNone(rep["error"])

    def test_barge_then_new_user_turn_and_reply_chain(self):
        # Full narrative loop: interrupt -> cancel query -> follow-up -> new
        # answer, with no unheard suffix and no stale tool output.
        rep = run([
            start("r1"),
            call("c1", "query"),
            delta("r1", "正在为您查询航班信息", 600),
            playback("r1", 4800),     # 100ms -> one codepoint "正"
            speech("b1", 400),
            result("c1", "stale query result"),
            user_message("u1", "改成高铁"),
            start("r2"),
            delta("r2", "好的，已为您改查高铁", 800),
            done("r2"),
        ])
        self.assertEqual(rep["cancelled_calls"], ["c1"])
        self.assertEqual(rep["barge_ins"], [{"event_id": "b1", "response_ids": ["r1"]}])
        self.assertEqual(rep["ignored"], [
            {"index": 5, "type": "tool.result", "reason": "LATE_EVENT"}])
        by_id = {m["id"]: m for m in rep["context"] if m["type"] == "message"}
        self.assertEqual(by_id["r1"]["status"], "truncated")
        self.assertEqual(by_id["r1"]["text"], "正")
        self.assertEqual(by_id["r1"]["audio_end_ms"], 100)
        self.assertEqual(by_id["r2"]["status"], "completed")
        self.assertNotIn("stale query result", json.dumps(rep, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()

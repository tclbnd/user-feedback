"""End-to-end diagnostic tests for the streammux governance layer.

Covers the strict_stream reproduction scenario, per-run reorder buffering and
overflow protection, event_id idempotency / seq conflicts, terminal sealing
and cleanup, tick-driven gap abort / idle reap with heartbeat keep-alive,
priority-targeted backpressure, schema validation, the CLI contract and
deterministic invariant fuzzing.
"""
import json
import random
import subprocess
import sys
import unittest
from pathlib import Path

from streammux import (
    PRIORITY_RANK,
    PriorityOutputQueue,
    StreamMultiplexer,
    evaluate_case,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_event(run_id, event_id, seq, kind="delta", now_unused=None, **extra):
    event = {"run_id": run_id, "event_id": event_id, "kind": kind}
    if kind != "heartbeat":
        event["seq"] = seq
    event.update(extra)
    return event


def ingest(mux, run_id, event_id, seq, kind="delta", now_ms=0, **extra):
    return mux.ingest(make_event(run_id, event_id, seq, kind, **extra), now_ms)


def outcome_map(report):
    return [r["outcome"] if r["op"] == "ingest" else r["op"] for r in report["results"]]


class BasicStreamMuxTest(unittest.TestCase):
    def test_basic_multiplex_and_drain(self):
        case = json.loads((ROOT / "fixtures/basic_stream.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        drain = report["results"][-2]
        self.assertEqual(len(drain["drained"]), 4)
        self.assertEqual(drain["remaining_queue"], 0)

    def test_basic_snapshot(self):
        case = json.loads((ROOT / "fixtures/basic_stream.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        snap = report["results"][-1]
        self.assertEqual(snap["streams"]["r1"]["status"], "closed")
        self.assertEqual(snap["streams"]["r2"]["status"], "active")
        self.assertEqual(snap["stats"]["delivered_total"], 4)


class StrictFixtureDiagnosticTest(unittest.TestCase):
    """Golden trace of the reproduction fixture after the governance fix."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_stream.json"))
        cls.results = cls.report["results"]

    def test_case_valid(self):
        self.assertTrue(self.report["valid"], msg=self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_stream")
        self.assertEqual(len(self.results), 15)

    def test_outcome_sequence(self):
        self.assertEqual(
            outcome_map(self.report),
            [
                "buffered",          # 0: r1 seq2 terminal arrives first (hole)
                "buffered",          # 1: r1 seq3
                "buffered",          # 2: r1 seq1 fills buffer to cap=3
                "duplicate",         # 3: exact event_id replay
                "delivered",         # 4: seq0 triggers ordered flush + seal
                "duplicate",         # 5: terminal event replayed after seal
                "post_terminal_rejected",  # 6: brand-new seq4 after close
                "buffered",          # 7: r2 seq1 with missing seq0
                "delivered",         # 8: r3 seq0, low prio self-dropped by queue
                "delivered",         # 9: r4 tool_result evicts low telemetry
                "tick",               # 10: gap timeout aborts r2
                "heartbeat",         # 11: r4 keep-alive
                "tick",               # 12: idle timeout reaps r3, r4 survives
                "drain",              # 13
                "snapshot",           # 14
            ],
        )

    def test_ordered_flush_terminal_seal_and_buffer_cleanup(self):
        flush = self.results[4]
        self.assertEqual(flush["outcome"], "delivered")
        self.assertEqual(
            [e["event_id"] for e in flush["emitted"]],
            ["e1_0", "e1_1", "e1_2"],
        )
        self.assertEqual([e["seq"] for e in flush["emitted"]], [0, 1, 2])
        # seq3 (e1_3) was a higher-seq fragment behind the terminal e1_2.
        self.assertEqual(flush["post_terminal_discarded"], 1)
        self.assertEqual(flush["stream_status"], "closed")

    def test_duplicate_and_post_terminal_handling(self):
        self.assertEqual(self.results[3]["outcome"], "duplicate")
        self.assertEqual(self.results[5]["outcome"], "duplicate")
        late = self.results[6]
        self.assertEqual(late["outcome"], "post_terminal_rejected")
        self.assertEqual(late["run_id"], "r1")
        self.assertEqual(late["stream_status"], "closed")

    def test_priority_backpressure_decisions(self):
        r3 = self.results[8]
        self.assertEqual(r3["emitted"][0]["event_id"], "e3_0")
        self.assertEqual(len(r3["backpressure_evicted"]), 0)
        self.assertEqual(
            r3["backpressure_dropped_self"][0]["event_id"], "e3_0"
        )
        self.assertEqual(r3["backpressure_dropped_self"][0]["priority"], "low")

        r4 = self.results[9]
        self.assertEqual(r4["emitted"][0]["event_id"], "e4_0")
        self.assertEqual(
            r4["backpressure_evicted"][0]["event_id"], "e1_0"
        )
        self.assertEqual(r4["backpressure_evicted"][0]["priority"], "low")
        self.assertEqual(r4["backpressure_dropped_self"], [])

    def test_clock_timeouts(self):
        self.assertEqual(self.results[10]["gap_aborted"], ["r2"])
        self.assertEqual(self.results[10]["idle_reaped"], [])
        self.assertEqual(self.results[12]["gap_aborted"], [])
        self.assertEqual(self.results[12]["idle_reaped"], ["r3"])
        # Heartbeat at 800 pushed r4 activity past the 1000ms idle window.
        hb = self.results[11]
        self.assertEqual(hb["outcome"], "heartbeat")
        self.assertEqual(hb["emitted"], [])

    def test_drain_order_protects_critical_and_high(self):
        drain = self.results[13]
        self.assertEqual(
            [e["event_id"] for e in drain["drained"]],
            ["e1_1", "e1_2", "e4_0"],
        )
        self.assertEqual(
            [e["priority"] for e in drain["drained"]],
            ["high", "critical", "high"],
        )
        self.assertEqual(drain["remaining_queue"], 0)

    def test_final_snapshot(self):
        snap = self.results[14]
        self.assertEqual(snap["clock_ms"], 1210)
        streams = snap["streams"]
        self.assertEqual(streams["r1"]["status"], "closed")
        self.assertEqual(streams["r1"]["terminal_kind"], "completed")
        self.assertEqual(streams["r1"]["next_seq"], 3)
        self.assertEqual(streams["r1"]["buffered_seqs"], [])
        self.assertEqual(streams["r1"]["last_activity_ms"], 140)

        self.assertEqual(streams["r2"]["status"], "gap_aborted")
        self.assertEqual(streams["r2"]["next_seq"], 0)
        self.assertEqual(streams["r2"]["gap_since_ms"], None)

        self.assertEqual(streams["r3"]["status"], "idle_reaped")
        self.assertEqual(streams["r3"]["next_seq"], 1)

        self.assertEqual(streams["r4"]["status"], "active")
        self.assertEqual(streams["r4"]["next_seq"], 1)
        self.assertEqual(streams["r4"]["last_activity_ms"], 800)

        self.assertEqual(snap["queue_length"], 0)
        self.assertEqual(snap["queued"], [])

        stats = snap["stats"]
        self.assertEqual(stats["ingested_total"], 11)
        self.assertEqual(stats["delivered_total"], 5)
        self.assertEqual(stats["enqueued_total"], 4)
        self.assertEqual(stats["drained_total"], 3)
        self.assertEqual(stats["duplicates_dropped"], 2)
        self.assertEqual(stats["seq_conflicts"], 0)
        self.assertEqual(stats["post_terminal_rejected"], 2)
        self.assertEqual(stats["gap_aborts"], 1)
        self.assertEqual(stats["idle_reaps"], 1)
        self.assertEqual(stats["buffer_overflows"], 0)
        self.assertEqual(stats["backpressure_dropped"], 2)
        self.assertEqual(
            stats["dropped_by_priority"],
            {"low": 2, "normal": 0, "high": 0, "critical": 0},
        )

    def test_accounting_invariants(self):
        snap = self.results[14]
        ingest_results = [r for r in self.results if r["op"] == "ingest"]
        self.assertEqual(
            snap["stats"]["delivered_total"],
            sum(len(r["emitted"]) for r in ingest_results),
        )
        evictions = sum(len(r["backpressure_evicted"]) for r in ingest_results)
        self_drops = sum(
            len(r["backpressure_dropped_self"]) for r in ingest_results
        )
        self.assertEqual(evictions + self_drops, snap["stats"]["backpressure_dropped"])
        self.assertEqual(sum(snap["stats"]["dropped_by_priority"].values()),
                         snap["stats"]["backpressure_dropped"])
        # enqueued items either still queued, drained, or evicted.
        self.assertEqual(
            snap["stats"]["enqueued_total"],
            snap["queue_length"] + snap["stats"]["drained_total"] + evictions,
        )


class ReorderAndFlushTest(unittest.TestCase):
    def test_out_of_order_buffer_then_contiguous_flush(self):
        mux = StreamMultiplexer(max_reorder_buffer=8)
        r2 = ingest(mux, "r", "e2", 2, kind="delta", now_ms=10)
        r1 = ingest(mux, "r", "e1", 1, kind="tool_result", now_ms=20)
        self.assertEqual(r2["outcome"], "buffered")
        self.assertEqual(r1["outcome"], "buffered")
        self.assertEqual(mux.snapshot()["streams"]["r"]["buffered_seqs"], [1, 2])

        r0 = ingest(mux, "r", "e0", 0, kind="telemetry", now_ms=30)
        self.assertEqual(r0["outcome"], "delivered")
        self.assertEqual([e["event_id"] for e in r0["emitted"]], ["e0", "e1", "e2"])
        self.assertEqual([e["seq"] for e in r0["emitted"]], [0, 1, 2])
        snap = mux.snapshot()
        self.assertEqual(snap["streams"]["r"]["buffered_seqs"], [])
        self.assertEqual(snap["streams"]["r"]["next_seq"], 3)
        self.assertEqual(snap["stats"]["delivered_total"], 3)

    def test_flush_keeps_gap_timer_for_remaining_hole(self):
        mux = StreamMultiplexer(max_reorder_buffer=8, gap_timeout_ms=100,
                                idle_timeout_ms=10_000)
        ingest(mux, "r", "e3", 3, now_ms=0)
        ingest(mux, "r", "e1", 1, now_ms=10)
        # seq0 flush delivers e0 then e1; seq2 is still missing, seq3 waits.
        flush = ingest(mux, "r", "e0", 0, now_ms=20)
        self.assertEqual([e["seq"] for e in flush["emitted"]], [0, 1])
        st = mux.streams["r"]
        self.assertEqual(st["buffer"].keys(), {3})
        self.assertEqual(st["gap_since_ms"], 20)

        before = mux.tick(119)
        self.assertEqual(before["gap_aborted"], [])
        after = mux.tick(120)  # 120 - 20 == 100 -> boundary abort
        self.assertEqual(after["gap_aborted"], ["r"])
        self.assertEqual(mux.streams["r"]["status"], "gap_aborted")
        self.assertEqual(mux.streams["r"]["buffer"], {})

    def test_run_id_isolation(self):
        mux = StreamMultiplexer(max_reorder_buffer=4)
        ingest(mux, "r1", "a5", 5, now_ms=0)  # deep hole in r1
        r2 = ingest(mux, "r2", "b0", 0, kind="tool_call", now_ms=1)
        self.assertEqual(r2["outcome"], "delivered")
        snap = mux.snapshot()
        self.assertEqual(snap["streams"]["r1"]["buffered_seqs"], [5])
        self.assertEqual(snap["streams"]["r1"]["next_seq"], 0)
        self.assertEqual(snap["streams"]["r2"]["buffered_seqs"], [])
        self.assertEqual(snap["streams"]["r2"]["next_seq"], 1)

        r1e0 = ingest(mux, "r1", "a0", 0, now_ms=2)
        self.assertEqual([e["event_id"] for e in r1e0["emitted"]], ["a0"])
        # Hole at seq1..4 remains; seq5 stays buffered.
        self.assertEqual(mux.snapshot()["streams"]["r1"]["buffered_seqs"], [5])
        drained = mux.drain()["drained"]
        self.assertEqual([e["event_id"] for e in drained], ["b0", "a0"])

    def test_same_event_id_across_runs_is_independent(self):
        mux = StreamMultiplexer()
        r1 = ingest(mux, "r1", "shared", 0, now_ms=0)
        r2 = ingest(mux, "r2", "shared", 0, now_ms=1)
        self.assertEqual(r1["outcome"], "delivered")
        self.assertEqual(r2["outcome"], "delivered")
        self.assertEqual(mux.stats["duplicates_dropped"], 0)


class BufferOverflowTest(unittest.TestCase):
    def test_overflow_protects_buffer_and_kills_stream(self):
        mux = StreamMultiplexer(max_reorder_buffer=2)
        ingest(mux, "r", "a2", 2, now_ms=0)
        ingest(mux, "r", "a3", 3, now_ms=1)
        overflow = ingest(mux, "r", "a4", 4, now_ms=2)
        self.assertEqual(overflow["outcome"], "buffer_overflow")
        self.assertEqual(overflow["stream_status"], "buffer_overflow")
        self.assertEqual(mux.stats["buffer_overflows"], 1)
        st = mux.streams["r"]
        self.assertEqual(st["status"], "buffer_overflow")
        self.assertEqual(st["buffer"], {})
        self.assertEqual(st["gap_since_ms"], None)
        # Accepted buffered ids remain recorded; the rejected overflow id does not.
        self.assertEqual(st["seen"], {"a2", "a3"})
        self.assertEqual(mux.snapshot()["streams"]["r"]["buffered_seqs"], [])

        late = ingest(mux, "r", "a5", 5, now_ms=3)
        self.assertEqual(late["outcome"], "post_terminal_rejected")
        self.assertEqual(mux.stats["post_terminal_rejected"], 1)

    def test_buffer_capacity_is_exact(self):
        report = evaluate_case({
            "config": {"max_reorder_buffer": 1},
            "actions": [
                {"op": "ingest", "now_ms": 0,
                 "event": make_event("r", "b1", 1)},
                {"op": "ingest", "now_ms": 1,
                 "event": make_event("r", "b2", 2)},
            ],
        })
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["results"][0]["outcome"], "buffered")
        self.assertEqual(report["results"][1]["outcome"], "buffer_overflow")


class DedupAndSeqConflictTest(unittest.TestCase):
    def test_duplicate_does_not_reemit_or_refresh_activity(self):
        mux = StreamMultiplexer(idle_timeout_ms=100)
        first = ingest(mux, "r", "e0", 0, now_ms=10)
        self.assertEqual(first["outcome"], "delivered")
        dup = ingest(mux, "r", "e0", 0, now_ms=20)
        self.assertEqual(dup["outcome"], "duplicate")
        self.assertEqual(dup["emitted"], [])
        self.assertEqual(mux.stats["duplicates_dropped"], 1)
        self.assertEqual(mux.stats["delivered_total"], 1)
        self.assertEqual(mux.streams["r"]["last_activity_ms"], 10)

    def test_duplicate_after_seal_takes_precedence(self):
        mux = StreamMultiplexer()
        ingest(mux, "r", "t0", 0, kind="completed", now_ms=0)
        replay = ingest(mux, "r", "t0", 0, kind="completed", now_ms=1)
        self.assertEqual(replay["outcome"], "duplicate")
        self.assertEqual(mux.stats["duplicates_dropped"], 1)
        self.assertEqual(mux.stats["post_terminal_rejected"], 0)

    def test_seq_conflict_after_cursor_advanced(self):
        mux = StreamMultiplexer()
        ingest(mux, "r", "e0", 0, now_ms=0)
        conflict = ingest(mux, "r", "e0b", 0, now_ms=1)
        self.assertEqual(conflict["outcome"], "seq_conflict")
        self.assertEqual(mux.stats["seq_conflicts"], 1)
        self.assertNotIn("e0b", mux.streams["r"]["seen"])
        # The real successor still flows.
        nxt = ingest(mux, "r", "e1", 1, now_ms=2)
        self.assertEqual(nxt["outcome"], "delivered")
        self.assertEqual([e["event_id"] for e in nxt["emitted"]], ["e1"])

    def test_seq_conflict_against_buffered_seq_keeps_original(self):
        mux = StreamMultiplexer()
        ingest(mux, "r", "e1-orig", 1, now_ms=0)
        clash = ingest(mux, "r", "e1-clash", 1, now_ms=1)
        self.assertEqual(clash["outcome"], "seq_conflict")
        self.assertEqual(mux.stats["seq_conflicts"], 1)
        flush = ingest(mux, "r", "e0", 0, now_ms=2)
        self.assertEqual(
            [e["event_id"] for e in flush["emitted"]],
            ["e0", "e1-orig"],
        )
        self.assertNotIn("e1-clash", mux.streams["r"]["seen"])


class TerminalSealingTest(unittest.TestCase):
    def test_terminal_trigger_discards_higher_buffered_fragments(self):
        mux = StreamMultiplexer(max_reorder_buffer=8)
        ingest(mux, "r", "d1", 1, kind="delta", now_ms=0)
        ingest(mux, "r", "d2", 2, kind="delta", now_ms=1)
        terminal = ingest(mux, "r", "t0", 0, kind="failed", now_ms=2)
        self.assertEqual(terminal["outcome"], "delivered")
        self.assertEqual([e["event_id"] for e in terminal["emitted"]], ["t0"])
        self.assertEqual(terminal["post_terminal_discarded"], 2)
        self.assertEqual(terminal["stream_status"], "closed")
        st = mux.streams["r"]
        self.assertEqual(st["terminal_kind"], "failed")
        self.assertEqual(st["buffer"], {})
        self.assertEqual(st["gap_since_ms"], None)
        self.assertEqual(mux.stats["post_terminal_rejected"], 2)

        late = ingest(mux, "r", "d3", 3, kind="delta", now_ms=3)
        self.assertEqual(late["outcome"], "post_terminal_rejected")
        replay = ingest(mux, "r", "d1", 1, kind="delta", now_ms=4)
        self.assertEqual(replay["outcome"], "duplicate")
        self.assertEqual(mux.stats["post_terminal_rejected"], 3)

    def test_each_terminal_kind_seals(self):
        for kind in ("completed", "failed", "canceled"):
            with self.subTest(kind=kind):
                mux = StreamMultiplexer()
                result = ingest(mux, "r", f"t-{kind}", 0, kind=kind, now_ms=0)
                self.assertEqual(result["stream_status"], "closed")
                self.assertEqual(mux.streams["r"]["terminal_kind"], kind)
                self.assertEqual(result["emitted"][0]["priority"], "critical")


class TickReapingTest(unittest.TestCase):
    def test_gap_abort_boundary_and_ascending_order(self):
        mux = StreamMultiplexer(gap_timeout_ms=50, idle_timeout_ms=10_000)
        ingest(mux, "r_a", "a1", 1, now_ms=0)
        ingest(mux, "r_b", "b1", 1, now_ms=0)
        self.assertEqual(mux.tick(49)["gap_aborted"], [])
        tick = mux.tick(50)
        self.assertEqual(tick["gap_aborted"], ["r_a", "r_b"])
        self.assertEqual(tick["idle_reaped"], [])
        self.assertEqual(mux.stats["gap_aborts"], 2)
        for rid in ("r_a", "r_b"):
            self.assertEqual(mux.streams[rid]["status"], "gap_aborted")
            self.assertEqual(mux.streams[rid]["buffer"], {})
        # Dead streams are not re-reported on later ticks.
        later = mux.tick(5000)
        self.assertEqual(later["gap_aborted"], [])
        self.assertEqual(later["idle_reaped"], [])
        self.assertEqual(mux.stats["gap_aborts"], 2)

    def test_idle_reap_boundary(self):
        mux = StreamMultiplexer(gap_timeout_ms=10_000, idle_timeout_ms=100)
        ingest(mux, "r", "e0", 0, now_ms=0)
        self.assertEqual(mux.tick(99)["idle_reaped"], [])
        tick = mux.tick(100)
        self.assertEqual(tick["idle_reaped"], ["r"])
        self.assertEqual(mux.streams["r"]["status"], "idle_reaped")
        self.assertEqual(mux.stats["idle_reaps"], 1)

    def test_heartbeat_keepalive_prevents_idle_reap(self):
        mux = StreamMultiplexer(gap_timeout_ms=10_000, idle_timeout_ms=100)
        ingest(mux, "r", "e0", 0, now_ms=0)
        self.assertEqual(mux.tick(99)["idle_reaped"], [])
        hb = ingest(mux, "r", "hb1", None, kind="heartbeat", now_ms=100)
        self.assertEqual(hb["outcome"], "heartbeat")
        self.assertEqual(mux.streams["r"]["last_activity_ms"], 100)
        self.assertEqual(mux.tick(199)["idle_reaped"], [])  # 99ms since hb
        reap = mux.tick(200)                            # 100ms since hb
        self.assertEqual(reap["idle_reaped"], ["r"])

    def test_duplicate_heartbeat_does_not_refresh_activity(self):
        mux = StreamMultiplexer(idle_timeout_ms=100)
        ingest(mux, "r", "hb", None, kind="heartbeat", now_ms=0)
        ingest(mux, "r", "hb", None, kind="heartbeat", now_ms=50)  # duplicate
        self.assertEqual(mux.stats["duplicates_dropped"], 1)
        self.assertEqual(mux.streams["r"]["last_activity_ms"], 0)
        tick = mux.tick(100)  # 100ms since the real heartbeat at t=0
        self.assertEqual(tick["idle_reaped"], ["r"])

    def test_gap_timeout_takes_precedence_over_idle(self):
        mux = StreamMultiplexer(gap_timeout_ms=50, idle_timeout_ms=1000)
        ingest(mux, "r", "e1", 1, now_ms=0)  # gap armed at 0, activity at 0
        tick = mux.tick(60)
        self.assertEqual(tick["gap_aborted"], ["r"])
        self.assertEqual(tick["idle_reaped"], [])


class PriorityOutputQueueTest(unittest.TestCase):
    @staticmethod
    def qevent(event_id, priority, run_id="r", seq=0):
        return {"run_id": run_id, "seq": seq, "event_id": event_id,
                "kind": "delta", "priority": priority, "payload": {}}

    def test_clean_append_until_capacity(self):
        q = PriorityOutputQueue(2)
        self.assertEqual(q.enqueue(self.qevent("a", "low")), (None, None))
        self.assertEqual(q.enqueue(self.qevent("b", "high")), (None, None))
        self.assertEqual(len(q), 2)
        self.assertEqual(q.enqueued_total, 2)

    def test_evicts_lowest_rank_below_incoming(self):
        q = PriorityOutputQueue(3)
        q.enqueue(self.qevent("L1", "low"))
        q.enqueue(self.qevent("N1", "normal"))
        q.enqueue(self.qevent("H1", "high"))
        evicted, self_drop = q.enqueue(self.qevent("C1", "critical"))
        self.assertIsNone(self_drop)
        self.assertEqual(evicted["event_id"], "L1")
        self.assertEqual(evicted["priority"], "low")
        self.assertEqual([e["event_id"] for e in q.summaries()], ["N1", "H1", "C1"])
        self.assertEqual(q.backpressure_dropped, 1)
        self.assertEqual(q.dropped_by_priority["low"], 1)
        self.assertEqual(q.enqueued_total, 4)
        self.assertEqual(q.evicted_log[0]["event_id"], "L1")

    def test_rank_tie_breaks_to_oldest_fifo(self):
        q = PriorityOutputQueue(3)
        q.enqueue(self.qevent("La", "low"))
        q.enqueue(self.qevent("Lb", "low"))
        q.enqueue(self.qevent("N", "normal"))
        evicted, _ = q.enqueue(self.qevent("H", "high"))
        self.assertEqual(evicted["event_id"], "La")
        self.assertEqual([e["event_id"] for e in q.summaries()], ["Lb", "N", "H"])

    def test_lowest_incoming_is_self_dropped(self):
        q = PriorityOutputQueue(2)
        q.enqueue(self.qevent("C", "critical"))
        q.enqueue(self.qevent("H", "high"))
        evicted, self_drop = q.enqueue(self.qevent("L", "low"))
        self.assertIsNone(evicted)
        self.assertEqual(self_drop["event_id"], "L")
        self.assertEqual([e["event_id"] for e in q.summaries()], ["C", "H"])
        self.assertEqual(q.enqueued_total, 2)  # newcomer never appended
        self.assertEqual(q.backpressure_dropped, 1)
        self.assertEqual(q.dropped_by_priority["low"], 1)
        self.assertEqual(q.self_dropped_log[0]["event_id"], "L")

    def test_equal_rank_is_not_strictly_lower(self):
        q = PriorityOutputQueue(2)
        q.enqueue(self.qevent("N1", "normal"))
        q.enqueue(self.qevent("N2", "normal"))
        evicted, self_drop = q.enqueue(self.qevent("N3", "normal"))
        self.assertIsNone(evicted)
        self.assertEqual(self_drop["event_id"], "N3")
        self.assertEqual([e["event_id"] for e in q.summaries()], ["N1", "N2"])

    def test_critical_traffic_not_evicted_by_critical(self):
        q = PriorityOutputQueue(2)
        q.enqueue(self.qevent("C1", "critical"))
        q.enqueue(self.qevent("C2", "critical"))
        _, self_drop = q.enqueue(self.qevent("C3", "critical"))
        self.assertEqual(self_drop["event_id"], "C3")
        self.assertEqual([e["event_id"] for e in q.summaries()], ["C1", "C2"])

    def test_drain_partial_and_all(self):
        q = PriorityOutputQueue(8)
        for i in range(4):
            q.enqueue(self.qevent(f"e{i}", "normal", seq=i))
        first = q.drain(2)
        self.assertEqual([e["event_id"] for e in first], ["e0", "e1"])
        self.assertEqual(len(q), 2)
        rest = q.drain()
        self.assertEqual([e["event_id"] for e in rest], ["e2", "e3"])
        self.assertEqual(q.drained_total, 4)
        self.assertEqual(q.drain(), [])

    def test_invalid_capacity_rejected(self):
        for bad in (0, -1, True, False, "3", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    PriorityOutputQueue(bad)


class BackpressureEndToEndTest(unittest.TestCase):
    """The production incident: telemetry must not crowd out tool/terminal."""

    def test_high_and_critical_survive_telemetry_flood(self):
        report = evaluate_case({
            "config": {"queue_capacity": 2},
            "actions": [
                {"op": "ingest", "now_ms": 0,
                 "event": make_event("rA", "telA", 0, kind="telemetry")},
                {"op": "ingest", "now_ms": 1,
                 "event": make_event("rB", "telB", 0, kind="telemetry")},
                {"op": "ingest", "now_ms": 2,
                 "event": make_event("rC", "toolRes", 0, kind="tool_result")},
                {"op": "ingest", "now_ms": 3,
                 "event": make_event("rD", "terminal", 0, kind="completed")},
                {"op": "drain"},
                {"op": "snapshot"},
            ],
        })
        self.assertTrue(report["valid"], report["error"])
        ingests = [r for r in report["results"] if r["op"] == "ingest"]
        # rC evicts the oldest low item (telA, FIFO tie rule).
        self.assertEqual(ingests[2]["backpressure_evicted"][0]["event_id"], "telA")
        # rD (critical) evicts the remaining low item (telB).
        self.assertEqual(ingests[3]["backpressure_evicted"][0]["event_id"], "telB")
        drained = report["results"][4]["drained"]
        self.assertEqual([e["event_id"] for e in drained], ["toolRes", "terminal"])
        self.assertEqual([e["priority"] for e in drained], ["high", "critical"])
        snap = report["results"][5]
        self.assertEqual(snap["stats"]["dropped_by_priority"]["low"], 2)
        self.assertEqual(snap["stats"]["backpressure_dropped"], 2)
        self.assertEqual(snap["queue_length"], 0)

    def test_low_telemetry_self_drops_when_queue_holds_important_events(self):
        report = evaluate_case({
            "config": {"queue_capacity": 2},
            "actions": [
                {"op": "ingest", "now_ms": 0,
                 "event": make_event("rH", "toolRes", 0, kind="tool_result")},
                {"op": "ingest", "now_ms": 1,
                 "event": make_event("rC", "done", 0, kind="completed")},
                {"op": "ingest", "now_ms": 2,
                 "event": make_event("rL", "tel", 0, kind="telemetry")},
                {"op": "drain"},
            ],
        })
        self.assertTrue(report["valid"], report["error"])
        low_result = report["results"][2]
        self.assertEqual(low_result["outcome"], "delivered")  # stream delivery...
        self.assertEqual(low_result["backpressure_dropped_self"][0]["event_id"], "tel")
        drained = report["results"][3]["drained"]
        self.assertEqual([e["event_id"] for e in drained], ["toolRes", "done"])


class SchemaValidationTest(unittest.TestCase):
    def evaluate(self, actions, config=None):
        case = {"actions": actions}
        if config is not None:
            case["config"] = config
        return evaluate_case(case)

    def test_first_timestamp_zero_accepted(self):
        report = self.evaluate([
            {"op": "ingest", "now_ms": 0,
             "event": make_event("r", "e0", 0, kind="delta")},
        ])
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["results"][0]["outcome"], "delivered")

    def test_default_name_used(self):
        report = evaluate_case(
            {"actions": [{"op": "snapshot"}]}, default_name="custom-case"
        )
        self.assertTrue(report["valid"])
        self.assertEqual(report["name"], "custom-case")

    def test_invalid_config_values(self):
        bad_configs = [
            {"max_reorder_buffer": 0},
            {"max_reorder_buffer": -3},
            {"max_reorder_buffer": "3"},
            {"max_reorder_buffer": True},
            {"gap_timeout_ms": 0},
            {"gap_timeout_ms": 1.5},
            {"idle_timeout_ms": -1},
            {"queue_capacity": 0},
            {"queue_capacity": False},
            {"queue_capacity": "16"},
        ]
        for config in bad_configs:
            with self.subTest(config=config):
                report = self.evaluate([{"op": "snapshot"}], config=config)
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])
                self.assertEqual(report["results"], [])

    def test_clock_regression_rejected(self):
        report = self.evaluate([
            {"op": "ingest", "now_ms": 100,
             "event": make_event("r", "e0", 0)},
            {"op": "tick", "now_ms": 99},
        ])
        self.assertFalse(report["valid"])
        self.assertIn("clock regression", report["error"])

        report = self.evaluate([
            {"op": "tick", "now_ms": 50},
            {"op": "ingest", "now_ms": 49,
             "event": make_event("r", "e0", 0)},
        ])
        self.assertFalse(report["valid"])

    def test_invalid_timestamps(self):
        for bad in (-1, 1.5, True, "10"):
            with self.subTest(bad=bad):
                report = self.evaluate([
                    {"op": "tick", "now_ms": bad},
                ])
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])

    def test_bad_envelope_and_ops(self):
        self.assertFalse(evaluate_case(None)["valid"])
        self.assertFalse(evaluate_case({})["valid"])
        self.assertFalse(evaluate_case({"actions": []})["valid"])
        self.assertFalse(evaluate_case({"actions": [42]})["valid"])
        self.assertFalse(self.evaluate([{"op": "frobnicate"}])["valid"])
        self.assertFalse(self.evaluate([{"op": "ingest", "now_ms": 1}])["valid"])
        self.assertFalse(self.evaluate(
            [{"op": "ingest", "event": make_event("r", "e", 0)}])["valid"])
        self.assertFalse(self.evaluate([{"op": "tick"}])["valid"])

    def test_malformed_events(self):
        base = {"run_id": "r", "event_id": "e", "kind": "delta", "seq": 0}
        mutations = [
            {"run_id": ""},
            {"run_id": 123},
            {"event_id": ""},
            {"event_id": None},
            {"kind": "unknown"},
            {"seq": -1},
            {"seq": True},
            {"seq": 1.5},
            {"seq": "0"},
            {"priority": "urgent"},
            {"priority": 5},
            {"priority": None},
            {"payload": ["not", "a", "dict"]},
            {"payload": None},
        ]
        for mutation in mutations:
            event = dict(base)
            event.update(mutation)
            with self.subTest(mutation=mutation):
                report = self.evaluate([
                    {"op": "ingest", "now_ms": 0, "event": event},
                ])
                self.assertFalse(report["valid"], msg=f"expected invalid for {mutation}")
                self.assertTrue(report["error"])

        # delta without seq
        report = self.evaluate([
            {"op": "ingest", "now_ms": 0,
             "event": {"run_id": "r", "event_id": "e", "kind": "delta"}},
        ])
        self.assertFalse(report["valid"])

        # heartbeat must omit/null seq
        for bad_seq in (0, "x"):
            report = self.evaluate([
                {"op": "ingest", "now_ms": 0,
                 "event": {"run_id": "r", "event_id": "h",
                           "kind": "heartbeat", "seq": bad_seq}},
            ])
            self.assertFalse(report["valid"])

        # event itself must be an object
        report = self.evaluate([{"op": "ingest", "now_ms": 0, "event": "plain"}])
        self.assertFalse(report["valid"])

    def test_invalid_drain_max_items(self):
        for bad in (0, -1, 1.5, "2", True):
            report = self.evaluate([{"op": "drain", "max_items": bad}])
            self.assertFalse(report["valid"], msg=f"max_items={bad}")


class CliContractTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "mux_check.py"), *args],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )

    def test_cli_strict_and_basic_exit_zero(self):
        proc = self.run_cli(
            str(FIXTURES / "strict_stream.json"),
            str(FIXTURES / "basic_stream.json"),
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertEqual(reports[0]["name"], "strict_stream")

    def test_cli_missing_file_exit_one(self):
        proc = self.run_cli(str(ROOT / "fixtures" / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertTrue(reports[0]["error"].startswith("read error"))

    def test_cli_no_args_exit_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "mux_check.py")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage", proc.stderr)


class DeterministicInvariantFuzzTest(unittest.TestCase):
    """Seed-driven interleavings: every valid case must satisfy invariants."""

    SEEDS = range(24)

    def _random_case(self, rng, label):
        runs = ["r1", "r2", "r3"]
        kinds = ["delta", "delta", "telemetry", "tool_call",
                 "tool_result", "heartbeat", "completed", "failed"]
        state = {rid: {"counter": 0, "past": []} for rid in runs}
        actions = []
        clock = 0
        for _ in range(rng.randint(80, 140)):
            clock += rng.choice([0, 1, 2, 5, 20, 60, 200])
            roll = rng.random()
            if roll < 0.62:
                rid = rng.choice(runs)
                st = state[rid]
                if st["past"] and rng.random() < 0.25:
                    eid, seq, kind = rng.choice(st["past"])
                    event = make_event(rid, eid, seq, kind=kind)
                else:
                    st["counter"] += 1
                    eid = f"{rid}-e{st['counter']}"
                    kind = rng.choice(kinds)
                    if kind == "heartbeat":
                        seq = None
                        event = make_event(rid, eid, None, kind=kind)
                    else:
                        seq = rng.choice([0, 0, 1, 1, 2, 3, st["counter"]])
                        event = make_event(rid, eid, seq, kind=kind)
                    st["past"].append((eid, seq, kind))
                actions.append({"op": "ingest", "now_ms": clock, "event": event})
            elif roll < 0.80:
                actions.append({"op": "tick", "now_ms": clock})
            elif roll < 0.92:
                action = {"op": "drain"}
                if rng.random() < 0.5:
                    action["max_items"] = rng.randint(1, 3)
                actions.append(action)
            else:
                actions.append({"op": "snapshot"})
        return {
            "name": f"fuzz-{label}",
            "config": {
                "max_reorder_buffer": rng.randint(1, 4),
                "gap_timeout_ms": rng.randint(20, 120),
                "idle_timeout_ms": rng.randint(50, 300),
                "queue_capacity": rng.randint(1, 4),
            },
            "actions": actions,
        }

    def test_all_fuzz_cases_hold_invariants(self):
        for seed in self.SEEDS:
            rng = random.Random(1000 + seed)
            case = self._random_case(rng, seed)
            with self.subTest(seed=seed):
                report = evaluate_case(case)
                self.assertTrue(report["valid"], msg=report.get("error"))
                results = report["results"]
                ingest_results = [r for r in results if r["op"] == "ingest"]

                # Per-run emitted sequences are a contiguous prefix from seq 0.
                per_run_seqs = {}
                for r in ingest_results:
                    bucket = per_run_seqs.setdefault(r["run_id"], [])
                    bucket.extend(e["seq"] for e in r["emitted"])
                for rid, seqs in per_run_seqs.items():
                    self.assertEqual(
                        seqs, list(range(len(seqs))),
                        msg=f"non-contiguous delivery for {rid}: {seqs}",
                    )
                    # Every delivered event carries a resolvable priority.
                    for r in ingest_results:
                        for e in r["emitted"]:
                            self.assertIn(e["priority"], PRIORITY_RANK)

                snap = results[-1] if results and results[-1]["op"] == "snapshot" else None
                if snap is None:
                    snap = evaluate_case({**case, "actions": case["actions"] + [{"op": "snapshot"}]})["results"][-1]

                stats = snap["stats"]
                self.assertEqual(
                    stats["delivered_total"],
                    sum(len(r["emitted"]) for r in ingest_results),
                )
                evictions = sum(len(r["backpressure_evicted"]) for r in ingest_results)
                self_drops = sum(len(r["backpressure_dropped_self"]) for r in ingest_results)
                self.assertEqual(evictions + self_drops, stats["backpressure_dropped"])
                self.assertEqual(
                    sum(stats["dropped_by_priority"].values()),
                    stats["backpressure_dropped"],
                )
                drain_count = sum(
                    len(r["drained"]) for r in results if r["op"] == "drain"
                )
                self.assertEqual(drain_count, stats["drained_total"])
                self.assertEqual(snap["queue_length"], len(snap["queued"]))
                self.assertEqual(
                    stats["enqueued_total"],
                    snap["queue_length"] + stats["drained_total"] + evictions,
                )
                # Lifecycle states are all known.
                for view in snap["streams"].values():
                    self.assertIn(
                        view["status"],
                        {"active", "closed", "gap_aborted", "idle_reaped", "buffer_overflow"},
                    )
                    self.assertEqual(view["buffered_seqs"], sorted(view["buffered_seqs"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)


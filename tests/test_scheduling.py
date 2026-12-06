"""Same-urgency scheduling rules from RFC 9218 section 10 and the README."""
import unittest

from h3prio import evaluate_case


def open_event(sid, size, priority=None, at=0):
    ev = {"op": "open", "at": at, "stream": sid, "size": size}
    if priority is not None:
        ev["priority"] = priority
    return ev


def update_event(sid, priority, at):
    return {"op": "update", "at": at, "stream": sid, "priority": priority}


def run(events, name="case"):
    return evaluate_case({"name": name, "events": events})


class IncrementalRoundRobinTest(unittest.TestCase):
    def test_incremental_peers_rotate_by_stream_id(self):
        rep = run([
            open_event(0, 2, "u=1, i"),
            open_event(4, 2, "u=1, i"),
            open_event(8, 2, "u=1, i"),
        ])
        # One unit per stream per pass instead of finishing one stream first.
        self.assertEqual(rep["timeline"], [0, 4, 8, 0, 4, 8])

    def test_progressive_images_interleave_not_serialize(self):
        # The regression behind the ticket: same-page incremental images must
        # make progress together rather than being sent one after another.
        rep = run([open_event(sid, 4, "u=2, i") for sid in (0, 4, 8, 12)])
        self.assertEqual(
            rep["timeline"],
            [0, 4, 8, 12, 0, 4, 8, 12, 0, 4, 8, 12, 0, 4, 8, 12],
        )

    def test_cursor_wraps_after_served_stream_drains(self):
        rep = run([
            open_event(4, 1, "u=1, i"),
            open_event(8, 3, "u=1, i"),
            # Stream 4 drains on tick 0; a smaller id joins on tick 1 while
            # the cursor points at 8, so it is picked only after wrapping.
            open_event(0, 2, "u=1, i", at=1),
        ])
        self.assertEqual(rep["timeline"], [4, 8, 0, 8, 0, 8])

    def test_new_peer_joins_rotation_immediately_when_smaller_than_cursor(self):
        rep = run([
            open_event(4, 2, "u=1, i"),
            open_event(8, 2, "u=1, i"),
            open_event(0, 2, "u=1, i", at=2),
        ])
        self.assertEqual(rep["timeline"], [4, 8, 0, 4, 8, 0])

    def test_round_robin_cursor_is_per_urgency(self):
        rep = run([
            open_event(0, 4, "u=0, i"),
            open_event(4, 4, "u=0, i"),
            open_event(8, 4, "u=1, i"),
            open_event(12, 4, "u=1, i"),
        ])
        self.assertEqual(
            rep["timeline"],
            [0, 4, 0, 4, 0, 4, 0, 4, 8, 12, 8, 12, 8, 12, 8, 12],
        )
        cursors = rep  # each urgency keeps its own last-served stream

    def test_joining_incremental_stream_joins_rotation(self):
        rep = run([
            open_event(0, 3, "u=1, i"),
            open_event(4, 3, "u=1, i"),
            open_event(8, 3, "u=1, i", at=2),
        ])
        self.assertEqual(rep["timeline"], [0, 4, 8, 0, 4, 8, 0, 4, 8])


class NonIncrementalFirstTest(unittest.TestCase):
    def test_non_incremental_sent_before_incremental_peers(self):
        rep = run([
            open_event(0, 3, "u=1, i"),
            open_event(4, 2, "u=1"),
        ])
        self.assertEqual(rep["timeline"], [4, 4, 0, 0, 0])

    def test_non_incremental_peers_are_stream_id_ordered(self):
        rep = run([
            open_event(8, 2, "u=1"),
            open_event(0, 2, "u=1"),
            open_event(4, 2, "u=1, i"),
        ])
        self.assertEqual(rep["timeline"], [0, 0, 8, 8, 4, 4])

    def test_non_incremental_drains_even_if_higher_id_opens_later(self):
        rep = run([
            open_event(0, 3, "u=1"),
            open_event(4, 3, "u=1, i", at=1),
        ])
        # Stream 0 keeps the floor until it finishes, even at tick 1 when the
        # incremental peer becomes available.
        self.assertEqual(rep["timeline"], [0, 0, 0, 4, 4, 4])


class UrgencyOrderingTest(unittest.TestCase):
    def test_lower_urgency_preempts_higher_urgency(self):
        rep = run([
            open_event(0, 3, "u=2, i"),
            open_event(4, 2, "u=0"),
        ])
        self.assertEqual(rep["timeline"], [4, 4, 0, 0, 0])

    def test_default_urgency_is_three_and_non_incremental(self):
        rep = run([open_event(0, 2), open_event(4, 2, "u=3, i")])
        # Equal urgency: the default non-incremental stream goes first.
        self.assertEqual(rep["timeline"], [0, 0, 4, 4])
        self.assertEqual(
            [(s["urgency"], s["incremental"]) for s in rep["streams"]],
            [(3, False), (3, True)],
        )

    def test_tick_without_live_stream_records_null(self):
        rep = run([open_event(0, 1, at=2)])
        self.assertEqual(rep["timeline"], [None, None, 0])


class UpdateChangesSchedulingTest(unittest.TestCase):
    def test_update_to_incremental_joins_rotation(self):
        rep = run([
            open_event(0, 4, "u=1"),
            open_event(4, 4, "u=1, i"),
            update_event(0, "u=1, i", at=1),
        ])
        # Tick 0: non-incremental 0 wins and sends one unit; the update at
        # tick 1 turns 0 into an incremental peer, so the remaining units are
        # shared round-robin starting after the cursor (which is unset).
        self.assertEqual(rep["timeline"], [0, 0, 4, 0, 4, 0, 4, 4])

    def test_update_to_non_incremental_takes_over(self):
        rep = run([
            open_event(0, 3, "u=1, i"),
            open_event(4, 3, "u=1, i"),
            update_event(4, "u=1", at=2),
        ])
        # RR gives 0, 4 then stream 4 becomes non-incremental and drains.
        self.assertEqual(rep["timeline"], [0, 4, 4, 4, 0, 0])

    def test_urgency_update_cannot_preempt_sole_occupant_of_lower_urgency(self):
        rep = run([
            open_event(0, 3, "u=0"),
            open_event(4, 3, "u=2"),
            update_event(4, "u=0", at=1),
        ])
        # Stream 0 alone owns urgency 0 on tick 0; non-incremental peers run
        # in stream-id order, so the update merely queues stream 4 behind it.
        self.assertEqual(rep["timeline"], [0, 0, 0, 4, 4, 4])

    def test_urgency_update_jumps_ahead_of_higher_urgency_streams(self):
        rep = run([
            open_event(0, 3, "u=2, i"),
            open_event(4, 3, "u=2, i"),
            update_event(4, "u=0, i", at=1),
        ])
        # Tick 0 serves 0 (only live stream at that point).  After the update
        # stream 4 moves to urgency 0 and drains before stream 0 resumes.
        self.assertEqual(rep["timeline"], [0, 4, 4, 4, 0, 0])


class OutputShapeTest(unittest.TestCase):
    def test_stream_report_is_id_sorted_with_final_values(self):
        rep = run([
            open_event(8, 1, "u=5, i"),
            open_event(0, 1, "u=1"),
        ])
        self.assertEqual([s["stream"] for s in rep["streams"]], [0, 8])
        by_id = {s["stream"]: s for s in rep["streams"]}
        self.assertEqual(by_id[8]["incremental"], True)
        self.assertEqual(by_id[8]["urgency"], 5)
        self.assertEqual(by_id[0]["opened_at"], 0)
        self.assertIsNotNone(by_id[0]["finished_at"])

    def test_update_counters_always_present(self):
        rep = run([open_event(0, 1)])
        self.assertEqual(rep["updates"], {"applied": 0, "buffered": 0, "ignored": 0})


if __name__ == "__main__":
    unittest.main()

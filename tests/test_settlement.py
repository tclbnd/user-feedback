import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOTAL = 1_000_000_000_000
BINARY = os.environ.get("CHANDYSNAP_BIN", "chandysnap")


def full_mesh(n, delay=2):
    lines = ["NODES " + str(n)]
    for src in range(n):
        for dst in range(n):
            if src != dst:
                lines.append("LINK " + str(src) + " " + str(dst) + " " + str(delay))
    return lines


def run(events, binary=None):
    binary = binary or BINARY
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "events.txt"
        path.write_text("\n".join(events) + "\n")
        result = subprocess.run(
            [ROOT / binary, "run", path],
            capture_output=True, text=True, timeout=15,
        )
    assert result.returncode == 0, result.stderr
    assert result.stderr == "", result.stderr
    return json.loads(result.stdout)


def conserved(report, snapshot_index):
    snap = report["snapshots"][snapshot_index]
    held = sum(node["balance"] for node in snap["nodes"])
    in_flight = 0
    for channel in snap["in_transit"]:
        for message in channel["messages"]:
            if message[0] == "XFER":
                in_flight += message[2]
    assert snap["total"] == held + in_flight
    return snap["total"] == TOTAL


def transfer_ordinals(report, snapshot_index):
    seen = []
    snap = report["snapshots"][snapshot_index]
    for channel in snap["in_transit"]:
        for message in channel["messages"]:
            if message[0] == "XFER":
                seen.append(message[1])
    return seen


class LedgerConservationTest(unittest.TestCase):
    def test_single_node_cluster_completes_audit_without_links(self):
        report = run(["NODES 1", "3 INIT_SNAP solo 0"])
        self.assertEqual(report["final_balances"], [TOTAL])
        self.assertEqual(report["snapshots"][0]["in_transit"], [])
        self.assertEqual(report["snapshots"][0]["total"], TOTAL)
        self.assertEqual(report["snapshots"][0]["deadlock"], [])

    def test_rejected_transfer_leaves_total_intact(self):
        events = full_mesh(2)
        events.append("0 XFER 0 1 999999999999")  # exceeds node 0's opening balance
        events.append("1 INIT_SNAP audit 0")
        report = run(events)
        self.assertEqual(report["rejected_transfers"], 1)
        self.assertEqual(sum(report["final_balances"]), TOTAL)
        self.assertTrue(conserved(report, 0))

    def test_in_flight_fund_is_counted_exactly_once(self):
        # The initiator opens its incoming channel cut immediately. A wire
        # already sent to it with a long delay stays undelivered at the cut;
        # FIFO ordering parks the returning marker behind the payment.
        events = full_mesh(2, delay=10)
        events.append("0 XFER 1 0 40 30")  # debited at 0, due back at node 0 at 30
        events.append("1 INIT_SNAP cut 0")
        report = run(events)
        snap = report["snapshots"][0]
        self.assertEqual(snap["in_transit"][0]["messages"], [])
        self.assertEqual(snap["in_transit"][1]["messages"], [["XFER", 1, 40]])
        self.assertTrue(conserved(report, 0))
        # A later cut, after delivery, must never list the settled payment.
        events.append("40 INIT_SNAP settled 0")
        later = run(events)
        self.assertEqual(later["snapshots"][1]["in_transit"][1]["messages"], [])
        self.assertTrue(conserved(later, 1))

    def test_overlapping_audits_keep_independent_exactly_once_sets(self):
        # Four transfers with staggered delays; six audits fan out while mail
        # is still moving. Every cut must balance and list each transfer once.
        events = full_mesh(3, delay=50)
        plan = [(0, 1, 11, 60), (1, 2, 13, 40),
                (2, 0, 17, 80), (0, 2, 19, 20)]
        for src, dst, amount, delay in plan:
            events.append("0 XFER " + str(src) + " " + str(dst) + " "
                          + str(amount) + " " + str(delay))
        for i in range(6):
            events.append(str(1 + i) + " INIT_SNAP round" + str(i) + " " + str(i % 3))
        report = run(events)
        self.assertEqual(len(report["snapshots"]), 6)
        for index in range(6):
            self.assertTrue(conserved(report, index))
            ordinals = transfer_ordinals(report, index)
            self.assertEqual(sorted(ordinals), sorted(set(ordinals)))
        self.assertEqual(sum(report["final_balances"]), TOTAL)

    def test_repeated_verification_of_one_stream_is_deterministic(self):
        events = full_mesh(3, delay=5)
        for i in range(40):
            src, dst = i % 3, (i * 7 + 1) % 3
            if src != dst:
                events.append(str(i) + " XFER " + str(src) + " " + str(dst)
                              + " " + str(1 + i % 97) + " 7")
        events.append("50 INIT_SNAP left 0")
        events.append("51 INIT_SNAP right 2")
        self.assertEqual(run(events), run(events))


class DeadlockCutTest(unittest.TestCase):
    def test_pending_release_clears_dependency_no_ghost_cycle(self):
        events = full_mesh(2, delay=8)
        events += [
            "0 LOCK 0 1 10",     # node 0 holds resource 10 at home 1
            "0 LOCK 1 0 20",     # node 1 holds resource 20 at home 0
            "9 LOCK 0 0 20",     # node 0 queues behind node 1
            "9 LOCK 1 1 10",     # node 1 queues behind node 0 -> live cycle
            "10 INIT_SNAP blocked 1",
            "20 UNLOCK 0 1 10",  # release in transit: node 0 claim gone first
            "21 INIT_SNAP released 1",
        ]
        report = run(events)
        self.assertEqual(report["snapshots"][0]["deadlock"], [0, 1, 0])
        self.assertEqual(report["snapshots"][1]["deadlock"], [])

    def test_lexicographically_smallest_cycle_is_reported(self):
        # Two cycles share node 0: the 2-node loop [0,1,0] must be chosen over
        # the longer loop [0,2,3,0] present in the same cut.
        events = full_mesh(4, delay=4)
        events += [
            # resource 10 homed at 1: 0 holds, 1 waits -> edge 1 -> 0
            "0 LOCK 0 1 10",
            # resource 20 homed at 0: 1 holds, 0 waits -> edge 0 -> 1
            "0 LOCK 1 0 20",
            # resource 30 homed at 3: 2 holds, 3 waits -> edge 3 -> 2
            "2 LOCK 2 3 30",
            # resource 40 homed at 0: 3 holds, 0 waits -> edge 0 -> 3
            "2 LOCK 3 0 40",
            "4 LOCK 1 1 10",
            "4 LOCK 0 0 20",
            "5 LOCK 3 3 30",
            "5 LOCK 0 0 40",
            "10 INIT_SNAP cut 0",
        ]
        report = run(events)
        self.assertEqual(report["snapshots"][0]["deadlock"], [0, 1, 0])

    def test_three_node_cycle_without_two_node_loop(self):
        events = full_mesh(3, delay=4)
        events += [
            "0 LOCK 0 1 10",
            "1 LOCK 1 2 10",
            "2 LOCK 2 0 10",
            "3 LOCK 1 0 10",     # 1 waits on 0
            "3 LOCK 2 1 10",     # 2 waits on 1
            "3 LOCK 0 2 10",     # 0 waits on 2
            "9 INIT_SNAP ring 0",
        ]
        report = run(events)
        self.assertEqual(report["snapshots"][0]["deadlock"], [0, 1, 2, 0])

    def test_normal_handover_never_alerts(self):
        # Queued waiter, then the holder releases before the audit cut.
        events = full_mesh(2, delay=2)
        events += [
            "0 LOCK 0 1 10",
            "1 LOCK 1 1 10",
            "2 UNLOCK 0 1 10",
            "8 INIT_SNAP quiet 0",
        ]
        report = run(events)
        self.assertEqual(report["snapshots"][0]["deadlock"], [])


class InputValidationTest(unittest.TestCase):
    def test_invalid_file_exits_two_without_json(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "bad.txt"
            path.write_text("NODES 2\nLINK 0 1 2\n5 BOGUS 0 1 3\n")
            result = subprocess.run(
                [ROOT / "chandysnap", "run", path],
                capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()

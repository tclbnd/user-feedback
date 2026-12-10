import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("LSEQDOC_BIN", str(ROOT / "lseqdoc"))


class BasicDocTest(unittest.TestCase):
    def test_single_replica_edit(self):
        r = subprocess.run(
            [BIN, "run", str(ROOT / "examples/basic.ops")],
            capture_output=True, text=True, check=True,
        )
        lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
        self.assertIn("TEXT 0 7 heworld", lines)
        self.assertIn("STATE 0 visible=7 tombstones=3 pending=0 vv=13,0", lines)


def run_ops(script):
    fd, path = tempfile.mkstemp(prefix="lseqdoc-", suffix=".ops", dir=str(ROOT))
    os.close(fd)
    try:
        Path(path).write_text(script, encoding="utf-8")
        proc = subprocess.run(
            [BIN, "run", path], capture_output=True, text=True, timeout=20
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"lseqdoc failed rc={proc.returncode}\n{proc.stderr}\n{script}"
            )
        return proc.stdout
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def parse_output(output):
    texts = {}
    states = {}
    compacts = []
    for line in output.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "TEXT":
            replica = int(parts[1])
            length = int(parts[2])
            content = parts[3] if length > 0 else ""
            texts[replica] = (length, content)
        elif parts[0] == "STATE":
            replica = int(parts[1])
            values = {}
            for token in parts[2:]:
                key, value = token.split("=", 1)
                values[key] = value
            values["vv"] = tuple(int(x) for x in values["vv"].split(","))
            states[replica] = values
        elif parts[0] == "COMPACT":
            record = {}
            for token in parts[1:]:
                key, value = token.split("=", 1)
                record[key] = int(value) if key != "replica" else int(value)
            compacts.append(record)
    return texts, states, compacts


class CausalProtocolTest(unittest.TestCase):
    def test_concurrent_chunks_remain_contiguous_and_ordered(self):
        script = """
INIT 2
LOCAL_INS 0 0 AA
LOCAL_INS 1 0 BB
DELIVER_OP 0 1 2
STATE 0
DELIVER_OP 0 1 1
DELIVER_OP 0 1 1
DELIVER_OP 0 1 2
TEXT 0
STATE 0
DELIVER_OP 1 0 2
STATE 1
DELIVER_OP 1 0 1
TEXT 1
STATE 1
"""
        texts, states, _ = parse_output(run_ops(script))
        self.assertEqual(texts[0], (4, "BBAA"))
        self.assertEqual(texts[1], (4, "BBAA"))
        self.assertEqual(states[0]["pending"], "0")
        self.assertEqual(states[1]["pending"], "0")
        self.assertEqual(states[0]["vv"], (2, 2))
        self.assertEqual(states[1]["vv"], (2, 2))

    def test_chained_missing_dependencies_cascade(self):
        pending_script = """
INIT 2
LOCAL_INS 0 0 abc
LOCAL_DEL 0 1 1
DELIVER_OP 1 0 4
DELIVER_OP 1 0 3
DELIVER_OP 1 0 2
STATE 1
"""
        _, pending_states, _ = parse_output(run_ops(pending_script))
        self.assertEqual(pending_states[1]["pending"], "3")
        self.assertEqual(pending_states[1]["vv"], (0, 0))

        script = """
INIT 2
LOCAL_INS 0 0 abc
LOCAL_DEL 0 1 1
DELIVER_OP 1 0 4
DELIVER_OP 1 0 3
DELIVER_OP 1 0 2
DELIVER_OP 1 0 1
STATE 1
TEXT 1
TEXT 0
"""
        texts, states, _ = parse_output(run_ops(script))
        self.assertEqual(texts[1], (2, "ac"))
        self.assertEqual(texts[0], (2, "ac"))
        self.assertEqual(states[1]["tombstones"], "1")
        self.assertEqual(states[1]["pending"], "0")
        self.assertEqual(states[1]["vv"], (4, 0))

    def test_shuffled_sync_seeds_converge_three_replicas(self):
        template = """
INIT 3
LOCAL_INS 0 0 AAAA
LOCAL_INS 1 0 BBBB
LOCAL_INS 2 0 CCCC
LOCAL_DEL 0 1 1
LOCAL_DEL 1 2 2
LOCAL_DEL 2 0 2
SYNC_ALL __SEED__
TEXT 0
TEXT 1
TEXT 2
STATE 0
STATE 1
STATE 2
"""
        expected_vv = (5, 6, 6)
        for seed in (1, 2, 987654321):
            texts, states, _ = parse_output(run_ops(template.replace("__SEED__", str(seed))))
            for replica in range(3):
                self.assertEqual(texts[replica], (7, "CCBBAAA"), seed)
                self.assertEqual(states[replica]["visible"], "7")
                self.assertEqual(states[replica]["tombstones"], "5")
                self.assertEqual(states[replica]["pending"], "0")
                self.assertEqual(states[replica]["vv"], expected_vv)

    def test_compaction_frontier_and_stability(self):
        script = """
INIT 2
LOCAL_INS 0 0 abcdef
LOCAL_DEL 0 1 2
COMPACT 0 6 0
COMPACT 0 7 0
STATE 0
COMPACT 0 7 0
COMPACT 0 8 0
TEXT 0
STATE 0
"""
        _, states, compacts = parse_output(run_ops(script))
        self.assertEqual(
            [c["reclaimed"] for c in compacts], [0, 1, 0, 1]
        )
        self.assertEqual(
            [c["remaining_tombstones"] for c in compacts], [2, 1, 1, 0]
        )
        self.assertEqual(states[0]["tombstones"], "0")
        self.assertEqual(states[0]["visible"], "4")
        self.assertEqual(states[0]["vv"], (8, 0))
        # The final TEXT command appears after the last compact.
        output = run_ops(script)
        self.assertIn("TEXT 0 4 adef", output)

    def test_replica_below_frontier_does_not_reclaim(self):
        script = """
INIT 2
LOCAL_INS 0 0 abcdef
LOCAL_DEL 0 1 2
SYNC_SHUFFLED 0 1 42
COMPACT 1 9 0
STATE 1
COMPACT 1 8 0
STATE 1
TEXT 1
"""
        _, states, compacts = parse_output(run_ops(script))
        self.assertEqual(compacts[0]["reclaimed"], 0)
        self.assertEqual(compacts[0]["remaining_tombstones"], 2)
        self.assertEqual(compacts[1]["reclaimed"], 2)
        self.assertEqual(compacts[1]["remaining_tombstones"], 0)
        self.assertEqual(states[1]["tombstones"], "0")
        self.assertIn("TEXT 1 4 adef", run_ops(script))

    def test_late_insert_after_safe_compaction_keeps_character(self):
        script = """
INIT 2
LOCAL_INS 0 0 P
DELIVER_OP 1 0 1
LOCAL_INS 1 1 C
LOCAL_DEL 0 0 1
COMPACT 0 2 0
TEXT 0
DELIVER_OP 0 1 1
TEXT 0
STATE 0
DELIVER_OP 1 0 2
TEXT 1
STATE 1
COMPACT 1 2 1
TEXT 1
STATE 1
"""
        output = run_ops(script)
        texts, states, compacts = parse_output(output)
        self.assertEqual(compacts[0]["reclaimed"], 1)
        self.assertEqual(texts[0], (1, "C"))
        self.assertEqual(states[0]["vv"], (2, 1))
        self.assertEqual(texts[1], (1, "C"))
        self.assertIn("STATE 1 visible=1 tombstones=1 pending=0 vv=2,1", output)
        self.assertEqual(compacts[1]["reclaimed"], 1)
        self.assertEqual(states[1]["tombstones"], "0")
        self.assertEqual(states[1]["vv"], (2, 1))


if __name__ == "__main__":
    unittest.main()

import unittest

from test_basic import replay


class SanitizerTest(unittest.TestCase):
    def test_long_chain_and_replay(self):
        count = 2048
        lines = ["REPLICAS 2", "INSERT 1 ROOT 00"]
        lines.extend(f"INSERT 1 1:{i} ff" for i in range(1, count))
        lines.extend(["DELETE 1 1:1", "SYNC_ANTI_ENTROPY 1 2",
                      "BROADCAST 1 1:1", "DELIVER 2 1:1", "GC_TOMBSTONES",
                      "STATE 1", "STATE 2"])
        a, b = replay("\n".join(lines), "crdtsync_asan")[-2:]
        self.assertEqual(a["text_hex"], "ff" * (count - 1))
        self.assertEqual(a["digest"], b["digest"])

    def test_controlled_bytes_and_membership(self):
        rows = replay("""REPLICAS 16
INSERT 16 ROOT 0A
INSERT 16 16:1 ff
ADD 16 item
BROADCAST 16 16:1
DELIVER 1 16:1
LINK 16 1 DOWN
SYNC_ANTI_ENTROPY 1 16
LINK 16 1 UP
SYNC_ANTI_ENTROPY 1 16
STATE 1
STATE 16
""", "crdtsync_asan")
        self.assertTrue(next(row for row in rows if row["op"] == "sync")["blocked"])
        self.assertEqual(rows[-1]["text_hex"], "0aff")
        self.assertEqual(rows[-1]["digest"], rows[-2]["digest"])

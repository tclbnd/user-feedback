import unittest
from hnswidx import HNSWIndex


class BasicHNSWTests(unittest.TestCase):
    def test_insert_and_nearest(self):
        idx = HNSWIndex(2, "l2", 2, 4, select_mode="simple")
        idx.insert("a", [0.0, 0.0], 0)
        idx.insert("b", [3.0, 4.0], 0)
        r = idx.search([0.1, 0.1], 1, 4)
        self.assertTrue(r["ok"])
        self.assertEqual(r["hits"][0]["node_id"], "a")

    def test_dim_mismatch_and_dup(self):
        idx = HNSWIndex(2, "l2", 2, 4)
        self.assertEqual(idx.insert("a", [1.0], 0)["error_code"], "DIM_MISMATCH")
        idx.insert("a", [1.0, 2.0], 0)
        self.assertEqual(idx.insert("a", [1.0, 2.0], 0)["error_code"], "NODE_EXISTS")


if __name__ == "__main__":
    unittest.main()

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


class LayeredGraphTests(unittest.TestCase):
    def test_nodes_only_appear_on_their_layers(self):
        idx = HNSWIndex(2, "l2", 2, 8)
        idx.insert("hi", [0.0, 0.0], 2)
        idx.insert("lo", [1.0, 0.0], 0)
        snap = idx.inspect()
        self.assertEqual(set(snap["layers"]["0"]), {"hi", "lo"})
        self.assertEqual(set(snap["layers"]["1"]), {"hi"})
        self.assertEqual(set(snap["layers"]["2"]), {"hi"})
        self.assertEqual(snap["max_level"], 2)
        self.assertEqual(snap["entry_point"], "hi")

    def test_entry_point_moves_to_taller_node(self):
        idx = HNSWIndex(2, "l2", 2, 8)
        idx.insert("a", [0.0, 0.0], 0)
        idx.insert("b", [1.0, 0.0], 3)
        snap = idx.inspect()
        self.assertEqual(snap["entry_point"], "b")
        self.assertEqual(snap["max_level"], 3)

    def test_layer_zero_degree_limit_is_double_m(self):
        idx = HNSWIndex(1, "l2", 2, 16, select_mode="simple")
        for i in range(12):
            idx.insert("n%02d" % i, [float(i)], 0)
        snap = idx.inspect()
        for node, nbrs in snap["layers"]["0"].items():
            self.assertLessEqual(len(nbrs), 2 * idx.m, node)

    def test_upper_layer_degree_limit_is_m(self):
        idx = HNSWIndex(1, "l2", 2, 16, select_mode="simple")
        for i in range(12):
            idx.insert("n%02d" % i, [float(i)], 1)
        snap = idx.inspect()
        for node, nbrs in snap["layers"]["1"].items():
            self.assertLessEqual(len(nbrs), idx.m, node)

    def test_edges_are_bidirectional(self):
        idx = HNSWIndex(2, "l2", 3, 10)
        for i in range(10):
            idx.insert("n%d" % i, [float(i), float(i % 3)], i % 3)
        snap = idx.inspect()
        for level, adj in snap["layers"].items():
            for node, nbrs in adj.items():
                for nb in nbrs:
                    self.assertIn(node, adj[nb], (level, node, nb))

    def test_high_level_node_links_across_layers(self):
        idx = HNSWIndex(1, "l2", 2, 8)
        idx.insert("base", [0.0], 0)
        idx.insert("tall", [1.0], 2)
        snap = idx.inspect()
        # "tall" is the entry point and must live on layers 0, 1 and 2.
        self.assertIn("tall", snap["layers"]["2"])


class HeuristicSelectionTests(unittest.TestCase):
    def test_heuristic_prunes_collinear_candidate(self):
        # SELECT-NEIGHBORS-HEURISTIC: a candidate lying in the same direction
        # as an already chosen neighbour is pruned.  With keep_pruned=False
        # the collinear "far" point must not be selected.
        idx = HNSWIndex(2, "l2", 2, 10, select_mode="heuristic",
                        keep_pruned=False)
        idx.vectors["o"] = [0.0, 0.0]
        idx.vectors["near"] = [1.0, 0.0]
        idx.vectors["far"] = [2.0, 0.0]
        selected = idx._select_neighbors("o", [(1.0, "near"), (2.0, "far")], 2)
        self.assertEqual(selected, ["near"])

    def test_heuristic_keeps_diverse_candidate(self):
        # A candidate in a distinct direction survives heuristic pruning.
        idx = HNSWIndex(2, "l2", 2, 10, select_mode="heuristic",
                        keep_pruned=False)
        idx.vectors["o"] = [0.0, 0.0]
        idx.vectors["near"] = [1.0, 0.0]
        idx.vectors["side"] = [0.0, 1.0]
        selected = idx._select_neighbors("o", [(1.0, "near"), (1.0, "side")], 2)
        self.assertEqual(set(selected), {"near", "side"})

    def test_keep_pruned_backfills_pruned_candidates(self):
        idx = HNSWIndex(2, "l2", 2, 10, select_mode="heuristic",
                        keep_pruned=True)
        idx.vectors["o"] = [0.0, 0.0]
        idx.vectors["near"] = [1.0, 0.0]
        idx.vectors["far"] = [2.0, 0.0]
        selected = idx._select_neighbors("o", [(1.0, "near"), (2.0, "far")], 2)
        self.assertEqual(selected, ["near", "far"])

    def test_simple_mode_picks_nearest(self):
        idx = HNSWIndex(2, "l2", 2, 10, select_mode="simple")
        idx.vectors["o"] = [0.0, 0.0]
        idx.vectors["a"] = [1.0, 0.0]
        idx.vectors["b"] = [5.0, 0.0]
        selected = idx._select_neighbors("o", [(1.0, "a"), (5.0, "b")], 1)
        self.assertEqual(selected, ["a"])


class SoftDeleteTests(unittest.TestCase):
    def test_delete_preserves_graph_edges(self):
        idx = HNSWIndex(2, "l2", 2, 8)
        idx.insert("a", [0.0, 0.0], 0)
        idx.insert("b", [1.0, 0.0], 0)
        idx.delete("a")
        snap = idx.inspect()
        # Tombstone keeps its edges so it can still be traversed.
        self.assertEqual(snap["layers"]["0"]["a"], ["b"])
        self.assertIn("a", snap["layers"]["0"]["b"])
        self.assertEqual(snap["deleted_count"], 1)
        self.assertEqual(snap["active_count"], 1)

    def test_search_skips_deleted_nodes(self):
        idx = HNSWIndex(2, "l2", 2, 8)
        idx.insert("a", [0.0, 0.0], 0)
        idx.insert("b", [1.0, 0.0], 0)
        idx.insert("c", [2.0, 0.0], 0)
        idx.delete("a")
        r = idx.search([0.0, 0.0], 2, 8)
        ids = [h["node_id"] for h in r["hits"]]
        self.assertNotIn("a", ids)
        self.assertEqual(ids, ["b", "c"])

    def test_delete_entry_point_still_searchable(self):
        idx = HNSWIndex(1, "l2", 2, 8)
        idx.insert("base", [0.0], 0)
        idx.insert("entry", [1.0], 2)
        idx.insert("other", [2.0], 0)
        idx.delete("entry")
        r = idx.search([0.5], 2, 8)
        self.assertTrue(r["ok"])
        ids = [h["node_id"] for h in r["hits"]]
        self.assertNotIn("entry", ids)
        self.assertEqual(sorted(ids), ["base", "other"])

    def test_delete_bridge_node_keeps_component_reachable(self):
        # Build a chain a - b - c where b is the only bridge.
        idx = HNSWIndex(1, "l2", 1, 4)
        idx.insert("a", [0.0], 0)
        idx.insert("b", [1.0], 0)
        idx.insert("c", [2.0], 0)
        idx.delete("b")
        snap = idx.inspect()
        # b's edges survive, so a can still reach c through the tombstone.
        self.assertIn("b", snap["layers"]["0"]["a"])
        self.assertIn("b", snap["layers"]["0"]["c"])
        r = idx.search([2.0], 2, 8)
        ids = [h["node_id"] for h in r["hits"]]
        self.assertIn("c", ids)

    def test_delete_unknown_and_twice(self):
        idx = HNSWIndex(2, "l2", 2, 4)
        idx.insert("a", [0.0, 0.0], 0)
        self.assertFalse(idx.delete("missing")["deleted"])
        self.assertTrue(idx.delete("a")["deleted"])
        self.assertFalse(idx.delete("a")["deleted"])
        self.assertEqual(idx.inspect()["deleted_count"], 1)


class SearchEdgeCaseTests(unittest.TestCase):
    def test_empty_index_returns_empty_hits(self):
        idx = HNSWIndex(2, "l2", 2, 4)
        r = idx.search([0.0, 0.0], 3, 5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["hits"], [])

    def test_k_larger_than_available(self):
        idx = HNSWIndex(2, "l2", 2, 4)
        idx.insert("a", [0.0, 0.0], 0)
        idx.insert("b", [1.0, 0.0], 0)
        r = idx.search([0.0, 0.0], 10, 4)
        self.assertEqual(len(r["hits"]), 2)

    def test_search_dim_mismatch(self):
        idx = HNSWIndex(2, "l2", 2, 4)
        r = idx.search([0.0], 1, 4)
        self.assertEqual(r["error_code"], "DIM_MISMATCH")
        self.assertIsNone(r["hits"])

    def test_distance_tie_broken_by_node_id(self):
        idx = HNSWIndex(2, "l2", 2, 8, select_mode="simple")
        idx.insert("zz", [1.0, 0.0], 0)
        idx.insert("aa", [-1.0, 0.0], 0)
        r = idx.search([0.0, 0.0], 2, 8)
        ids = [h["node_id"] for h in r["hits"]]
        self.assertEqual(ids, ["aa", "zz"])

    def test_cosine_distance(self):
        idx = HNSWIndex(2, "cosine", 2, 8)
        idx.insert("x", [1.0, 0.0], 0)
        idx.insert("y", [0.0, 1.0], 0)
        r = idx.search([1.0, 0.0], 1, 8)
        self.assertEqual(r["hits"][0]["node_id"], "x")
        self.assertAlmostEqual(r["hits"][0]["distance"], 0.0)

    def test_cosine_zero_vector_distance(self):
        idx = HNSWIndex(2, "cosine", 2, 8)
        idx.insert("z", [0.0, 0.0], 0)
        r = idx.search([0.0, 0.0], 1, 8)
        self.assertAlmostEqual(r["hits"][0]["distance"], 1.0)


if __name__ == "__main__":
    unittest.main()

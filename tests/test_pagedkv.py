import unittest

from pagedkv import PagedKVManager, run_scenario


def _ops(*items):
    return list(items)


def _op(name, **kw):
    payload = {"op": name}
    payload.update(kw)
    return payload


class BasicPagedKVTests(unittest.TestCase):
    def test_allocate_append_free(self):
        ops = [
            {"op": "allocate", "seq_id": "s1", "tokens": [1, 2, 3]},
            {"op": "append", "seq_id": "s1", "token": 4},
            {"op": "free", "seq_id": "s1"},
            {"op": "inspect"},
        ]
        res = run_scenario(4, 2, False, ops)
        self.assertEqual(res[0]["block_table"], [0, 1])
        self.assertEqual(res[3]["free_blocks"], [0, 1, 2, 3])

    def test_duplicate_seq_rejected(self):
        ops = [
            {"op": "allocate", "seq_id": "s1", "tokens": [1]},
            {"op": "allocate", "seq_id": "s1", "tokens": [2]},
        ]
        res = run_scenario(2, 2, False, ops)
        self.assertFalse(res[1]["ok"])
        self.assertEqual(res[1]["error_code"], "SEQ_EXISTS")

    def test_smallest_free_block_preferred(self):
        mgr = PagedKVManager(4, 2)
        r1 = mgr.allocate("a", [1, 2, 3])
        mgr.free("a")
        r2 = mgr.allocate("b", [9])
        self.assertEqual(r1["block_table"], [0, 1])
        self.assertEqual(r2["block_table"], [0])  # smallest free id reused


class CopyOnWriteTests(unittest.TestCase):
    def test_cow_isolates_sibling_partial_tail(self):
        ops = _ops(
            _op("allocate", seq_id="s1", tokens=[1, 2, 3]),
            _op("fork", src_seq_id="s1", dst_seq_id="s2"),
            _op("append", seq_id="s2", token=4),
            _op("inspect"),
        )
        res = run_scenario(4, 2, False, ops)
        self.assertTrue(res[2]["cow_triggered"])
        self.assertEqual(res[2]["block_table"], [0, 2])
        insp = res[3]
        # Source sequence is untouched; sibling's tail lives in a new block.
        self.assertEqual(insp["active_seqs"]["s1"]["tokens"], [1, 2, 3])
        self.assertEqual(insp["active_seqs"]["s2"]["tokens"], [1, 2, 3, 4])
        self.assertEqual(insp["active_seqs"]["s1"]["block_table"], [0, 1])
        self.assertEqual(insp["ref_counts"], {"0": 2, "1": 1, "2": 1})

    def test_cow_does_not_fire_on_exclusive_block(self):
        ops = _ops(
            _op("allocate", seq_id="s1", tokens=[1, 2, 3]),
            _op("append", seq_id="s1", token=4),
        )
        res = run_scenario(4, 2, False, ops)
        self.assertFalse(res[1]["cow_triggered"])
        self.assertEqual(res[1]["block_table"], [0, 1])

    def test_cow_oom_rolls_back_without_leak(self):
        # 3 blocks: s1 uses [0, 1], fork shares them; block 2 is the only
        # free block and gets pinned by s3, so the CoW allocation must fail.
        mgr = PagedKVManager(3, 2)
        mgr.allocate("s1", [1, 2, 3])
        mgr.fork("s1", "s2")
        mgr.allocate("s3", [9])  # pins block 2
        before = mgr._snapshot()
        res = mgr.append("s2", 4)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "OUT_OF_MEMORY")
        # Nothing was mutated: no leaked block, no dropped reference.
        self.assertEqual(mgr.free_blocks, before["free_blocks"])
        self.assertEqual(mgr.ref_counts, before["ref_counts"])
        self.assertEqual(mgr.active["s2"]["block_table"], [0, 1])
        self.assertEqual(mgr.active["s2"]["tokens"], [1, 2, 3])

    def test_fork_validation_codes(self):
        mgr = PagedKVManager(2, 2)
        mgr.allocate("s1", [1])
        unk = mgr.fork("nope", "x")
        self.assertEqual(unk["error_code"], "UNKNOWN_SEQ")
        dup = mgr.fork("s1", "s1")
        self.assertEqual(dup["error_code"], "SEQ_EXISTS")
        mgr.swap_out("s1")
        not_active = mgr.fork("s1", "x")
        self.assertEqual(not_active["error_code"], "SEQ_NOT_ACTIVE")

    def test_append_state_validation(self):
        mgr = PagedKVManager(2, 2)
        mgr.allocate("s1", [1])
        mgr.swap_out("s1")
        self.assertEqual(mgr.append("s1", 2)["error_code"], "SEQ_NOT_ACTIVE")
        self.assertEqual(mgr.append("nope", 2)["error_code"], "UNKNOWN_SEQ")
        self.assertEqual(mgr.swap_out("nope")["error_code"], "UNKNOWN_SEQ")
        self.assertEqual(mgr.swap_in("nope")["error_code"], "UNKNOWN_SEQ")
        self.assertEqual(mgr.swap_in("s1")["error_code"], None)
        self.assertEqual(mgr.swap_in("s1")["error_code"], "SEQ_NOT_SWAPPED")


class PrefixCachingTests(unittest.TestCase):
    def test_full_block_sharing_and_lru_parking(self):
        mgr = PagedKVManager(4, 2, enable_prefix_caching=True)
        r1 = mgr.allocate("a", [1, 2, 3, 4, 5])
        self.assertEqual(r1["block_table"], [0, 1, 2])
        mgr.free("a")
        insp = mgr.inspect()
        # Full blocks 0,1 become evictable in release order; partial block 2
        # goes straight back to the free pool.
        self.assertEqual(insp["evictable_cache_lru"], [0, 1])
        self.assertEqual(insp["free_blocks"], [2, 3])

        r2 = mgr.allocate("b", [1, 2, 3, 4])
        self.assertEqual(r2["cache_hits"], 2)
        self.assertEqual(r2["block_table"], [0, 1])
        insp2 = mgr.inspect()
        self.assertEqual(insp2["evictable_cache_lru"], [])  # reactivated
        self.assertEqual(insp2["ref_counts"], {"0": 1, "1": 1})

    def test_cache_miss_stops_further_prefix_matching(self):
        mgr = PagedKVManager(6, 2, enable_prefix_caching=True)
        mgr.allocate("a", [1, 2, 3, 4])
        mgr.free("a")
        # First full block hits; second block diverges -> fresh block, and
        # matching stops even though a later identical block is cached.
        r = mgr.allocate("b", [1, 2, 9, 9, 3, 4])
        self.assertEqual(r["cache_hits"], 1)
        self.assertEqual(r["block_table"], [0, 2, 3])

    def test_lru_eviction_order_and_mapping_cleanup(self):
        mgr = PagedKVManager(5, 2, enable_prefix_caching=True)
        mgr.allocate("a", [1, 2])  # block 0
        mgr.allocate("b", [3, 4])  # block 1
        mgr.allocate("c", [5, 6])  # block 2
        mgr.allocate("d", [7, 8])  # block 3; block 4 stays free
        mgr.free("b")  # LRU [1]
        mgr.free("a")  # LRU [1, 0]
        r = mgr.allocate("e", [9, 9, 9, 9, 9, 9])
        # Three blocks needed: the free pool is drained first (smallest id),
        # then the oldest LRU entries are evicted in LRU order.
        self.assertEqual(r["ok"], True)
        self.assertEqual(r["evicted_blocks"], [1, 0])
        self.assertEqual(r["block_table"], [4, 1, 0])
        insp = mgr.inspect()
        # All five physical blocks are now referenced; no stale LRU entries.
        self.assertEqual(insp["free_blocks"], [])
        self.assertEqual(insp["evictable_cache_lru"], [])
        self.assertEqual(
            set(insp["ref_counts"]), {"0", "1", "2", "3", "4"}
        )
        # Evicted blocks were wiped then refilled with the new content.
        self.assertEqual(mgr.block_tokens[1], [9, 9])
        self.assertEqual(mgr.block_tokens[0], [9, 9])
        # Every cache entry is consistent with its block's current contents;
        # c (block 2) and d (block 3) entries survived the evictions.
        for key, bid in mgr.cache.items():
            self.assertEqual(tuple(mgr.block_tokens[bid]), key[1])
        self.assertIn(2, mgr.cache.values())
        self.assertIn(3, mgr.cache.values())

    def test_allocate_oom_atomic_rollback(self):
        mgr = PagedKVManager(3, 2, enable_prefix_caching=True)
        mgr.allocate("a", [1, 2, 3, 4])  # blocks 0,1 cached full
        mgr.allocate("b", [5])           # block 2
        before = mgr._snapshot()
        r = mgr.allocate("c", [9, 9, 9, 9])  # needs 2 blocks, none available
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "OUT_OF_MEMORY")
        self.assertEqual(mgr.free_blocks, before["free_blocks"])
        self.assertEqual(mgr.ref_counts, before["ref_counts"])
        self.assertEqual(mgr.cache, before["cache"])
        self.assertNotIn("c", mgr.active)
        # A later feasible allocation still works after the failed attempt.
        mgr.free("b")
        ok = mgr.allocate("c", [9])
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["block_table"], [2])

    def test_caching_disabled_never_parks_or_hits(self):
        mgr = PagedKVManager(3, 2, enable_prefix_caching=False)
        mgr.allocate("a", [1, 2, 3, 4])
        mgr.free("a")
        insp = mgr.inspect()
        self.assertEqual(insp["evictable_cache_lru"], [])
        self.assertEqual(insp["free_blocks"], [0, 1, 2])
        r = mgr.allocate("b", [1, 2])
        self.assertEqual(r["cache_hits"], 0)
        self.assertEqual(r["block_table"], [0])

    def test_append_completes_full_block_and_registers_cache(self):
        mgr = PagedKVManager(3, 2, enable_prefix_caching=True)
        mgr.allocate("a", [1])
        mgr.append("a", 2)  # fills block 0 -> registered
        mgr.free("a")
        r = mgr.allocate("b", [1, 2])
        self.assertEqual(r["cache_hits"], 1)
        self.assertEqual(r["block_table"], [0])


class SwapTests(unittest.TestCase):
    def test_swap_out_in_roundtrip_with_cache_hits(self):
        mgr = PagedKVManager(4, 2, enable_prefix_caching=True)
        mgr.allocate("s1", [1, 2, 3, 4, 5])  # blocks 0,1 full, 2 partial
        out = mgr.swap_out("s1")
        self.assertTrue(out["ok"])
        self.assertEqual(mgr.swapped, {"s1": {"tokens": [1, 2, 3, 4, 5]}})
        insp = mgr.inspect()
        self.assertEqual(insp["swapped_seqs"], ["s1"])
        self.assertEqual(insp["evictable_cache_lru"], [0, 1])
        self.assertEqual(insp["free_blocks"], [2, 3])
        back = mgr.swap_in("s1")
        self.assertTrue(back["ok"])
        self.assertEqual(back["cache_hits"], 2)
        self.assertEqual(back["block_table"], [0, 1, 2])
        self.assertEqual(mgr.inspect()["swapped_seqs"], [])
        self.assertEqual(mgr.active["s1"]["tokens"], [1, 2, 3, 4, 5])

    def test_swap_in_oom_keeps_sequence_swapped_and_state_intact(self):
        mgr = PagedKVManager(3, 2, enable_prefix_caching=True)
        mgr.allocate("s1", [1, 2, 3])  # 0 full, 1 partial
        mgr.swap_out("s1")            # block 1 freed, block 0 cached
        mgr.allocate("hog", [9, 9, 9, 9, 9])  # blocks 1,2 (0 reused) -> full
        before = mgr._snapshot()
        r = mgr.swap_in("s1")  # needs 2 blocks; none free / evictable
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "OUT_OF_MEMORY")
        self.assertIn("s1", mgr.swapped)
        self.assertEqual(mgr.free_blocks, before["free_blocks"])
        self.assertEqual(mgr.ref_counts, before["ref_counts"])

    def test_free_swapped_sequence(self):
        mgr = PagedKVManager(2, 2)
        mgr.allocate("s1", [1, 2])
        mgr.swap_out("s1")
        r = mgr.free("s1")
        self.assertTrue(r["ok"])
        self.assertEqual(mgr.swapped, {})
        self.assertEqual(mgr.free("s1")["error_code"], "UNKNOWN_SEQ")


class BoundaryTests(unittest.TestCase):
    def test_empty_token_allocation(self):
        mgr = PagedKVManager(2, 2, enable_prefix_caching=True)
        r = mgr.allocate("s1", [])
        self.assertTrue(r["ok"])
        self.assertEqual(r["block_table"], [])
        insp = mgr.inspect()
        self.assertEqual(insp["active_seqs"]["s1"]["tokens"], [])
        self.assertEqual(insp["free_blocks"], [0, 1])
        # First append to an empty sequence allocates a fresh block.
        ap = mgr.append("s1", 7)
        self.assertEqual(ap["block_table"], [0])

    def test_three_way_fork_cow_releases_one_reference_only(self):
        mgr = PagedKVManager(5, 2)
        mgr.allocate("s1", [1, 2, 3])  # blocks 0 (shared full), 1 (partial)
        mgr.fork("s1", "s2")
        mgr.fork("s1", "s3")  # tail block 1 now has ref_count 3
        r = mgr.append("s2", 4)  # CoW: block 1 -> block 2
        self.assertTrue(r["cow_triggered"])
        insp = mgr.inspect()
        self.assertEqual(insp["ref_counts"]["1"], 2)  # still shared by s1,s3
        self.assertEqual(insp["ref_counts"]["2"], 1)  # s2 private copy
        self.assertEqual(insp["active_seqs"]["s1"]["tokens"], [1, 2, 3])
        self.assertEqual(insp["active_seqs"]["s3"]["tokens"], [1, 2, 3])
        self.assertEqual(insp["active_seqs"]["s2"]["tokens"], [1, 2, 3, 4])

    def test_distinct_prefixes_with_same_full_block_content(self):
        # Same token block under different parent chains must not be shared.
        mgr = PagedKVManager(6, 2, enable_prefix_caching=True)
        mgr.allocate("a", [1, 2, 9, 9])  # blocks 0:[1,2], 1:[9,9]
        mgr.free("a")
        r = mgr.allocate("b", [3, 4, 9, 9])  # different first block
        self.assertEqual(r["cache_hits"], 0)
        self.assertEqual(r["block_table"], [2, 3])

    def test_swap_roundtrip_preserves_exact_token_stream(self):
        mgr = PagedKVManager(4, 3, enable_prefix_caching=True)
        tokens = [1, 2, 3, 4, 5, 6, 7]
        mgr.allocate("s1", tokens)
        mgr.swap_out("s1")
        back = mgr.swap_in("s1")
        self.assertTrue(back["ok"])
        self.assertEqual(mgr.active["s1"]["tokens"], tokens)
        self.assertEqual(
            mgr.inspect()["active_seqs"]["s1"]["tokens"], tokens
        )


if __name__ == "__main__":
    unittest.main()

"""Baseline paged KV block allocator without CoW, prefix caching, or atomic rollback."""


class PagedKVManager:
    def __init__(self, num_blocks, block_size, enable_prefix_caching=False):
        self.num_blocks = num_blocks
        self.block_size = block_size
        self.enable_prefix_caching = enable_prefix_caching
        self.free_blocks = list(range(num_blocks))
        self.block_tokens = {i: [] for i in range(num_blocks)}
        self.ref_counts = {i: 0 for i in range(num_blocks)}
        self.active = {}
        self.swapped = {}

    def _alloc_one(self):
        if not self.free_blocks:
            return None
        self.free_blocks.sort()
        bid = self.free_blocks.pop(0)
        self.ref_counts[bid] = 1
        self.block_tokens[bid] = []
        return bid

    def allocate(self, seq_id, tokens):
        if seq_id in self.active or seq_id in self.swapped:
            return {"op": "allocate", "ok": False, "error_code": "SEQ_EXISTS", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
        bt = []
        for i in range(0, len(tokens), self.block_size):
            bid = self._alloc_one()
            if bid is None:
                return {"op": "allocate", "ok": False, "error_code": "OUT_OF_MEMORY", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
            self.block_tokens[bid] = list(tokens[i : i + self.block_size])
            bt.append(bid)
        self.active[seq_id] = {"block_table": bt, "num_tokens": len(tokens)}
        return {"op": "allocate", "ok": True, "error_code": None, "seq_id": seq_id, "block_table": list(bt), "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def append(self, seq_id, token):
        if seq_id not in self.active:
            code = "SEQ_NOT_ACTIVE" if seq_id in self.swapped else "UNKNOWN_SEQ"
            return {"op": "append", "ok": False, "error_code": code, "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
        rec = self.active[seq_id]
        if rec["num_tokens"] % self.block_size == 0:
            bid = self._alloc_one()
            if bid is None:
                return {"op": "append", "ok": False, "error_code": "OUT_OF_MEMORY", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
            self.block_tokens[bid] = [token]
            rec["block_table"].append(bid)
        else:
            last = rec["block_table"][-1]
            self.block_tokens[last].append(token)
        rec["num_tokens"] += 1
        return {"op": "append", "ok": True, "error_code": None, "seq_id": seq_id, "block_table": list(rec["block_table"]), "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def fork(self, src_id, dst_id):
        if src_id not in self.active:
            code = "SEQ_NOT_ACTIVE" if src_id in self.swapped else "UNKNOWN_SEQ"
            return {"op": "fork", "ok": False, "error_code": code, "seq_id": dst_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
        if dst_id in self.active or dst_id in self.swapped:
            return {"op": "fork", "ok": False, "error_code": "SEQ_EXISTS", "seq_id": dst_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
        src = self.active[src_id]
        for bid in src["block_table"]:
            self.ref_counts[bid] += 1
        self.active[dst_id] = {"block_table": list(src["block_table"]), "num_tokens": src["num_tokens"]}
        return {"op": "fork", "ok": True, "error_code": None, "seq_id": dst_id, "block_table": list(src["block_table"]), "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def free(self, seq_id):
        if seq_id not in self.active:
            return {"op": "free", "ok": False, "error_code": "UNKNOWN_SEQ", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}
        rec = self.active.pop(seq_id)
        for bid in rec["block_table"]:
            self.ref_counts[bid] -= 1
            if self.ref_counts[bid] == 0:
                self.block_tokens[bid] = []
                self.free_blocks.append(bid)
        self.free_blocks.sort()
        return {"op": "free", "ok": True, "error_code": None, "seq_id": seq_id, "block_table": [], "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def swap_out(self, seq_id):
        return {"op": "swap_out", "ok": False, "error_code": "NOT_IMPLEMENTED", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def swap_in(self, seq_id):
        return {"op": "swap_in", "ok": False, "error_code": "NOT_IMPLEMENTED", "seq_id": seq_id, "block_table": None, "cow_triggered": False, "cache_hits": 0, "evicted_blocks": []}

    def inspect(self):
        seqs = {}
        for sid in sorted(self.active):
            rec = self.active[sid]
            toks = []
            for bid in rec["block_table"]:
                toks.extend(self.block_tokens[bid])
            seqs[sid] = {"block_table": list(rec["block_table"]), "tokens": toks[: rec["num_tokens"]]}
        return {
            "op": "inspect",
            "ok": True,
            "error_code": None,
            "free_blocks": sorted(self.free_blocks),
            "evictable_cache_lru": [],
            "ref_counts": {str(b): c for b, c in sorted(self.ref_counts.items()) if c > 0},
            "active_seqs": seqs,
            "swapped_seqs": sorted(self.swapped),
        }


def run_scenario(num_blocks, block_size, enable_prefix_caching, operations):
    mgr = PagedKVManager(num_blocks, block_size, enable_prefix_caching=enable_prefix_caching)
    out = []
    for item in operations:
        op = item["op"]
        if op == "allocate":
            out.append(mgr.allocate(item["seq_id"], item["tokens"]))
        elif op == "append":
            out.append(mgr.append(item["seq_id"], item["token"]))
        elif op == "fork":
            out.append(mgr.fork(item["src_seq_id"], item["dst_seq_id"]))
        elif op == "free":
            out.append(mgr.free(item["seq_id"]))
        elif op == "swap_out":
            out.append(mgr.swap_out(item["seq_id"]))
        elif op == "swap_in":
            out.append(mgr.swap_in(item["seq_id"]))
        elif op == "inspect":
            out.append(mgr.inspect())
    return out

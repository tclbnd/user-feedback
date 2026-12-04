"""Paged KV-Cache physical block manager.

Implements:
  * physical block allocation (smallest free id first) with LRU eviction of
    ref-count-zero cached full blocks when prefix caching is enabled;
  * prefix-chain-hash based sharing of full blocks;
  * Copy-on-Write (CoW) write isolation for ``fork`` / ``append``;
  * preemption swap-out / swap-in;
  * atomic rollback (OUT_OF_MEMORY never mutates manager state).
"""

import copy


def _hash_key(key):
    """Deterministic hash of a prefix-chain key (parent_hash, token tuple)."""
    parent_hash, tokens = key
    h = 0
    if parent_hash is not None:
        h ^= (parent_hash + 0x9E3779B1) & 0xFFFFFFFF
    for t in tokens:
        h = (h * 1000003) ^ (t & 0xFFFFFFFF)
        h &= 0xFFFFFFFF
    h ^= (len(tokens) * 0x85EBCA77) & 0xFFFFFFFF
    return h & 0xFFFFFFFF


class PagedKVManager:
    def __init__(self, num_blocks, block_size, enable_prefix_caching=False):
        self.num_blocks = num_blocks
        self.block_size = block_size
        self.enable_prefix_caching = enable_prefix_caching
        # Free physical blocks (kept sorted; smallest id is allocated first).
        self.free_blocks = list(range(num_blocks))
        # Token payload currently stored in each physical block.
        self.block_tokens = {i: [] for i in range(num_blocks)}
        self.ref_counts = {i: 0 for i in range(num_blocks)}
        # block id -> chain hash; only set for full blocks written as part of
        # a contiguous prefix chain (needed to build parent hashes).
        self.block_hashes = {}
        # cache key (parent_hash, tuple(tokens)) -> owning physical block id.
        self.cache = {}
        # LRU queue (oldest first) of ref-count-zero, still-cached full blocks.
        self.lru = []
        # active seq id -> {"block_table", "num_tokens", "tokens"}
        self.active = {}
        # swapped seq id -> {"tokens": [...]}
        self.swapped = {}

    # ------------------------------------------------------------------ #
    # State snapshot / restore for atomic rollback
    # ------------------------------------------------------------------ #
    def _snapshot(self):
        return {
            "free_blocks": list(self.free_blocks),
            "block_tokens": copy.deepcopy(self.block_tokens),
            "ref_counts": dict(self.ref_counts),
            "block_hashes": dict(self.block_hashes),
            "cache": dict(self.cache),
            "lru": list(self.lru),
            "active": copy.deepcopy(self.active),
            "swapped": copy.deepcopy(self.swapped),
        }

    def _restore(self, snap):
        self.free_blocks = list(snap["free_blocks"])
        self.block_tokens = copy.deepcopy(snap["block_tokens"])
        self.ref_counts = dict(snap["ref_counts"])
        self.block_hashes = dict(snap["block_hashes"])
        self.cache = dict(snap["cache"])
        self.lru = list(snap["lru"])
        self.active = copy.deepcopy(snap["active"])
        self.swapped = copy.deepcopy(snap["swapped"])

    # ------------------------------------------------------------------ #
    # Internal block-level helpers
    # ------------------------------------------------------------------ #
    def _remove_from_lru(self, bid):
        try:
            self.lru.remove(bid)
        except ValueError:
            pass

    def _acquire_block(self, evicted):
        """Acquire one physical block, evicting an LRU block if necessary.

        Returns the block id, or ``None`` when no block can be made
        available. Evicted block ids are appended to ``evicted``.
        """
        if self.free_blocks:
            self.free_blocks.sort()
            bid = self.free_blocks.pop(0)
            self.ref_counts[bid] = 1
            self.block_tokens[bid] = []
            return bid

        if self.enable_prefix_caching and self.lru:
            bid = self.lru.pop(0)  # LRU: least recently accessed first
            evicted.append(bid)
            key = next(k for k, v in self.cache.items() if v == bid)
            del self.cache[key]
            self.block_hashes.pop(bid, None)
            self.block_tokens[bid] = []
            self.ref_counts[bid] = 1
            return bid

        return None

    def _release_block(self, bid):
        """Drop one reference on a block; recycle it or park it in the LRU pool."""
        self.ref_counts[bid] -= 1
        if self.ref_counts[bid] == 0:
            if self.enable_prefix_caching and any(
                v == bid for v in self.cache.values()
            ):
                # Still a registered full-block cache entry: keep the contents
                # and make the block evictable at the LRU tail.
                self._remove_from_lru(bid)
                self.lru.append(bid)
            else:
                self.block_hashes.pop(bid, None)
                self.block_tokens[bid] = []
                self.free_blocks.append(bid)
                self.free_blocks.sort()

    def _register_full_block(self, bid, parent_hash):
        """Register a freshly written full block in the prefix cache."""
        if not self.enable_prefix_caching:
            return
        tokens = tuple(self.block_tokens[bid])
        key = (parent_hash, tokens)
        self.block_hashes[bid] = _hash_key(key)
        if key not in self.cache:
            self.cache[key] = bid

    def _parent_hash(self, block_table, index):
        """Chain hash of the block preceding ``index`` (None for the first)."""
        if index == 0:
            return None
        return self.block_hashes.get(block_table[index - 1])

    # ------------------------------------------------------------------ #
    # allocate / swap_in shared prefix-matching allocation
    # ------------------------------------------------------------------ #
    def _allocate_prefix(self, tokens):
        """Build a block table for ``tokens`` using prefix-cache sharing.

        On failure restores the pre-call state and returns
        ``(None, 0, [])``.
        """
        snap = self._snapshot()
        bt = []
        cache_hits = 0
        evicted = []
        try:
            parent_hash = None
            for index, start in enumerate(range(0, len(tokens), self.block_size)):
                chunk = tokens[start : start + self.block_size]
                bid = None
                if self.enable_prefix_caching and len(chunk) == self.block_size:
                    key = (parent_hash, tuple(chunk))
                    hit = self.cache.get(key)
                    if hit is not None:
                        bid = hit
                        # Activate a block that was in the evictable LRU pool.
                        self._remove_from_lru(bid)
                        self.ref_counts[bid] += 1
                        cache_hits += 1
                if bid is None:
                    # First miss: later blocks stop prefix matching as well.
                    bid = self._acquire_block(evicted)
                    if bid is None:
                        self._restore(snap)
                        return None, 0, []
                    self.block_tokens[bid] = list(chunk)
                    if len(chunk) == self.block_size:
                        self._register_full_block(bid, parent_hash)
                bt.append(bid)
                if len(chunk) == self.block_size:
                    parent_hash = self.block_hashes.get(bid)
                else:
                    parent_hash = None  # partial tail ends the chain
            return bt, cache_hits, evicted
        except Exception:
            self._restore(snap)
            raise

    # ------------------------------------------------------------------ #
    # Public operations
    # ------------------------------------------------------------------ #
    def allocate(self, seq_id, tokens):
        if seq_id in self.active or seq_id in self.swapped:
            return _err("allocate", seq_id, "SEQ_EXISTS")
        bt, cache_hits, evicted = self._allocate_prefix(tokens)
        if bt is None:
            return _oom("allocate", seq_id)
        self.active[seq_id] = {
            "block_table": bt,
            "num_tokens": len(tokens),
            "tokens": list(tokens),
        }
        return _ok("allocate", seq_id, bt, False, cache_hits, evicted)

    def append(self, seq_id, token):
        if seq_id not in self.active:
            code = "SEQ_NOT_ACTIVE" if seq_id in self.swapped else "UNKNOWN_SEQ"
            return _err("append", seq_id, code)
        rec = self.active[seq_id]
        snap = self._snapshot()
        cow = False
        evicted = []
        try:
            bt = rec["block_table"]
            need_new_block = not bt or rec["num_tokens"] % self.block_size == 0
            if need_new_block:
                bid = self._acquire_block(evicted)
                if bid is None:
                    self._restore(snap)
                    return _oom("append", seq_id)
                self.block_tokens[bid] = [token]
                bt.append(bid)
            else:
                last = bt[-1]
                if self.ref_counts[last] > 1:
                    # Copy-on-Write: never overwrite a shared partial block.
                    src_tokens = list(self.block_tokens[last])
                    new_bid = self._acquire_block(evicted)
                    if new_bid is None:
                        self._restore(snap)
                        return _oom("append", seq_id)
                    self.block_tokens[new_bid] = src_tokens
                    self.block_tokens[new_bid].append(token)
                    self._release_block(last)
                    bt[-1] = new_bid
                    cow = True
                    if len(self.block_tokens[new_bid]) == self.block_size:
                        parent = self._parent_hash(bt, len(bt) - 1)
                        self._register_full_block(new_bid, parent)
                else:
                    self.block_tokens[last].append(token)
                    if len(self.block_tokens[last]) == self.block_size:
                        parent = self._parent_hash(bt, len(bt) - 1)
                        self._register_full_block(last, parent)
            rec["num_tokens"] += 1
            rec["tokens"].append(token)
            return _ok("append", seq_id, bt, cow, 0, evicted)
        except Exception:
            self._restore(snap)
            raise

    def fork(self, src_id, dst_id):
        if src_id not in self.active:
            code = "SEQ_NOT_ACTIVE" if src_id in self.swapped else "UNKNOWN_SEQ"
            return _err("fork", dst_id, code)
        if dst_id in self.active or dst_id in self.swapped:
            return _err("fork", dst_id, "SEQ_EXISTS")
        src = self.active[src_id]
        for bid in src["block_table"]:
            self.ref_counts[bid] += 1
        self.active[dst_id] = {
            "block_table": list(src["block_table"]),
            "num_tokens": src["num_tokens"],
            "tokens": list(src["tokens"]),
        }
        return _ok("fork", dst_id, src["block_table"], False, 0, [])

    def free(self, seq_id):
        if seq_id in self.active:
            rec = self.active.pop(seq_id)
            for bid in rec["block_table"]:
                self._release_block(bid)
        elif seq_id in self.swapped:
            # Swapped sequences hold no physical blocks.
            del self.swapped[seq_id]
        else:
            return _err("free", seq_id, "UNKNOWN_SEQ")
        return _ok("free", seq_id, [], False, 0, [])

    def swap_out(self, seq_id):
        if seq_id not in self.active:
            code = "SEQ_NOT_ACTIVE" if seq_id in self.swapped else "UNKNOWN_SEQ"
            return _err("swap_out", seq_id, code)
        rec = self.active.pop(seq_id)
        self.swapped[seq_id] = {"tokens": list(rec["tokens"])}
        for bid in rec["block_table"]:
            self._release_block(bid)
        return _ok("swap_out", seq_id, [], False, 0, [])

    def swap_in(self, seq_id):
        if seq_id in self.active:
            return _err("swap_in", seq_id, "SEQ_NOT_SWAPPED")
        if seq_id not in self.swapped:
            return _err("swap_in", seq_id, "UNKNOWN_SEQ")
        tokens = self.swapped[seq_id]["tokens"]
        bt, cache_hits, evicted = self._allocate_prefix(tokens)
        if bt is None:
            return _oom("swap_in", seq_id)
        del self.swapped[seq_id]
        self.active[seq_id] = {
            "block_table": bt,
            "num_tokens": len(tokens),
            "tokens": list(tokens),
        }
        return _ok("swap_in", seq_id, bt, False, cache_hits, evicted)

    def inspect(self):
        seqs = {}
        for sid in sorted(self.active):
            rec = self.active[sid]
            toks = []
            for bid in rec["block_table"]:
                toks.extend(self.block_tokens[bid])
            seqs[sid] = {
                "block_table": list(rec["block_table"]),
                "tokens": toks[: rec["num_tokens"]],
            }
        return {
            "op": "inspect",
            "ok": True,
            "error_code": None,
            "free_blocks": sorted(self.free_blocks),
            "evictable_cache_lru": list(self.lru),
            "ref_counts": {
                str(b): c
                for b, c in sorted(self.ref_counts.items())
                if c > 0
            },
            "active_seqs": seqs,
            "swapped_seqs": sorted(self.swapped),
        }


def _err(op, seq_id, code):
    return {
        "op": op,
        "ok": False,
        "error_code": code,
        "seq_id": seq_id,
        "block_table": None,
        "cow_triggered": False,
        "cache_hits": 0,
        "evicted_blocks": [],
    }


def _oom(op, seq_id):
    return _err(op, seq_id, "OUT_OF_MEMORY")


def _ok(op, seq_id, block_table, cow, cache_hits, evicted):
    return {
        "op": op,
        "ok": True,
        "error_code": None,
        "seq_id": seq_id,
        "block_table": list(block_table),
        "cow_triggered": cow,
        "cache_hits": cache_hits,
        "evicted_blocks": list(evicted),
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

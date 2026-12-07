"""A deterministic cuckoo filter for cache-membership checks.

The filter stores fixed-width fingerprints only; the original business keys
are never kept, so only a key that may have appeared can be answered. Two
candidate buckets are derived from the key, and entries may be relocated
between their two candidates within a bounded kick budget.
"""
from enum import Enum
from hashlib import sha256


class ErrorCode(str, Enum):
    INVALID_FIXTURE = "INVALID_FIXTURE"
    INVALID_OPERATION = "INVALID_OPERATION"
    INVALID_KEY = "INVALID_KEY"
    INVALID_BUCKETS = "INVALID_BUCKETS"
    INVALID_BUCKET_SIZE = "INVALID_BUCKET_SIZE"
    INVALID_FP_BITS = "INVALID_FP_BITS"
    INVALID_MAX_KICKS = "INVALID_MAX_KICKS"
    INVALID_SEED = "INVALID_SEED"
    FILTER_FULL = "FILTER_FULL"


class FilterError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code.value)


def _hash(prefix, payload):
    """Return the first 8 bytes of SHA-256 as a big-endian integer."""
    return int.from_bytes(sha256(prefix + payload).digest()[:8], "big")


def _require_int(value, code):
    if not isinstance(value, int) or isinstance(value, bool):
        raise FilterError(code)
    return value


def _validate_config(config):
    if not isinstance(config, dict):
        raise FilterError(ErrorCode.INVALID_FIXTURE)
    allowed = {"num_buckets", "bucket_size", "fp_bits", "max_kicks", "seed"}
    if set(config) - allowed:
        raise FilterError(ErrorCode.INVALID_FIXTURE)

    num_buckets = _require_int(config.get("num_buckets", 16), ErrorCode.INVALID_BUCKETS)
    bucket_size = _require_int(config.get("bucket_size", 4), ErrorCode.INVALID_BUCKET_SIZE)
    fp_bits = _require_int(config.get("fp_bits", 8), ErrorCode.INVALID_FP_BITS)
    max_kicks = _require_int(config.get("max_kicks", 32), ErrorCode.INVALID_MAX_KICKS)
    seed = _require_int(config.get("seed", 1), ErrorCode.INVALID_SEED)

    if num_buckets <= 0 or num_buckets & (num_buckets - 1):
        raise FilterError(ErrorCode.INVALID_BUCKETS)
    if bucket_size <= 0:
        raise FilterError(ErrorCode.INVALID_BUCKET_SIZE)
    if not 1 <= fp_bits <= 16:
        raise FilterError(ErrorCode.INVALID_FP_BITS)
    if max_kicks < 0:
        raise FilterError(ErrorCode.INVALID_MAX_KICKS)
    if not 0 <= seed < 1 << 32:
        raise FilterError(ErrorCode.INVALID_SEED)
    return num_buckets, bucket_size, fp_bits, max_kicks, seed


class CuckooFilter:
    def __init__(self, num_buckets=16, bucket_size=4, fp_bits=8, max_kicks=32, seed=1):
        (self._num_buckets, self._bucket_size, self._fp_bits,
         self._max_kicks, self._seed) = _validate_config({
             "num_buckets": num_buckets,
             "bucket_size": bucket_size,
             "fp_bits": fp_bits,
             "max_kicks": max_kicks,
             "seed": seed,
         })
        self._mask = (1 << self._fp_bits) - 1
        self._buckets = [[0] * self._bucket_size for _ in range(self._num_buckets)]
        self._occupied = [[False] * self._bucket_size for _ in range(self._num_buckets)]
        self._count = 0
        self._total_kicks = 0

    # -- deterministic hash helpers -------------------------------------
    def _primary_index(self, key):
        return _hash(b"i", key.encode("utf-8")) % self._num_buckets

    def _fingerprint(self, key):
        return _hash(b"f", key.encode("utf-8")) & self._mask

    def _alternate_index(self, index, fingerprint):
        delta = _hash(b"a", fingerprint.to_bytes(2, "big")) % self._num_buckets
        return index ^ delta

    def _candidates(self, key):
        index = self._primary_index(key)
        return index, self._alternate_index(index, self._fingerprint(key))

    # -- state helpers ---------------------------------------------------
    def _empty_slot(self, index):
        for slot in range(self._bucket_size):
            if not self._occupied[index][slot]:
                return slot
        return None

    def _first_match(self, index, fingerprint):
        for slot in range(self._bucket_size):
            if self._occupied[index][slot] and self._buckets[index][slot] == fingerprint:
                return slot
        return None

    def _save_state(self):
        return ([bucket[:] for bucket in self._buckets],
                [row[:] for row in self._occupied],
                self._count, self._total_kicks, self._seed)

    def _restore_state(self, state):
        buckets, occupied, self._count, self._total_kicks, self._seed = state
        self._buckets = buckets
        self._occupied = occupied

    def _next_random(self):
        self._seed = (1664525 * self._seed + 1013904223) % (1 << 32)
        return self._seed >> 16

    # -- public operations ----------------------------------------------
    def insert(self, key):
        """Insert one fingerprint; repeating a key consumes another slot."""
        fingerprint = self._fingerprint(key)
        first, second = self._candidates(key)

        slot = self._empty_slot(first)
        if slot is not None:
            self._buckets[first][slot] = fingerprint
            self._occupied[first][slot] = True
            self._count += 1
            return True
        slot = self._empty_slot(second)
        if slot is not None:
            self._buckets[second][slot] = fingerprint
            self._occupied[second][slot] = True
            self._count += 1
            return True

        # Both candidate buckets are full: relocate within the kick budget.
        state = self._save_state()
        chosen = (first, second)[self._next_random() % 2]
        current = fingerprint
        kicks = 0
        while kicks < self._max_kicks:
            slot = self._next_random() % self._bucket_size
            evicted = self._buckets[chosen][slot]
            self._buckets[chosen][slot] = current
            self._occupied[chosen][slot] = True
            kicks += 1
            current = evicted
            chosen = self._alternate_index(chosen, current)
            empty = self._empty_slot(chosen)
            if empty is not None:
                self._buckets[chosen][empty] = current
                self._occupied[chosen][empty] = True
                self._count += 1
                self._total_kicks += kicks
                return True
        self._restore_state(state)
        return ErrorCode.FILTER_FULL

    def lookup(self, key):
        fingerprint = self._fingerprint(key)
        first, second = self._candidates(key)
        return (self._first_match(first, fingerprint) is not None or
                self._first_match(second, fingerprint) is not None)

    def delete(self, key):
        """Remove one matching fingerprint, leaving duplicates untouched."""
        fingerprint = self._fingerprint(key)
        first, second = self._candidates(key)
        for index in (first, second):
            slot = self._first_match(index, fingerprint)
            if slot is not None:
                self._buckets[index][slot] = 0
                self._occupied[index][slot] = False
                self._count -= 1
                return True
        return False

    def snapshot(self):
        capacity = self._num_buckets * self._bucket_size
        return {"count": self._count,
                "load_factor": self._count / capacity,
                "total_kicks": self._total_kicks,
                "buckets": [bucket[:] for bucket in self._buckets]}


def evaluate(data):
    if not isinstance(data, dict):
        raise FilterError(ErrorCode.INVALID_FIXTURE)
    if set(data) - {"config", "ops"}:
        raise FilterError(ErrorCode.INVALID_FIXTURE)
    (num_buckets, bucket_size, fp_bits,
     max_kicks, seed) = _validate_config(data.get("config", {}))
    table = CuckooFilter(num_buckets=num_buckets, bucket_size=bucket_size,
                         fp_bits=fp_bits, max_kicks=max_kicks, seed=seed)
    operations = data.get("ops", [])
    if not isinstance(operations, list):
        raise FilterError(ErrorCode.INVALID_FIXTURE)

    results = []
    for operation in operations:
        if not isinstance(operation, list) or not operation:
            raise FilterError(ErrorCode.INVALID_OPERATION)
        name = operation[0]
        if not isinstance(name, str) or name not in {"insert", "lookup", "delete", "snapshot"}:
            raise FilterError(ErrorCode.INVALID_OPERATION)
        if name == "snapshot":
            if len(operation) != 1:
                raise FilterError(ErrorCode.INVALID_OPERATION)
            results.append(table.snapshot())
            continue
        if len(operation) != 2:
            raise FilterError(ErrorCode.INVALID_OPERATION)
        key = operation[1]
        if not isinstance(key, str):
            raise FilterError(ErrorCode.INVALID_KEY)
        try:
            key.encode("utf-8")
        except UnicodeEncodeError:
            raise FilterError(ErrorCode.INVALID_KEY) from None
        result = getattr(table, name)(key)
        results.append({"error": result.value} if result is ErrorCode.FILTER_FULL else result)
    return {"results": results, **table.snapshot()}

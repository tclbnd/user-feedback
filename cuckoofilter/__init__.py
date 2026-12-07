"""A cache membership table with one bucket choice per key."""
from enum import Enum
from hashlib import sha256


class ErrorCode(str, Enum):
    INVALID_FIXTURE = "INVALID_FIXTURE"
    FILTER_FULL = "FILTER_FULL"


class FilterError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code.value)


def _hash(prefix, key):
    return int.from_bytes(sha256(prefix + key.encode()).digest()[:8], "big")


class CuckooFilter:
    def __init__(self, num_buckets=16, bucket_size=4, fp_bits=8, max_kicks=32, seed=1):
        self._mask = (1 << fp_bits) - 1
        self._buckets = [[0] * bucket_size for _ in range(num_buckets)]
        self._keys = {}

    def insert(self, key):
        if key in self._keys:
            return True
        index = _hash(b"i", key) % len(self._buckets)
        bucket = self._buckets[index]
        if 0 not in bucket:
            return ErrorCode.FILTER_FULL
        slot = bucket.index(0)
        bucket[slot] = _hash(b"f", key) & self._mask
        self._keys[key] = index, slot
        return True

    def lookup(self, key):
        return key in self._keys

    def delete(self, key):
        if key not in self._keys:
            return False
        index, slot = self._keys.pop(key)
        self._buckets[index][slot] = 0
        return True

    def snapshot(self):
        count = len(self._keys)
        capacity = len(self._buckets) * len(self._buckets[0])
        return {"count": count, "load_factor": count / capacity, "total_kicks": 0,
                "buckets": [bucket[:] for bucket in self._buckets]}


def evaluate(data):
    if not isinstance(data, dict):
        raise FilterError(ErrorCode.INVALID_FIXTURE)
    table = CuckooFilter(**data.get("config", {}))
    results = []
    for operation, *args in data.get("ops", []):
        result = getattr(table, operation)(*args)
        results.append({"error": result.value} if result is ErrorCode.FILTER_FULL else result)
    return {"results": results, **table.snapshot()}

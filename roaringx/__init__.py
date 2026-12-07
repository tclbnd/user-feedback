"""Sparse posting lists for the fixture viewer."""
from bisect import bisect_left
from collections import defaultdict
import struct


class RoaringError(ValueError):
    pass


class RoaringBitmap:
    def __init__(self, values=()):
        self.values = set(values)

    def __len__(self):
        return len(self.values)

    def range_add(self, lo, hi):
        self.values.update(range(lo, hi))

    def combine(self, op, other):
        if op == "AND":
            return RoaringBitmap(self.values & other.values)
        return RoaringBitmap(self.values | other.values)

    def rank(self, x):
        return bisect_left(sorted(self.values), x)

    def select(self, k):
        return sorted(self.values)[k]

    def groups(self):
        chunks = defaultdict(list)
        for value in sorted(self.values):
            chunks[value >> 16].append(value & 0xFFFF)
        return sorted(chunks.items())

    def summary(self):
        return [{"key": key, "type": "array", "cardinality": len(values),
                 "bytes": 2 * len(values)} for key, values in self.groups()]

    def serialize(self):
        chunks = self.groups()
        header = bytearray(struct.pack("<II", 12346, len(chunks)))
        offsets = bytearray()
        payload = bytearray()
        start = 8 + 8 * len(chunks)
        for key, values in chunks:
            header.extend(struct.pack("<HH", key, len(values) - 1))
            offsets.extend(struct.pack("<I", start + len(payload)))
            payload.extend(struct.pack(f"<{len(values)}H", *values))
        return bytes(header + offsets + payload)

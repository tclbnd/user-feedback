"""Replay HyperLogLog sketches with sparse-to-dense promotion."""

import hashlib
import itertools
import math
import re

_HEX_HASH = re.compile(r"[0-9a-fA-F]{16}\Z")


class SketchError(ValueError):
    """A fixture-level error with a stable machine-readable code."""

    pass


def _alpha(m):
    """The Flajolet et al. bias correction constant for m registers."""
    if m == 16:
        return 0.673
    if m == 32:
        return 0.697
    if m == 64:
        return 0.709
    return 0.7213 / (1.0 + 1.079 / m)


def _validate_precision(value):
    if type(value) is not int or not 4 <= value <= 16:
        raise SketchError("INVALID_PRECISION")


def _validate_threshold(value, m):
    if type(value) is not int or not 0 <= value <= m:
        raise SketchError("INVALID_THRESHOLD")


def _rank(word, q):
    """Position of the leftmost one bit in a q-bit word, capped at q + 1."""
    if word == 0:
        return q + 1
    return q - word.bit_length() + 1


class HyperLogLogSketch:
    """A HyperLogLog sketch holding either sparse or dense registers.

    Sparse registers are a mapping from bucket index to the largest observed
    rank.  Once more than ``sparse_threshold`` buckets are occupied, the map
    is expanded into the dense register array.  A sketch never contracts
    again, so the promotion counter is cumulative.
    """

    def __init__(self, p=12, sparse_threshold=None):
        _validate_precision(p)
        self.p = p
        self.m = 1 << p
        self.q = 64 - p
        if sparse_threshold is None:
            sparse_threshold = self.m // 4
        _validate_threshold(sparse_threshold, self.m)
        self.sparse_threshold = sparse_threshold
        self.mode = "sparse"
        self.promotions = 0
        self._sparse = {}
        self._dense = None

    # -- register access -------------------------------------------------
    def _promote(self):
        dense = [0] * self.m
        for index, rank in self._sparse.items():
            dense[index] = rank
        self._dense = dense
        self._sparse = None
        self.mode = "dense"
        self.promotions += 1

    def _set_register(self, index, rank):
        if self.mode == "sparse":
            if rank <= self._sparse.get(index, 0):
                return
            self._sparse[index] = rank
            if len(self._sparse) > self.sparse_threshold:
                self._promote()
        elif rank > self._dense[index]:
            self._dense[index] = rank

    def record(self, hashed):
        """Record one 64-bit hash value."""
        index = hashed & (self.m - 1)
        self._set_register(index, _rank(hashed >> self.p, self.q))

    def add(self, item):
        if not isinstance(item, str):
            raise SketchError("INVALID_ITEM")
        digest = hashlib.sha256(item.encode("utf-8")).digest()
        self.record(int.from_bytes(digest[:8], "big"))

    # -- reporting and combinations --------------------------------------
    def occupied(self):
        if self.mode == "sparse":
            return len(self._sparse)
        return sum(1 for rank in self._dense if rank)

    def iter_registers(self):
        """Yield ``(index, rank)`` for the non-zero registers only."""
        if self.mode == "sparse":
            yield from self._sparse.items()
        else:
            for index, rank in enumerate(self._dense):
                if rank:
                    yield index, rank

    def _zeros_and_inverse_sum(self):
        zeros = self.m - self.occupied()
        inverse_sum = float(zeros)
        if self.mode == "sparse":
            values = self._sparse.values()
        else:
            values = (rank for rank in self._dense if rank)
        inverse_sum += sum(2.0 ** -rank for rank in values)
        return zeros, inverse_sum

    def estimate(self):
        zeros, inverse_sum = self._zeros_and_inverse_sum()
        return _estimate_from_registers(self.m, zeros, inverse_sum)

    def rse(self):
        return 1.04 / math.sqrt(self.m)

    def report(self):
        return {"mode": self.mode, "occupied": self.occupied(),
                "estimate": float(self.estimate()), "rse": float(self.rse()),
                "promotions": self.promotions}

    def merge(self, other):
        if self.p != other.p:
            raise SketchError("INCOMPATIBLE_PRECISION")
        if self is other:
            return
        entries = list(other.iter_registers())
        for index, rank in entries:
            self._set_register(index, rank)


def _estimate_from_registers(m, zeros, inverse_sum):
    raw = _alpha(m) * m * m / inverse_sum
    if zeros > 0 and raw <= 2.5 * m:
        # Small-range correction: linear counting over the empty buckets.
        return m * math.log(m / zeros)
    # High cardinality: keep the original HyperLogLog estimate.
    return raw


def _union_estimate(sketches):
    p = sketches[0].p
    m = 1 << p
    merged = {}
    for sketch in sketches:
        for index, rank in sketch.iter_registers():
            if rank > merged.get(index, 0):
                merged[index] = rank
    zeros = m - len(merged)
    inverse_sum = float(zeros) + sum(2.0 ** -rank for rank in merged.values())
    return _estimate_from_registers(m, zeros, inverse_sum)


def _intersection_estimate(sketches):
    """Estimate the intersection of sketches by inclusion-exclusion."""
    count = len(sketches)
    if count == 1:
        return float(sketches[0].estimate())
    total = 0.0
    for subset_size in range(1, count + 1):
        sign = 1.0 if subset_size % 2 else -1.0
        for subset in itertools.combinations(sketches, subset_size):
            total += sign * _union_estimate(subset)
    return max(0.0, total)


def _name_argument(operation, key):
    value = operation.get(key)
    if not isinstance(value, str) or not value:
        raise SketchError("INVALID_OPERATION")
    return value


def _lookup(sketches, name):
    if name not in sketches:
        raise SketchError("UNKNOWN_SKETCH")
    return sketches[name]


def _build_sketches(configs):
    if not isinstance(configs, dict):
        raise SketchError("BAD_FIXTURE")
    sketches = {}
    for name, config in configs.items():
        if not isinstance(name, str) or not name:
            raise SketchError("BAD_FIXTURE")
        if not isinstance(config, dict):
            raise SketchError("BAD_FIXTURE")
        p = config.get("p", 12)
        _validate_precision(p)
        m = 1 << p
        threshold = config.get("sparse_threshold", m // 4)
        _validate_threshold(threshold, m)
        sketches[name] = HyperLogLogSketch(p, threshold)
    return sketches


def _run_add(operation, sketches):
    target = _lookup(sketches, _name_argument(operation, "name"))
    items = operation.get("items", [])
    if not isinstance(items, list):
        raise SketchError("INVALID_ITEM")
    for item in items:
        target.add(item)
    hashes = operation.get("hashes", [])
    if not isinstance(hashes, list):
        raise SketchError("INVALID_HASH")
    for token in hashes:
        if not isinstance(token, str) or not _HEX_HASH.match(token):
            raise SketchError("INVALID_HASH")
        target.record(int(token, 16))


def _run_merge(operation, sketches):
    target = _lookup(sketches, _name_argument(operation, "name"))
    source = _lookup(sketches, _name_argument(operation, "source"))
    target.merge(source)


def _run_intersection(operation, sketches):
    names = operation.get("names")
    if not isinstance(names, list) or not names:
        raise SketchError("INVALID_OPERATION")
    members = []
    seen = set()
    for name in names:
        if not isinstance(name, str) or not name:
            raise SketchError("INVALID_OPERATION")
        if name in seen:
            continue
        seen.add(name)
        members.append(_lookup(sketches, name))
    precision = members[0].p
    for member in members:
        if member.p != precision:
            raise SketchError("INCOMPATIBLE_PRECISION")
    return {"estimate": float(_intersection_estimate(members))}


def evaluate(fixture):
    if not isinstance(fixture, dict):
        raise SketchError("BAD_FIXTURE")
    sketches = _build_sketches(fixture.get("sketches", {}))
    operations = fixture.get("ops", [])
    if not isinstance(operations, list):
        raise SketchError("BAD_FIXTURE")
    results = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise SketchError("INVALID_OPERATION")
        action = operation.get("op")
        if action == "add":
            _run_add(operation, sketches)
        elif action == "merge":
            _run_merge(operation, sketches)
        elif action == "stats":
            target = _lookup(sketches, _name_argument(operation, "name"))
            results.append(target.report())
        elif action == "intersection":
            results.append(_run_intersection(operation, sketches))
        else:
            raise SketchError("INVALID_OPERATION")
    return {"results": results,
            "sketches": {name: value.report()
                         for name, value in sketches.items()}}

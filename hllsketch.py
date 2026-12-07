"""Replay named bucket sketches."""

import hashlib
import math


class SketchError(ValueError):
    pass


class BucketSketch:
    def __init__(self, p):
        if type(p) is not int or not 4 <= p <= 16:
            raise SketchError("INVALID_PRECISION")
        self.p = p
        self.m = 1 << p
        self.occupied = set()

    def record(self, hashed):
        self.occupied.add(hashed % self.m)

    def add(self, item):
        if not isinstance(item, str):
            raise SketchError("INVALID_ITEM")
        digest = hashlib.sha256(item.encode("utf-8")).digest()
        self.record(int.from_bytes(digest[:8], "big"))

    def merge(self, other):
        self.occupied.update(other.occupied)

    def report(self):
        count = len(self.occupied)
        return {"mode": "sparse", "occupied": count, "estimate": float(count),
                "rse": 1.04 / math.sqrt(self.m), "promotions": 0}


def evaluate(fixture):
    sketches = {name: BucketSketch(config.get("p", 12))
                for name, config in fixture.get("sketches", {}).items()}
    results = []
    for operation in fixture.get("ops", []):
        action = operation.get("op")
        if action == "intersection":
            members = [sketches[name] for name in operation["names"]]
            common = set.intersection(*(sketch.occupied for sketch in members))
            results.append({"estimate": float(len(common))})
            continue
        if action not in ("add", "merge", "stats"):
            raise SketchError("INVALID_OPERATION")
        target = sketches[operation["name"]]
        if action == "add":
            for item in operation.get("items", []):
                target.add(item)
            for token in operation.get("hashes", []):
                target.record(int(token, 16))
        elif action == "merge":
            target.merge(sketches[operation["source"]])
        else:
            results.append(target.report())
    return {"results": results, "sketches": {name: value.report() for name, value in sketches.items()}}

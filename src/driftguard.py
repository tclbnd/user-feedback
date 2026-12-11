"""Streaming metric aggregator and drift monitor."""
import json
import math
import resource
import sys
import time
from pathlib import Path


def _fnv1a64(text: str) -> str:
    h = 14695981039346656037
    for b in text.encode("utf-8"):
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def _quantile_sorted(arr, q):
    if not arr:
        return 0.0
    idx = min(len(arr) - 1, max(0, int(q * (len(arr) - 1))))
    return float(arr[idx])


class StreamStats:
    def __init__(self):
        self.count = 0
        self.sum_x = 0.0
        self.sum_x2 = 0.0
        self.min_v = math.inf
        self.max_v = -math.inf
        self.samples = []

    def add(self, v: float):
        self.count += 1
        self.sum_x += v
        self.sum_x2 += v * v
        if v < self.min_v:
            self.min_v = v
        if v > self.max_v:
            self.max_v = v
        self.samples.append(v)

    def summary(self):
        if self.count == 0:
            return {"count": 0, "mean": 0.0, "variance": 0.0, "min": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
        mean = self.sum_x / self.count
        var = (self.sum_x2 / self.count) - (mean * mean) if self.count >= 2 else 0.0
        s = sorted(self.samples)
        return {
            "count": self.count,
            "mean": mean,
            "variance": var,
            "min": self.min_v,
            "p50": _quantile_sorted(s, 0.50),
            "p95": _quantile_sorted(s, 0.95),
            "p99": _quantile_sorted(s, 0.99),
            "max": self.max_v,
        }


def _parse_events(path: str):
    p = Path(path)
    if not p.is_file():
        return None, None
    cfg = None
    events = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        obj = json.loads(line)
        op = obj.get("op")
        if cfg is None:
            if op != "config":
                return None, None
            cfg = obj
        elif op == "obs":
            events.append(obj)
        else:
            return None, None
    return cfg, events


def analyze_file(path: str):
    cfg, events = _parse_events(path)
    if cfg is None:
        return None
    window_ms = cfg.get("window_ms", 60000)
    base_vals = []
    cur_events = []
    max_ts = None
    for ev in events:
        val = float(ev["value"])
        ts = int(ev["ts"])
        if ev.get("stream", "current") == "baseline":
            base_vals.append(val)
        else:
            if max_ts is None or ts > max_ts:
                max_ts = ts
            cur_events.append((ts, val))

    st = StreamStats()
    expired = 0
    for ts, val in cur_events:
        if max_ts is not None and ts < max_ts - window_ms:
            expired += 1
            continue
        st.add(val)

    s = st.summary()
    ks = 0.0
    drift = False
    if len(base_vals) >= 20 and s["count"] >= 20:
        bmean = sum(base_vals) / len(base_vals)
        ks = abs(bmean - s["mean"]) / (abs(bmean) + 1.0)
        drift = ks > 0.5

    payload = f"{s['count']}:{s['mean']:.6f}:{s['variance']:.6f}:{s['p50']:.6f}:{s['p95']:.6f}:{s['p99']:.6f}:{ks:.6f}"
    return {
        "ok": True,
        "active_count": s["count"],
        "dropped_late": 0,
        "expired": expired,
        "mean": s["mean"],
        "variance": s["variance"],
        "min": s["min"],
        "p50": s["p50"],
        "p95": s["p95"],
        "p99": s["p99"],
        "max": s["max"],
        "ks_stat": ks,
        "drift": drift,
        "checksum": _fnv1a64(payload),
    }


def merge_files(paths):
    summaries = []
    for fp in paths:
        res = analyze_file(fp)
        if res is None:
            return None
        summaries.append(res)
    total = sum(s["active_count"] for s in summaries)
    if total == 0:
        return {"ok": True, "shards": len(paths), "count": 0, "mean": 0.0, "variance": 0.0, "min": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0, "checksum": _fnv1a64("empty")}
    mean = sum(s["mean"] * s["active_count"] for s in summaries) / total
    var = sum(s["variance"] * s["active_count"] for s in summaries) / total
    p50 = sum(s["p50"] for s in summaries) / len(summaries)
    p95 = sum(s["p95"] for s in summaries) / len(summaries)
    p99 = sum(s["p99"] for s in summaries) / len(summaries)
    mn = min(s["min"] for s in summaries)
    mx = max(s["max"] for s in summaries)
    payload = f"{total}:{mean:.6f}:{var:.6f}:{p50:.6f}:{p95:.6f}:{p99:.6f}"
    return {
        "ok": True,
        "shards": len(paths),
        "count": total,
        "mean": mean,
        "variance": var,
        "min": mn,
        "p50": p50,
        "p95": p95,
        "p99": p99,
        "max": mx,
        "checksum": _fnv1a64(payload),
    }


def main(argv):
    if len(argv) == 2 and argv[0] == "analyze":
        try:
            res = analyze_file(argv[1])
        except Exception:
            res = None
        if res is None:
            print(json.dumps({"ok": False, "error": "INVALID"}))
            return 1
        print(json.dumps(res))
        return 0
    if len(argv) >= 3 and argv[0] == "merge":
        try:
            res = merge_files(argv[1:])
        except Exception:
            res = None
        if res is None:
            print(json.dumps({"ok": False, "error": "INVALID"}))
            return 1
        print(json.dumps(res))
        return 0
    print(json.dumps({"ok": False, "error": "INVALID"}))
    return 1

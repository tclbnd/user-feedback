"""Multi-stream event multiplexing engine prototype."""
from .queue import PriorityOutputQueue

DEFAULT_PRIORITIES = {
    "telemetry": "low",
    "delta": "normal",
    "tool_call": "normal",
    "heartbeat": "normal",
    "tool_result": "high",
    "completed": "critical",
    "failed": "critical",
    "canceled": "critical",
}
PRIORITY_RANK = {"low": 0, "normal": 1, "high": 2, "critical": 3}
TERMINAL_KINDS = {"completed", "failed", "canceled"}


class MuxSchemaError(ValueError):
    """Raised when case configuration, timestamps, or actions are invalid."""


class StreamMultiplexer:
    """Initial event multiplexer without reorder buffering, dedup, or timeout reaping."""

    def __init__(self, max_reorder_buffer=8, gap_timeout_ms=5000, idle_timeout_ms=15000, queue_capacity=16):
        self.max_reorder_buffer = max_reorder_buffer
        self.gap_timeout_ms = gap_timeout_ms
        self.idle_timeout_ms = idle_timeout_ms
        self.queue = PriorityOutputQueue(queue_capacity)
        self.clock_ms = 0
        self.streams = {}
        self.stats = {
            "ingested_total": 0,
            "delivered_total": 0,
            "duplicates_dropped": 0,
            "seq_conflicts": 0,
            "post_terminal_rejected": 0,
            "gap_aborts": 0,
            "idle_reaps": 0,
            "buffer_overflows": 0,
        }

    def ingest(self, event, now_ms):
        self.clock_ms = now_ms
        self.stats["ingested_total"] += 1
        rid = event["run_id"]
        kind = event["kind"]
        prio = event.get("priority", DEFAULT_PRIORITIES[kind])
        st = self.streams.setdefault(rid, {
            "status": "active",
            "next_seq": 0,
            "terminal_kind": None,
            "gap_since_ms": None,
            "last_activity_ms": now_ms,
        })
        st["last_activity_ms"] = now_ms
        if kind == "heartbeat":
            return {
                "op": "ingest", "run_id": rid, "event_id": event["event_id"], "outcome": "heartbeat",
                "emitted": [], "backpressure_evicted": [], "backpressure_dropped_self": [],
                "post_terminal_discarded": 0, "stream_status": st["status"],
            }
        norm = {
            "run_id": rid,
            "seq": event["seq"],
            "event_id": event["event_id"],
            "kind": kind,
            "priority": prio,
            "payload": dict(event.get("payload", {})),
        }
        st["next_seq"] = norm["seq"] + 1
        if kind in TERMINAL_KINDS:
            st["status"] = "closed"
            st["terminal_kind"] = kind
        self.stats["delivered_total"] += 1
        _, evicted, dropped_self = self.queue.enqueue(norm)
        return {
            "op": "ingest", "run_id": rid, "event_id": norm["event_id"], "outcome": "delivered",
            "emitted": [norm],
            "backpressure_evicted": [evicted] if evicted else [],
            "backpressure_dropped_self": [dropped_self] if dropped_self else [],
            "post_terminal_discarded": 0,
            "stream_status": st["status"],
        }

    def tick(self, now_ms):
        self.clock_ms = now_ms
        return {"op": "tick", "now_ms": now_ms, "gap_aborted": [], "idle_reaped": []}

    def drain(self, max_items=None):
        items = self.queue.drain(max_items)
        return {"op": "drain", "drained": items, "remaining_queue": len(self.queue)}

    def snapshot(self):
        stream_view = {
            rid: {
                "status": s["status"],
                "next_seq": s["next_seq"],
                "buffered_seqs": [],
                "terminal_kind": s["terminal_kind"],
                "gap_since_ms": s["gap_since_ms"],
                "last_activity_ms": s["last_activity_ms"],
            }
            for rid, s in sorted(self.streams.items())
        }
        return {
            "op": "snapshot",
            "clock_ms": self.clock_ms,
            "streams": stream_view,
            "queue_length": len(self.queue),
            "queued": self.queue.summaries(),
            "stats": {
                "ingested_total": self.stats["ingested_total"],
                "delivered_total": self.stats["delivered_total"],
                "enqueued_total": self.queue.enqueued_total,
                "drained_total": self.queue.drained_total,
                "duplicates_dropped": self.stats["duplicates_dropped"],
                "seq_conflicts": self.stats["seq_conflicts"],
                "post_terminal_rejected": self.stats["post_terminal_rejected"],
                "gap_aborts": self.stats["gap_aborts"],
                "idle_reaps": self.stats["idle_reaps"],
                "buffer_overflows": self.stats["buffer_overflows"],
                "backpressure_dropped": self.queue.backpressure_dropped,
                "dropped_by_priority": dict(self.queue.dropped_by_priority),
            },
        }


def evaluate_case(case, default_name="case"):
    """Evaluate a multiplexer scenario case document."""
    name = case["name"] if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"] else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("actions"), list) or not case["actions"]:
            raise MuxSchemaError("case must define a non-empty actions list")
        cfg = case.get("config") or {}
        mux = StreamMultiplexer(
            max_reorder_buffer=cfg.get("max_reorder_buffer", 8),
            gap_timeout_ms=cfg.get("gap_timeout_ms", 5000),
            idle_timeout_ms=cfg.get("idle_timeout_ms", 15000),
            queue_capacity=cfg.get("queue_capacity", 16),
        )
        results = []
        for act in case["actions"]:
            op = act.get("op")
            if op == "ingest":
                results.append(mux.ingest(act["event"], act["now_ms"]))
            elif op == "tick":
                results.append(mux.tick(act["now_ms"]))
            elif op == "drain":
                results.append(mux.drain(act.get("max_items")))
            elif op == "snapshot":
                results.append(mux.snapshot())
            else:
                raise MuxSchemaError(f"unsupported op: {op}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

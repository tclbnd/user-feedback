"""Multi-stream event multiplexing engine.

Implements the strict stream protocol:

* per-``run_id`` isolation with an out-of-order reassembly buffer and overflow
  protection;
* stream-local ``event_id`` idempotent deduplication and sequence-conflict
  detection;
* in-order contiguous flush, terminal sealing and residual buffer cleanup;
* clock-driven (``tick``) gap abort and idle/orphan reaping with heartbeat
  keep-alive;
* global bounded output queue with priority-targeted backpressure.

The engine is deterministic and single-threaded: concurrency is expressed by
interleaving actions from several ``run_id`` streams and advancing a logical
clock through ``now_ms`` timestamps.
"""
from .queue import PRIORITY_RANK, PriorityOutputQueue, strict_int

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
TERMINAL_KINDS = {"completed", "failed", "canceled"}
ALL_KINDS = set(DEFAULT_PRIORITIES)

# Stream lifecycle states.
STATUS_ACTIVE = "active"
STATUS_CLOSED = "closed"
STATUS_GAP_ABORTED = "gap_aborted"
STATUS_IDLE_REAPED = "idle_reaped"
STATUS_BUFFER_OVERFLOW = "buffer_overflow"
DEAD_STATUSES = {
    STATUS_CLOSED,
    STATUS_GAP_ABORTED,
    STATUS_IDLE_REAPED,
    STATUS_BUFFER_OVERFLOW,
}

CONFIG_DEFAULTS = {
    "max_reorder_buffer": 8,
    "gap_timeout_ms": 5000,
    "idle_timeout_ms": 15000,
    "queue_capacity": 16,
}


class MuxSchemaError(ValueError):
    """Raised when case configuration, timestamps, or actions are invalid."""


def validate_now_ms(now_ms, clock_ms):
    """Validate a logical timestamp against the monotonic clock."""
    if not strict_int(now_ms) or now_ms < 0:
        raise MuxSchemaError(
            f"now_ms must be a non-negative integer (bool not allowed), got {now_ms!r}"
        )
    if now_ms < clock_ms:
        raise MuxSchemaError(
            f"clock regression: now_ms={now_ms} is earlier than clock_ms={clock_ms}"
        )


def normalize_event(event):
    """Validate a raw event dict and return its normalized representation.

    Heartbeats carry no sequence (``seq`` omitted or ``null``); every other
    kind requires a non-negative strict integer ``seq``.  Priority is resolved
    from the kind default when omitted.
    """
    if not isinstance(event, dict):
        raise MuxSchemaError(f"event must be an object, got {type(event).__name__}")

    run_id = event.get("run_id")
    event_id = event.get("event_id")
    kind = event.get("kind")

    if not isinstance(run_id, str) or not run_id:
        raise MuxSchemaError("event.run_id must be a non-empty string")
    if not isinstance(event_id, str) or not event_id:
        raise MuxSchemaError("event.event_id must be a non-empty string")
    if kind not in ALL_KINDS:
        raise MuxSchemaError(
            f"event.kind must be one of {sorted(ALL_KINDS)}, got {kind!r}"
        )

    if "priority" in event:
        priority = event["priority"]
        if priority not in PRIORITY_RANK:
            raise MuxSchemaError(
                f"event.priority must be one of {sorted(PRIORITY_RANK)}, got {priority!r}"
            )
    else:
        priority = DEFAULT_PRIORITIES[kind]

    if kind == "heartbeat":
        if "seq" in event and event["seq"] is not None:
            raise MuxSchemaError("heartbeat events must omit seq or set it to null")
        seq = None
    else:
        seq = event.get("seq")
        if not strict_int(seq) or seq < 0:
            raise MuxSchemaError(
                f"event.seq for kind={kind!r} must be a non-negative integer "
                f"(bool not allowed), got {seq!r}"
            )

    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        raise MuxSchemaError("event.payload must be an object when provided")

    return {
        "run_id": run_id,
        "seq": seq,
        "event_id": event_id,
        "kind": kind,
        "priority": priority,
        "payload": dict(payload),
    }


class StreamMultiplexer:
    """Per-run ordered reassembly, dedup, sealing and timeout reaping."""

    def __init__(self, max_reorder_buffer=8, gap_timeout_ms=5000,
                 idle_timeout_ms=15000, queue_capacity=16):
        for name, value in (
            ("max_reorder_buffer", max_reorder_buffer),
            ("gap_timeout_ms", gap_timeout_ms),
            ("idle_timeout_ms", idle_timeout_ms),
            ("queue_capacity", queue_capacity),
        ):
            if not strict_int(value) or value < 1:
                raise MuxSchemaError(f"config.{name} must be a strict int >= 1")

        self.max_reorder_buffer = max_reorder_buffer
        self.gap_timeout_ms = gap_timeout_ms
        self.idle_timeout_ms = idle_timeout_ms
        self.queue = PriorityOutputQueue(queue_capacity)
        self.clock_ms = 0
        # run_id -> stream state dict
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

    # ------------------------------------------------------------------ state

    def _new_stream(self, run_id, now_ms):
        return {
            "run_id": run_id,
            "status": STATUS_ACTIVE,
            "next_seq": 0,
            "buffer": {},          # seq -> normalized event (out of order)
            "seen": set(),         # every accepted/buffered/heartbeat event_id
            "terminal_kind": None,
            "gap_since_ms": None,
            "last_activity_ms": now_ms,
        }

    @staticmethod
    def _ingest_result(run_id, event_id, outcome, stream, emitted,
                       evicted, dropped_self, post_terminal_discarded):
        return {
            "op": "ingest",
            "run_id": run_id,
            "event_id": event_id,
            "outcome": outcome,
            "emitted": emitted,
            "backpressure_evicted": evicted,
            "backpressure_dropped_self": dropped_self,
            "post_terminal_discarded": post_terminal_discarded,
            "stream_status": stream["status"],
        }

    # ---------------------------------------------------------------- ingest

    def ingest(self, event, now_ms):
        validate_now_ms(now_ms, self.clock_ms)
        norm = normalize_event(event)
        # Clock advances only after the payload validates cleanly.
        self.clock_ms = now_ms
        self.stats["ingested_total"] += 1

        rid = norm["run_id"]
        eid = norm["event_id"]
        kind = norm["kind"]
        seq = norm["seq"]
        st = self.streams.get(rid)
        if st is None:
            st = self._new_stream(rid, now_ms)
            self.streams[rid] = st

        # 1) Idempotent dedup takes precedence on every stream lifecycle.
        if eid in st["seen"]:
            self.stats["duplicates_dropped"] += 1
            return self._ingest_result(
                rid, eid, "duplicate", st, [], [], [], 0
            )

        # 2) New event on a stream that has already been sealed/reaped/dead.
        if st["status"] != STATUS_ACTIVE:
            self.stats["post_terminal_rejected"] += 1
            return self._ingest_result(
                rid, eid, "post_terminal_rejected", st, [], [], [], 0
            )

        # 3) Heartbeat: keep-alive only; never touches seq/buffer/queue.
        if kind == "heartbeat":
            st["seen"].add(eid)
            st["last_activity_ms"] = now_ms
            return self._ingest_result(
                rid, eid, "heartbeat", st, [], [], [], 0
            )

        # 4) Sequence conflict against the contiguous cursor or a buffered seq.
        if seq < st["next_seq"] or seq in st["buffer"]:
            self.stats["seq_conflicts"] += 1
            return self._ingest_result(
                rid, eid, "seq_conflict", st, [], [], [], 0
            )

        # 5) Out-of-order event: buffer up to the per-run overflow limit.
        if seq > st["next_seq"]:
            if len(st["buffer"]) >= self.max_reorder_buffer:
                st["status"] = STATUS_BUFFER_OVERFLOW
                st["buffer"].clear()
                st["gap_since_ms"] = None
                self.stats["buffer_overflows"] += 1
                return self._ingest_result(
                    rid, eid, "buffer_overflow", st, [], [], [], 0
                )
            st["buffer"][seq] = norm
            st["seen"].add(eid)
            st["last_activity_ms"] = now_ms
            if st["gap_since_ms"] is None:
                st["gap_since_ms"] = now_ms
            return self._ingest_result(
                rid, eid, "buffered", st, [], [], [], 0
            )

        # 6) In-order event (seq == next_seq): deliver and flush contiguously.
        st["seen"].add(eid)
        st["last_activity_ms"] = now_ms

        emitted = []
        evicted_records = []
        self_dropped_records = []

        def submit(delivered):
            self.stats["delivered_total"] += 1
            emitted.append(delivered)
            evicted, dropped_self = self.queue.enqueue(delivered)
            if evicted is not None:
                evicted_records.append(evicted)
            if dropped_self is not None:
                self_dropped_records.append(dropped_self)

        submit(norm)
        st["next_seq"] = seq + 1

        terminal_kind = norm["kind"] if kind in TERMINAL_KINDS else None

        # Flush every consecutive successor already waiting in the buffer.
        while terminal_kind is None and st["next_seq"] in st["buffer"]:
            next_seq = st["next_seq"]
            buffered_event = st["buffer"].pop(next_seq)
            st["next_seq"] = next_seq + 1
            submit(buffered_event)
            if buffered_event["kind"] in TERMINAL_KINDS:
                terminal_kind = buffered_event["kind"]
                break

        post_terminal_discarded = 0
        if terminal_kind is not None:
            # Terminal delivery seals the stream: anything still buffered is a
            # higher-seq late fragment and must never reach the user.
            post_terminal_discarded = len(st["buffer"])
            self.stats["post_terminal_rejected"] += post_terminal_discarded
            st["status"] = STATUS_CLOSED
            st["terminal_kind"] = terminal_kind
            st["buffer"].clear()
            st["gap_since_ms"] = None
        elif not st["buffer"]:
            # Contiguous catch-up completed and no gap remains.
            st["gap_since_ms"] = None
        else:
            # A new hole remains beyond the flushed prefix: (re)arm the gap
            # timer from this delivery timestamp.
            st["gap_since_ms"] = now_ms

        return self._ingest_result(
            rid, eid, "delivered", st, emitted,
            evicted_records, self_dropped_records, post_terminal_discarded,
        )

    # ------------------------------------------------------------------ tick

    def tick(self, now_ms):
        validate_now_ms(now_ms, self.clock_ms)
        self.clock_ms = now_ms
        gap_aborted = []
        idle_reaped = []
        # Deterministic inspection order: ascending run_id.
        for rid in sorted(self.streams):
            st = self.streams[rid]
            if st["status"] != STATUS_ACTIVE:
                continue
            if (st["gap_since_ms"] is not None
                    and now_ms - st["gap_since_ms"] >= self.gap_timeout_ms):
                # Long-stuck hole: abort the gap stream and release buffers.
                st["status"] = STATUS_GAP_ABORTED
                st["buffer"].clear()
                st["gap_since_ms"] = None
                self.stats["gap_aborts"] += 1
                gap_aborted.append(rid)
            elif now_ms - st["last_activity_ms"] >= self.idle_timeout_ms:
                # No activity (and no heartbeat keep-alive) long enough: reap
                # the orphan stream.  Gap timeout takes precedence.
                st["status"] = STATUS_IDLE_REAPED
                st["buffer"].clear()
                st["gap_since_ms"] = None
                self.stats["idle_reaps"] += 1
                idle_reaped.append(rid)
        return {
            "op": "tick",
            "now_ms": now_ms,
            "gap_aborted": gap_aborted,
            "idle_reaped": idle_reaped,
        }

    # ----------------------------------------------------------------- drain

    def drain(self, max_items=None):
        items = self.queue.drain(max_items)
        return {"op": "drain", "drained": items, "remaining_queue": len(self.queue)}

    # -------------------------------------------------------------- snapshot

    def snapshot(self):
        stream_view = {}
        for rid, s in sorted(self.streams.items()):
            stream_view[rid] = {
                "status": s["status"],
                "next_seq": s["next_seq"],
                "buffered_seqs": sorted(s["buffer"].keys()),
                "terminal_kind": s["terminal_kind"],
                "gap_since_ms": s["gap_since_ms"],
                "last_activity_ms": s["last_activity_ms"],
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


def _build_config(case):
    cfg = case.get("config")
    if cfg is None:
        return dict(CONFIG_DEFAULTS)
    if not isinstance(cfg, dict):
        raise MuxSchemaError("case.config must be an object when provided")
    resolved = dict(CONFIG_DEFAULTS)
    for key in CONFIG_DEFAULTS:
        if key in cfg:
            value = cfg[key]
            if not strict_int(value) or value < 1:
                raise MuxSchemaError(f"config.{key} must be a strict int >= 1")
            resolved[key] = value
    return resolved


def _validate_action(action):
    if not isinstance(action, dict):
        raise MuxSchemaError(f"each action must be an object, got {type(action).__name__}")
    op = action.get("op")
    if op == "ingest":
        if "now_ms" not in action:
            raise MuxSchemaError("ingest action requires now_ms")
        if "event" not in action:
            raise MuxSchemaError("ingest action requires event")
    elif op == "tick":
        if "now_ms" not in action:
            raise MuxSchemaError("tick action requires now_ms")
    elif op == "drain":
        if "max_items" in action and action["max_items"] is not None:
            if not strict_int(action["max_items"]) or action["max_items"] < 1:
                raise MuxSchemaError("drain.max_items must be a strict int >= 1")
    elif op == "snapshot":
        pass
    else:
        raise MuxSchemaError(f"unsupported op: {op!r}")


def evaluate_case(case, default_name="case"):
    """Evaluate a multiplexer scenario case document.

    Returns a report dict.  Structural/protocol violations produce
    ``{"valid": False, "error": ..., "results": []}`` instead of raising.
    """
    name = (
        case["name"]
        if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"]
        else default_name
    )
    try:
        if not isinstance(case, dict):
            raise MuxSchemaError("case must be a JSON object")
        actions = case.get("actions")
        if not isinstance(actions, list) or not actions:
            raise MuxSchemaError("case must define a non-empty actions list")

        config = _build_config(case)
        mux = StreamMultiplexer(**config)

        results = []
        for action in actions:
            _validate_action(action)
            op = action["op"]
            if op == "ingest":
                results.append(mux.ingest(action["event"], action["now_ms"]))
            elif op == "tick":
                results.append(mux.tick(action["now_ms"]))
            elif op == "drain":
                results.append(mux.drain(action.get("max_items")))
            else:  # snapshot
                results.append(mux.snapshot())
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

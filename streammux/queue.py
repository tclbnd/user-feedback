"""Global bounded output queue with priority-targeted backpressure.

The queue is a FIFO buffer of normalized event dicts.  When it is full the
scheduler evicts the lowest-priority *queued* item that is strictly lower in
rank than the incoming event (ties broken by oldest FIFO position).  If every
queued item is at least as important as the newcomer, the newcomer itself is
dropped.  Critical / high priority traffic is therefore never crowded out by
low-priority telemetry.
"""

# Canonical priority ranks (lowest first).  Kept here so the queue module has
# no dependency on the engine; ``streammux.engine`` re-exports the same map.
PRIORITY_RANK = {"low": 0, "normal": 1, "high": 2, "critical": 3}

# Summary shape used for eviction / self-drop diagnostic records.
_SUMMARY_KEYS = ("run_id", "seq", "event_id", "priority")


def strict_int(value):
    """Return True only for real ``int`` values (``bool`` is rejected)."""
    return isinstance(value, int) and not isinstance(value, bool)


class PriorityOutputQueue:
    """Bounded FIFO output queue with priority-aware overflow policy."""

    def __init__(self, capacity=16):
        if not strict_int(capacity) or capacity < 1:
            raise ValueError("queue_capacity must be a strict int >= 1")
        self.capacity = capacity
        self._items = []
        self.enqueued_total = 0
        self.drained_total = 0
        self.backpressure_dropped = 0
        self.dropped_by_priority = {"low": 0, "normal": 0, "high": 0, "critical": 0}
        # Cumulative diagnostic logs of every backpressure decision.
        self.evicted_log = []
        self.self_dropped_log = []

    def __len__(self):
        return len(self._items)

    @staticmethod
    def _summary(event):
        return {key: event[key] for key in _SUMMARY_KEYS}

    def _count_drop(self, priority):
        self.backpressure_dropped += 1
        self.dropped_by_priority[priority] = self.dropped_by_priority.get(priority, 0) + 1

    def enqueue(self, event):
        """Append ``event``, applying targeted backpressure when full.

        Returns a ``(evicted, dropped_self)`` tuple where each element is either
        ``None`` or a diagnostic summary dict.  Exactly one of them is non-None
        when a loss decision happens; both are ``None`` on a clean append.
        """
        incoming_rank = PRIORITY_RANK[event["priority"]]

        if len(self._items) < self.capacity:
            self._items.append(event)
            self.enqueued_total += 1
            return None, None

        # Queue is full: find the cheapest victim strictly below the incoming
        # priority.  Iterating FIFO order and replacing only on a strictly
        # smaller rank makes the oldest item win rank ties.
        victim_index = None
        victim_rank = None
        for index, item in enumerate(self._items):
            rank = PRIORITY_RANK[item["priority"]]
            if rank >= incoming_rank:
                continue
            if victim_index is None or rank < victim_rank:
                victim_index = index
                victim_rank = rank

        if victim_index is not None:
            evicted_event = self._items.pop(victim_index)
            self._count_drop(evicted_event["priority"])
            summary = self._summary(evicted_event)
            self.evicted_log.append(summary)
            self._items.append(event)
            self.enqueued_total += 1
            return summary, None

        # Every queued item has priority >= incoming: sacrifice the newcomer.
        self._count_drop(event["priority"])
        summary = self._summary(event)
        self.self_dropped_log.append(summary)
        return None, summary

    def drain(self, max_items=None):
        if max_items is not None and (not strict_int(max_items) or max_items < 1):
            raise ValueError("drain max_items must be a strict int >= 1")
        count = len(self._items) if max_items is None else min(max_items, len(self._items))
        out = self._items[:count]
        del self._items[:count]
        self.drained_total += len(out)
        return out

    def summaries(self):
        return [
            {"run_id": e["run_id"], "seq": e["seq"], "event_id": e["event_id"],
             "kind": e["kind"], "priority": e["priority"]}
            for e in self._items
        ]

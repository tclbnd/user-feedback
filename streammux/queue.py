"""Global output queue for multiplexed stream events."""


class PriorityOutputQueue:
    """Bounded FIFO output queue."""

    def __init__(self, capacity=16):
        self.capacity = capacity
        self._items = []
        self.enqueued_total = 0
        self.drained_total = 0
        self.backpressure_dropped = 0
        self.dropped_by_priority = {"low": 0, "normal": 0, "high": 0, "critical": 0}

    def __len__(self):
        return len(self._items)

    def enqueue(self, event):
        evicted = None
        if len(self._items) >= self.capacity:
            old = self._items.pop(0)
            self.backpressure_dropped += 1
            self.dropped_by_priority[old["priority"]] += 1
            evicted = {"run_id": old["run_id"], "seq": old["seq"], "event_id": old["event_id"], "priority": old["priority"]}
        self._items.append(event)
        self.enqueued_total += 1
        return True, evicted, None

    def drain(self, max_items=None):
        count = len(self._items) if max_items is None else min(max_items, len(self._items))
        out = self._items[:count]
        del self._items[:count]
        self.drained_total += len(out)
        return out

    def summaries(self):
        return [
            {"run_id": e["run_id"], "seq": e["seq"], "event_id": e["event_id"], "kind": e["kind"], "priority": e["priority"]}
            for e in self._items
        ]

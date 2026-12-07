"""S-LoRA style paged replay.

Adapter weights and request KV cache share one fixed-size page pool.  The
simulation advances one scheduling round per tick:

1. decode every running request (one token each; KV pages grow across page
   boundaries and may trigger LRU weight eviction / preemption);
2. admit newly arrived requests, rejecting single-request oversize cases
   early (``capacity`` / ``batch``);
3. admit waiting requests under the queue ordering, the per-round batch
   token budget and the active-adapter concurrency limit, reclaiming pages
   with LRU eviction of idle adapter weights and priority/recency driven
   preemption of running requests (preempted requests resume later).

The public entry point is :func:`evaluate`, kept compatible with the
original one-request replay.
"""

from collections import OrderedDict


def pages(count, unit):
    """Return the number of fixed-size pages covering ``count`` units."""
    return (count + unit - 1) // unit


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _id_key(value):
    """Stable ordering key for request/adapter ids (strings in fixtures)."""
    if isinstance(value, int) and not isinstance(value, bool):
        return (0, value)
    return (1, str(value))


REQUIRED_CONFIG = (
    "total_pages",
    "page_size",
    "unit_weight",
    "tokens_per_page",
    "max_batch_tokens",
    "max_active_adapters",
)
OPTIONAL_CONFIG = ("aging", "max_ticks")


def parse_fixture(data):
    """Validate a decoded fixture.

    Returns ``(bundle, None)`` on success or ``(None, error_code)``.
    """
    if not isinstance(data, dict):
        return None, "BAD_FIXTURE"

    cfg = data.get("config")
    if not isinstance(cfg, dict) or any(
        key not in cfg or not _positive_int(cfg[key]) for key in REQUIRED_CONFIG
    ):
        return None, "BAD_CONFIG"
    for key in OPTIONAL_CONFIG:
        if key in cfg and not _positive_int(cfg[key]):
            return None, "BAD_CONFIG"

    adapters = data.get("adapters")
    if not isinstance(adapters, dict) or any(
        not isinstance(adapter_id, str) or not _positive_int(rank)
        for adapter_id, rank in adapters.items()
    ):
        return None, "BAD_CONFIG"

    raw_requests = data.get("requests")
    if not isinstance(raw_requests, list):
        return None, "BAD_FIXTURE"

    requests = []
    seen_ids = set()
    for raw in raw_requests:
        if not isinstance(raw, dict):
            return None, "BAD_REQUEST"
        rid = raw.get("id")
        if rid is None or isinstance(rid, bool) or not isinstance(rid, (str, int)):
            return None, "BAD_REQUEST"
        if rid in seen_ids:
            return None, "BAD_REQUEST"
        seen_ids.add(rid)

        adapter = raw.get("adapter")
        if not isinstance(adapter, str):
            return None, "BAD_REQUEST"

        arrival = raw.get("arrival")
        prompt = raw.get("prompt_tokens")
        max_new = raw.get("max_new_tokens")
        if not (isinstance(arrival, int) and not isinstance(arrival, bool) and arrival >= 0):
            return None, "BAD_REQUEST"
        if not _positive_int(prompt) or not _positive_int(max_new):
            return None, "BAD_REQUEST"

        priority = raw.get("priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool):
            return None, "BAD_REQUEST"

        requests.append(
            {
                "id": rid,
                "adapter": adapter,
                "arrival": arrival,
                "prompt_tokens": prompt,
                "max_new_tokens": max_new,
                "priority": priority,
            }
        )

    for req in requests:
        if req["adapter"] not in adapters:
            return None, "UNKNOWN_ADAPTER"

    bundle = {
        "config": cfg,
        "adapters": dict(adapters),
        "requests": requests,
    }
    return bundle, None


class Replay:
    """Round-by-round S-LoRA style paged scheduler."""

    def __init__(self, data):
        config = data["config"]
        self.total_pages = config["total_pages"]
        self.page_size = config["page_size"]
        self.unit_weight = config["unit_weight"]
        self.tokens_per_page = config["tokens_per_page"]
        self.max_batch_tokens = config["max_batch_tokens"]
        self.max_active_adapters = config["max_active_adapters"]
        self.aging = config.get("aging", 4)
        self.max_ticks = config.get("max_ticks", 1000)

        self.ranks = dict(data["adapters"])
        self.weight_pages = {
            adapter: pages(rank * self.unit_weight, self.page_size)
            for adapter, rank in self.ranks.items()
        }
        self.requests = list(data["requests"])
        self.by_id = {req["id"]: req for req in self.requests}

        # Per-request runtime state.
        self.state = {
            req["id"]: {"status": "future", "generated": 0} for req in self.requests
        }
        self.reason = {}
        self.first_admit_tick = {}
        self.admit_count = {req["id"]: 0 for req in self.requests}
        self.last_admit_tick = {}
        self.admit_seq = {}
        self._seq = 0

        # Pool state.  ``resident`` maps adapter id -> True while its weight
        # pages occupy the pool; ``kv_pages`` maps a running request to the
        # KV pages currently allocated for it.
        self.resident = OrderedDict()
        self.last_use = {}
        self.kv_pages = {}
        self.batch = []  # running request ids in admission (decode) order

        # Waiting queue (status == "waiting" records live here conceptually).
        self.queue = []
        # Request ids preempted during the current tick; they resume next
        # tick so a preemption cannot immediately thrash the same round.
        self.requeued = set()

        # Metrics accumulators.
        self.queue_delays = []
        self.admission_events = 0
        self.cache_hits = 0
        self.eviction_total = 0
        self.preemption_total = 0

        self.rows = []
        self.tick = 0
        self.row = None

    # ------------------------------------------------------------------ pool

    def kv_page_count(self, prompt_tokens, generated):
        return pages(prompt_tokens + generated, self.tokens_per_page)

    def adapter_pinned(self, adapter):
        """True if some running request currently uses ``adapter``."""
        for rid in self.batch:
            if self.state[rid]["status"] == "running" and self.by_id[rid]["adapter"] == adapter:
                return True
        return False

    def pinned_adapters(self):
        return {
            self.by_id[rid]["adapter"]
            for rid in self.batch
            if self.state[rid]["status"] == "running"
        }

    def used_pages(self):
        weight_used = sum(self.weight_pages[a] for a in self.resident)
        return weight_used + sum(self.kv_pages.values())

    def free_pages(self):
        return self.total_pages - self.used_pages()

    def _evict_adapter(self, adapter):
        del self.resident[adapter]
        self.row["evicted"].append(adapter)
        self.eviction_total += 1

    def _preempt_request(self, rid):
        """Swap a running request out of the pool; it resumes later."""
        st = self.state[rid]
        if st["status"] != "running":
            return
        self.kv_pages.pop(rid, None)
        if rid in self.batch:
            self.batch.remove(rid)
        st["status"] = "waiting"
        if rid not in self.queue:
            self.queue.append(rid)
        self.requeued.add(rid)
        self.row["preempted"].append(rid)
        self.preemption_total += 1

    def _lru_eviction_candidate(self, protect_adapter=None):
        idle = [
            adapter
            for adapter in self.resident
            if not self.adapter_pinned(adapter) and adapter != protect_adapter
        ]
        if not idle:
            return None
        # Least recently used first; equal-use ticks break by adapter id.
        idle.sort(key=lambda a: (self.last_use.get(a, -1), _id_key(a)))
        return idle[0]

    def _preemption_candidate(self, protect_rid=None):
        victims = [
            rid
            for rid in self.batch
            if self.state[rid]["status"] == "running" and rid != protect_rid
        ]
        if not victims:
            return None

        def key(rid):
            req = self.by_id[rid]
            # Lowest priority first; among equal priority the most recently
            # admitted request is chosen first; stable id tie-break.
            return (
                req["priority"],
                -self.last_admit_tick.get(rid, -1),
                _id_key(rid),
            )

        victims.sort(key=key)
        return victims[0]

    def reclaim(self, need_free, protect_adapter=None, protect_rid=None):
        """Reclaim pages until at least ``need_free`` pages are free.

        Idle adapter weights are recycled LRU first; when none remain,
        running requests are preempted per the priority/recency rule.
        Returns False only when no reclaimable resource is left.
        """
        guard = 0
        while self.free_pages() < need_free:
            guard += 1
            if guard > self.total_pages + len(self.requests) + 10:
                return False
            candidate = self._lru_eviction_candidate(protect_adapter)
            if candidate is not None:
                self._evict_adapter(candidate)
                continue
            victim = self._preemption_candidate(protect_rid)
            if victim is None:
                return False
            self._preempt_request(victim)
        return True

    # ----------------------------------------------------------------- round

    def run(self):
        for tick in range(self.max_ticks):
            if all(
                st["status"] in ("completed", "rejected")
                for st in self.state.values()
            ):
                break
            self.tick = tick
            self.requeued = set()
            self.row = {
                key: []
                for key in (
                    "admitted",
                    "decoded",
                    "completed",
                    "rejected",
                    "evicted",
                    "preempted",
                )
            }
            self.row["tick"] = tick
            self.row["ranks"] = {}

            self._decode_phase()
            self._grow_phase()
            self._arrival_phase()
            self._admission_phase()
            self._account_pages()
            self.rows.append(self.row)

        drained = all(
            st["status"] in ("completed", "rejected") for st in self.state.values()
        )
        return self._report(drained)

    def report(self):
        """Compatibility alias for the original ``Replay.report`` API."""
        return self.run()

    def _decode_phase(self):
        # Every request in the running batch advances exactly one token.
        for rid in list(self.batch):
            st = self.state[rid]
            if st["status"] != "running":
                continue
            req = self.by_id[rid]
            adapter = req["adapter"]

            st["generated"] += 1
            self.row["decoded"].append(rid)
            rank = self.ranks[adapter]
            self.row["ranks"][rank] = self.row["ranks"].get(rank, 0) + 1
            self.last_use[adapter] = self.tick

            if st["generated"] >= req["max_new_tokens"]:
                st["status"] = "completed"
                self.row["completed"].append(rid)
                self.kv_pages.pop(rid, None)
                if rid in self.batch:
                    self.batch.remove(rid)

    def _grow_phase(self):
        # Sequences crossing a KV page boundary need new pages; reclaim
        # (LRU weight eviction / preemption) if the pool is full.
        for rid in list(self.batch):
            st = self.state[rid]
            if st["status"] != "running":
                continue
            req = self.by_id[rid]
            need_kv = self.kv_page_count(req["prompt_tokens"], st["generated"])
            have_kv = self.kv_pages.get(rid, 0)
            if need_kv <= have_kv:
                continue
            delta = need_kv - have_kv
            if self.reclaim(delta, protect_rid=rid):
                self.kv_pages[rid] = need_kv
            else:
                # The sequence can no longer be resident as it grows;
                # preempt it and resume it in a later round.
                self._preempt_request(rid)

    def _arrival_phase(self):
        for req in self.requests:  # fixture order keeps arrival events stable
            if req["arrival"] != self.tick:
                continue
            rid = req["id"]
            st = self.state[rid]
            if st["status"] != "future":
                continue

            weight_need = self.weight_pages[req["adapter"]]
            initial_kv = self.kv_page_count(req["prompt_tokens"], 0)
            if weight_need + initial_kv > self.total_pages:
                st["status"] = "rejected"
                self.reason[rid] = "capacity"
                self.row["rejected"].append(rid)
            elif req["prompt_tokens"] > self.max_batch_tokens:
                st["status"] = "rejected"
                self.reason[rid] = "batch"
                self.row["rejected"].append(rid)
            else:
                st["status"] = "waiting"
                self.queue.append(rid)

    def _normal_key(self, rid):
        req = self.by_id[rid]
        adapter = req["adapter"]
        # Cached (resident) weight pages contribute zero to the uncached
        # component; cold adapters are ordered by their page count.
        uncached = 0 if adapter in self.resident else self.weight_pages[adapter]
        return (
            -req["priority"],
            uncached,
            req["arrival"],
            _id_key(rid),
        )

    def _waiting_rids(self):
        return [
            rid
            for rid in self.queue
            if self.state[rid]["status"] == "waiting" and rid not in self.requeued
        ]

    def _select_head(self):
        """Select the next admission head.

        Aged waiting requests have strict priority and are ordered by
        ``(arrival, id)``; otherwise the normal queue ordering applies.
        Returns ``(rid, "aging"|"normal")`` or ``(None, None)``.
        """
        waiting = self._waiting_rids()
        if not waiting:
            return None, None
        aged = [
            rid
            for rid in waiting
            if self.tick - self.by_id[rid]["arrival"] >= self.aging
        ]
        if aged:
            aged.sort(key=lambda rid: (self.by_id[rid]["arrival"], _id_key(rid)))
            return aged[0], "aging"
        waiting.sort(key=self._normal_key)
        return waiting[0], "normal"

    def _admission_phase(self):
        # Decode tokens of this round already consume batch budget.
        budget_left = self.max_batch_tokens - len(self.row["decoded"])

        while True:
            rid, _mode = self._select_head()
            if rid is None:
                return
            req = self.by_id[rid]
            first = self.admit_count[rid] == 0
            cost = req["prompt_tokens"] if first else 1

            if cost > budget_left:
                # Head-of-line blocking by the per-round batch token budget.
                return

            pinned = self.pinned_adapters()
            if (
                req["adapter"] not in pinned
                and len(pinned) >= self.max_active_adapters
            ):
                # Head-of-line blocking by the active-adapter concurrency cap.
                return

            if not self._admit_one(rid):
                # Page reclamation could not secure the footprint; stop.
                return

            budget_left -= cost
            self.row["admitted"].append(rid)

    def _admit_one(self, rid):
        req = self.by_id[rid]
        adapter = req["adapter"]
        st = self.state[rid]

        was_resident = adapter in self.resident
        weight_need = 0 if was_resident else self.weight_pages[adapter]
        kv_need = self.kv_page_count(req["prompt_tokens"], st["generated"])
        need_pages = weight_need + kv_need

        if self.free_pages() < need_pages:
            # reclaim() guarantees at least ``need_pages`` free pages.
            if not self.reclaim(need_pages, protect_adapter=adapter):
                return False

        if not was_resident:
            self.resident[adapter] = True
        self.last_use[adapter] = self.tick
        self.kv_pages[rid] = kv_need

        st["status"] = "running"
        if rid not in self.batch:
            self.batch.append(rid)
        if rid in self.queue:
            self.queue.remove(rid)

        self.admit_count[rid] += 1
        self.admission_events += 1
        self.last_admit_tick[rid] = self.tick
        self.admit_seq[rid] = self._seq
        self._seq += 1
        if self.first_admit_tick.get(rid) is None:
            self.first_admit_tick[rid] = self.tick
            self.queue_delays.append(self.tick - req["arrival"])
        if was_resident:
            self.cache_hits += 1
        return True

    def _account_pages(self):
        kv = sum(self.kv_pages.values())
        adapters_pages = sum(self.weight_pages[a] for a in self.resident)
        used = kv + adapters_pages
        self.row["pages"] = {
            "used": used,
            "kv": kv,
            "adapters": adapters_pages,
            "utilization": used / self.total_pages,
        }
        self.row["resident"] = sorted(self.resident.keys(), key=_id_key)
        self.row["pinned"] = sorted(self.pinned_adapters(), key=_id_key)

    def _request_report(self):
        report = {}
        for req in self.requests:
            rid = req["id"]
            st = self.state[rid]
            entry = {"status": st["status"], "generated": st["generated"]}
            if st["status"] == "rejected":
                entry["reason"] = self.reason[rid]
            report[rid] = entry
        return report

    def _metrics(self):
        delays = self.queue_delays
        admissions = self.admission_events
        return {
            "avg_queue_delay": sum(delays) / len(delays) if delays else 0,
            "cache_hit_rate": self.cache_hits / admissions if admissions else 0,
            "evictions": self.eviction_total,
            "preemptions": self.preemption_total,
        }

    def _report(self, drained):
        result = {
            "ticks": self.rows,
            "requests": self._request_report(),
            "metrics": self._metrics(),
        }
        if not drained:
            result["error"] = {"code": "TICK_LIMIT"}
        return result


def evaluate(data):
    """Validate ``data`` and run the replay; returns the JSON-serialisable report."""
    bundle, code = parse_fixture(data)
    if code is not None:
        return {"error": {"code": code}}
    try:
        replay = Replay(bundle)
        return replay.run()
    except (KeyError, TypeError, ZeroDivisionError, ValueError):
        return {"error": {"code": "BAD_FIXTURE"}}

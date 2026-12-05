"""Upstream load balancer router.

Implements four cooperating pieces described in the repository spec:

* Nginx-style smooth weighted round-robin (SWRR) with effective-weight decay;
* passive health checks with threshold-based ejection, cooling and a
  half-open probe (circuit breaker closed -> open -> half-open -> closed);
* primary -> backup -> panic fallback tiers, manually removed peers excluded;
* Maglev consistent-hash lookup tables built per eligible peer set so that
  adding/removing a node only remaps the keys that used to land on it.
"""
from __future__ import annotations

import hashlib


class RouterSchemaError(ValueError):
    """Raised when backend or routing schema is invalid."""


def _strict_positive_int(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RouterSchemaError(f"{field} must be a positive strict integer")
    return value


def _strict_nonneg_int(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RouterSchemaError(f"{field} must be a non-negative strict integer")
    return value


def _strict_bool(value, field):
    if not isinstance(value, bool):
        raise RouterSchemaError(f"{field} must be a strict boolean")
    return value


def _is_prime(number):
    if number < 2:
        return False
    if number % 2 == 0:
        return number == 2
    divisor = 3
    while divisor * divisor <= number:
        if number % divisor == 0:
            return False
        divisor += 2
    return True


def _sha256_u64(text):
    """First 8 bytes of SHA-256 interpreted as a big-endian unsigned integer."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


class UpstreamRouter:
    def __init__(
        self,
        backends: list[dict],
        algorithm: str = "swrr",
        max_fails: int = 3,
        fail_timeout: int = 30,
        table_size: int = 101,
    ):
        if algorithm not in ("swrr", "maglev"):
            raise RouterSchemaError(f"unsupported algorithm: {algorithm!r}")
        self.algorithm = algorithm
        self.max_fails = _strict_positive_int(max_fails, "max_fails")
        self.fail_timeout = _strict_positive_int(fail_timeout, "fail_timeout")
        table_size = _strict_positive_int(table_size, "table_size")
        if table_size < 7 or not _is_prime(table_size):
            raise RouterSchemaError("table_size must be a prime number >= 7")
        self.table_size = table_size

        if not isinstance(backends, list) or not backends:
            raise RouterSchemaError("backends must be a non-empty list")
        self._peers = []
        seen_ids = set()
        for backend in backends:
            if not isinstance(backend, dict):
                raise RouterSchemaError("each backend must be an object")
            peer_id = backend.get("id")
            if not isinstance(peer_id, str) or not peer_id or peer_id.strip() != peer_id:
                raise RouterSchemaError(
                    "backend id must be a unique non-empty string without whitespace"
                )
            if peer_id in seen_ids:
                raise RouterSchemaError(f"duplicate backend id: {peer_id}")
            seen_ids.add(peer_id)
            weight = backend.get("weight", 1)
            _strict_positive_int(weight, "weight")
            self._peers.append({
                "id": peer_id,
                "weight": weight,
                "backup": _strict_bool(backend.get("backup", False), "backup"),
                "down": _strict_bool(backend.get("down", False), "down"),
                # SWRR bookkeeping.
                "effective_weight": weight,
                "current_weight": 0,
                # Passive circuit-breaker bookkeeping.
                "fail_count": 0,
                "last_fail_at": None,
                "ejected_until": None,
            })
        self._peers_by_id = {peer["id"]: peer for peer in self._peers}
        # Maglev lookup tables cached by the exact eligible peer-id tuple.
        self._tables = {}

    # ------------------------------------------------------------------ utils
    def _require_peer(self, event, action):
        peer_id = event.get("backend")
        if not isinstance(peer_id, str) or not peer_id:
            raise RouterSchemaError(f"{action} requires a backend id string")
        peer = self._peers_by_id.get(peer_id)
        if peer is None:
            raise RouterSchemaError(f"unknown backend: {peer_id}")
        return peer

    def _is_open(self, peer, now):
        """True while the cooling ejection is still active."""
        return peer["ejected_until"] is not None and now < peer["ejected_until"]

    def _is_eligible(self, peer, now):
        """Manually removed and fully-open peers never receive traffic."""
        return not peer["down"] and not self._is_open(peer, now)

    # ------------------------------------------------------------- SWRR core
    def _swrr_pick(self, peers, now):
        """Nginx smooth weighted round-robin over the given candidate pool."""
        ordered = sorted(peers, key=lambda peer: peer["id"])
        total = 0
        best = None
        for peer in ordered:
            effective = peer["effective_weight"]
            half_open = (peer["ejected_until"] is not None
                         and now >= peer["ejected_until"])
            if effective <= 0 and not half_open:
                # Nginx skips peers whose effective weight has decayed to 0,
                # but a half-open peer must still receive its single probe.
                continue
            step = effective if effective > 0 else 1
            peer["current_weight"] += step
            total += step
            # Strict greater-than keeps the smallest id when weights tie.
            if best is None or peer["current_weight"] > best["current_weight"]:
                best = peer
        if best is None:
            # Panic tier can contain peers all decayed to weight 0: fall back
            # to deterministic id ordering instead of returning no peer.
            best = ordered[0]
            best["current_weight"] += 1
            total = 1
        best["current_weight"] -= total
        return best

    # ----------------------------------------------------------- Maglev core
    def _maglev_table(self, peers):
        """Build (or reuse) a weighted Maglev table for this exact peer set.

        Each backend contributes ``weight`` deterministic virtual replicas.
        Every replica owns an independent permutation built with the documented
        ``h1``/``h2`` SHA-256 recipe applied to ``"<id>#<replica>"``. A slot is
        assigned to the replica that reaches it in the fewest probes, ties
        broken by (id, replica). Because a replica's probe counts depend only
        on its own identity, adding or removing a physical node changes exactly
        the slots owned by that node's replicas -- no collateral cache misses.
        """
        ids = tuple(sorted(peer["id"] for peer in peers))
        cached = self._tables.get(ids)
        if cached is not None:
            return cached
        size = self.table_size
        replicas = []
        for peer_id in ids:
            peer = self._peers_by_id[peer_id]
            for replica in range(peer["weight"]):
                tag = f"{peer_id}#{replica}"
                offset = _sha256_u64("h1:" + tag) % size
                skip = _sha256_u64("h2:" + tag) % (size - 1) + 1
                probe_at_slot = [0] * size
                for probe in range(size):
                    probe_at_slot[(offset + probe * skip) % size] = probe
                replicas.append((peer_id, replica, probe_at_slot))
        table = [None] * size
        for slot in range(size):
            best_owner = None
            best_probe = None
            best_key = None
            for owner, replica, probe_at_slot in replicas:
                probe = probe_at_slot[slot]
                tie_key = (owner, replica)
                if (best_probe is None or probe < best_probe
                        or (probe == best_probe and tie_key < best_key)):
                    best_owner = owner
                    best_probe = probe
                    best_key = tie_key
            table[slot] = best_owner
        self._tables[ids] = table
        return table

    def _maglev_pick(self, peers, key):
        table = self._maglev_table(peers)
        slot = _sha256_u64(key) % self.table_size
        return self._peers_by_id[table[slot]]

    # -------------------------------------------------------------- routing
    def _dispatch(self, peers, event, tier, panic, now):
        if self.algorithm == "swrr":
            peer = self._swrr_pick(peers, now)
        else:
            peer = self._maglev_pick(peers, event["key"])
        return {
            "action": "route",
            "backend": peer["id"],
            "tier": tier,
            "panic": panic,
        }

    def _route(self, event, now):
        if self.algorithm == "maglev":
            key = event.get("key")
            if not isinstance(key, str) or not key:
                raise RouterSchemaError("maglev route requires a non-empty string key")
        primary = [peer for peer in self._peers
                   if not peer["backup"] and self._is_eligible(peer, now)]
        if primary:
            return self._dispatch(primary, event, "primary", False, now)
        backup = [peer for peer in self._peers
                  if peer["backup"] and self._is_eligible(peer, now)]
        if backup:
            return self._dispatch(backup, event, "backup", False, now)
        # Panic fallback: every peer that is not manually removed, circuits
        # ignored, so a total outage still serves traffic deterministically.
        panic_pool = [peer for peer in self._peers if not peer["down"]]
        if not panic_pool:
            return {"action": "route", "backend": None, "tier": "none", "panic": True}
        return self._dispatch(panic_pool, event, "panic", True, now)

    # ------------------------------------------------------- health events
    def _report_failure(self, event, now):
        peer = self._require_peer(event, "report_failure")
        ejected_until = peer["ejected_until"]
        if ejected_until is not None and now >= ejected_until:
            # Half-open probe failed: one strike re-opens the circuit and the
            # cooling window starts over.
            peer["fail_count"] = self.max_fails
            peer["effective_weight"] = max(0, peer["effective_weight"] - 1)
            peer["ejected_until"] = now + self.fail_timeout
            peer["last_fail_at"] = now
        elif ejected_until is not None:
            # A failure reported while still open re-arms the cooling window.
            peer["ejected_until"] = now + self.fail_timeout
            peer["last_fail_at"] = now
        else:
            # Closed state. A stale counter after a full cooling period
            # (without any success) is treated as a fresh start.
            if (peer["fail_count"] > 0 and peer["last_fail_at"] is not None
                    and now - peer["last_fail_at"] >= self.fail_timeout):
                peer["fail_count"] = 0
                peer["effective_weight"] = peer["weight"]
            peer["fail_count"] += 1
            peer["last_fail_at"] = now
            peer["effective_weight"] = max(0, peer["effective_weight"] - 1)
            if peer["fail_count"] >= self.max_fails:
                peer["ejected_until"] = now + self.fail_timeout
        return {
            "action": "report_failure",
            "backend": peer["id"],
            "fail_count": peer["fail_count"],
            "effective_weight": peer["effective_weight"],
            "ejected_until": peer["ejected_until"],
        }

    def _report_success(self, event):
        peer = self._require_peer(event, "report_success")
        # Success (including a passing half-open probe) fully closes the circuit.
        peer["fail_count"] = 0
        peer["last_fail_at"] = None
        peer["ejected_until"] = None
        if peer["effective_weight"] < peer["weight"]:
            peer["effective_weight"] += 1
        return {
            "action": "report_success",
            "backend": peer["id"],
            "effective_weight": peer["effective_weight"],
        }

    def _set_down(self, event):
        peer = self._require_peer(event, "set_down")
        peer["down"] = _strict_bool(event.get("down"), "down")
        return {
            "action": "set_down",
            "backend": peer["id"],
            "down": peer["down"],
        }

    def handle(self, event: dict) -> dict:
        if not isinstance(event, dict):
            raise RouterSchemaError("event must be an object")
        action = event.get("action")
        now = _strict_nonneg_int(event.get("now"), "now")
        if action == "route":
            return self._route(event, now)
        if action == "report_failure":
            return self._report_failure(event, now)
        if action == "report_success":
            return self._report_success(event)
        if action == "set_down":
            return self._set_down(event)
        raise RouterSchemaError(f"unsupported action: {action!r}")


def replay_routing(backends, events, algorithm="swrr", max_fails=3,
                   fail_timeout=30, table_size=101) -> dict:
    if not isinstance(events, list):
        raise RouterSchemaError("events must be a list")
    router = UpstreamRouter(
        backends,
        algorithm=algorithm,
        max_fails=max_fails,
        fail_timeout=fail_timeout,
        table_size=table_size,
    )
    return {"op": "replay", "events": [router.handle(event) for event in events]}


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) \
            or not payload["name"].strip():
        raise RouterSchemaError("invalid case name")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise RouterSchemaError("operations must be non-empty list")
    results = []
    for item in operations:
        if not isinstance(item, dict) or item.get("op") != "replay":
            raise RouterSchemaError("unsupported op")
        backends = item.get("backends")
        if not isinstance(backends, list) or not backends:
            raise RouterSchemaError("backends must be a non-empty list")
        events = item.get("events")
        if not isinstance(events, list):
            raise RouterSchemaError("events must be a list")
        # Strict validation of the optional knobs; deep backend/event checks
        # happen inside UpstreamRouter/handle.
        algorithm = item.get("algorithm", "swrr")
        if algorithm not in ("swrr", "maglev"):
            raise RouterSchemaError(f"unsupported algorithm: {algorithm!r}")
        max_fails = _strict_positive_int(item.get("max_fails", 3), "max_fails")
        fail_timeout = _strict_positive_int(item.get("fail_timeout", 30), "fail_timeout")
        table_size = item.get("table_size", 101)
        _strict_positive_int(table_size, "table_size")
        if table_size < 7 or not _is_prime(table_size):
            raise RouterSchemaError("table_size must be a prime number >= 7")
        results.append(replay_routing(
            backends,
            events,
            algorithm=algorithm,
            max_fails=max_fails,
            fail_timeout=fail_timeout,
            table_size=table_size,
        ))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}

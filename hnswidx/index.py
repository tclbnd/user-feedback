"""HNSW hierarchical navigable small world graph index.

Implements the construction (Algorithms 1-4) and search (Algorithm 5)
described in Malkov & Yashunin (2018), including per-layer degree limits
(layer 0: 2*m, upper layers: m), heuristic neighbour selection and
tombstone based soft deletion that keeps graph connectivity intact.
"""

import heapq
import math
from bisect import insort


def _dist(a, b, metric):
    """Distance between two vectors.

    l2 is Euclidean distance and cosine is 1 - cos_sim with a distance of
    1.0 whenever either vector is the zero vector.
    """
    if metric == "l2":
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 1.0
    return 1.0 - sum(x * y for x, y in zip(a, b)) / (na * nb)


class HNSWIndex:
    """Layered HNSW index over arbitrary-dimensional finite vectors."""

    def __init__(self, dim, metric, m, ef_construction, select_mode="heuristic",
                 keep_pruned=True):
        self.dim = dim
        self.metric = metric
        self.m = m
        self.ef_construction = ef_construction
        self.select_mode = select_mode
        self.keep_pruned = keep_pruned
        self.vectors = {}
        self.deleted = set()
        # layers[level] is a dict node_id -> list of neighbour ids.  Layer 0
        # always exists in an HNSW graph, even before the first insertion.
        self.layers = {0: {}}
        self.entry_point = None
        self.max_level = -1

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _max_degree(self, level):
        """Maximum out-degree for a layer (Algorithm 1: M_max)."""
        return 2 * self.m if level == 0 else self.m

    def _layer(self, level):
        return self.layers.setdefault(level, {})

    def _ensure_node(self, level, node_id):
        layer = self._layer(level)
        layer.setdefault(node_id, [])
        return layer

    def _add_edge(self, level, a, b):
        """Add a bidirectional edge in a layer if not already present."""
        layer = self._layer(level)
        if a not in layer or b not in layer:
            return
        if b not in layer[a]:
            layer[a].append(b)
        if a not in layer[b]:
            layer[b].append(a)

    def _select_neighbors(self, owner_id, candidates, m):
        """Select at most m neighbours from a sorted candidate list.

        candidates is a list of (distance_to_owner, node_id) tuples already
        ordered by (distance, node_id).  Implements SELECT-NEIGHBORS-SIMPLE
        (Algorithm 3) or SELECT-NEIGHBORS-HEURISTIC (Algorithm 4).
        """
        if self.select_mode == "simple":
            return [nid for _, nid in candidates[:m]]

        selected = []
        pruned = []
        for d, nid in candidates:
            if len(selected) >= m:
                break
            # Heuristic: keep e only when it is closer to the owner than to
            # any already selected neighbour (i.e. it adds a new direction).
            diverse = True
            nid_vec = self.vectors[nid]
            for chosen in selected:
                if _dist(nid_vec, self.vectors[chosen], self.metric) < d:
                    diverse = False
                    break
            if diverse:
                selected.append(nid)
            else:
                pruned.append((d, nid))

        if self.keep_pruned and len(selected) < m:
            for _, nid in sorted(pruned, key=lambda item: (item[0], item[1])):
                if len(selected) >= m:
                    break
                selected.append(nid)
        return selected

    def _prune(self, level, owner_id):
        """Shrink owner_id's neighbour list to the layer degree cap."""
        cap = self._max_degree(level)
        layer = self.layers.get(level)
        if layer is None:
            return
        neighbors = layer.get(owner_id, [])
        if len(neighbors) <= cap:
            return
        owner_vec = self.vectors[owner_id]
        candidates = sorted(
            ((_dist(owner_vec, self.vectors[nb], self.metric), nb)
             for nb in neighbors),
            key=lambda item: (item[0], item[1]),
        )
        selected = self._select_neighbors(owner_id, candidates, cap)
        kept = set(selected)
        for other in neighbors:
            if other not in kept:
                other_list = layer.get(other)
                if other_list is not None and owner_id in other_list:
                    other_list.remove(owner_id)
        layer[owner_id] = list(selected)

    def _search_layer(self, query, entry_ids, ef, level, include_deleted=True):
        """Algorithm 2: greedy best-first search of one layer.

        Candidates are always expanded regardless of tombstone state so that
        deleted nodes can act as bridges.  When include_deleted is false only
        live nodes are kept in the returned result set, but tombstoned nodes
        are still traversed.

        Returns a list of (distance, node_id) sorted ascending; ties on
        distance are broken by ascending node_id.
        """
        layer = self.layers.get(level)
        if not layer:
            return []

        visited = set()
        candidates = []
        results = []  # sorted ascending, size <= ef, only qualifying nodes

        def qualifies(node_id):
            return include_deleted or node_id not in self.deleted

        def offer_results(d, node_id):
            if not qualifies(node_id):
                return
            if len(results) < ef:
                insort(results, (d, node_id))
            elif (d, node_id) < results[-1]:
                insort(results, (d, node_id))
                results.pop()

        for entry in entry_ids:
            if entry not in layer or entry in visited:
                continue
            visited.add(entry)
            d = _dist(query, self.vectors[entry], self.metric)
            heapq.heappush(candidates, (d, entry))
            offer_results(d, entry)

        while candidates:
            d, current = heapq.heappop(candidates)
            if results and len(results) >= ef and d > results[-1][0]:
                break
            for nb in layer.get(current, []):
                if nb in visited:
                    continue
                visited.add(nb)
                nd = _dist(query, self.vectors[nb], self.metric)
                heapq.heappush(candidates, (nd, nb))
                offer_results(nd, nb)
        return results

    # ------------------------------------------------------------------
    # public operations
    # ------------------------------------------------------------------
    def insert(self, node_id, vector, level):
        if len(vector) != self.dim:
            return {
                "op": "insert", "ok": False, "error_code": "DIM_MISMATCH",
                "node_id": node_id, "level": None,
                "entry_point": self.entry_point, "max_level": self.max_level,
            }
        if node_id in self.vectors:
            return {
                "op": "insert", "ok": False, "error_code": "NODE_EXISTS",
                "node_id": node_id, "level": None,
                "entry_point": self.entry_point, "max_level": self.max_level,
            }

        vec = [float(x) for x in vector]
        self.vectors[node_id] = vec

        if self.entry_point is None:
            for lc in range(level + 1):
                self._ensure_node(lc, node_id)
            self.entry_point = node_id
            self.max_level = level
            return {
                "op": "insert", "ok": True, "error_code": None,
                "node_id": node_id, "level": level,
                "entry_point": self.entry_point, "max_level": self.max_level,
            }

        ep = self.entry_point
        old_max = self.max_level

        # Algorithm 1 step 1: greedy descent with ef=1 down to level + 1.
        if level < old_max:
            for lc in range(old_max, level, -1):
                found = self._search_layer(vec, [ep], 1, lc, include_deleted=True)
                if not found:
                    break
                ep = found[0][1]

        # Algorithm 1 step 2: build edges from min(level, max_level) down to 0.
        # The number of neighbours selected for the new node follows the
        # per-layer degree cap (README: layer 0 is 2*m, upper layers m);
        # overflowing existing neighbours are re-selected with the same cap.
        top = min(level, old_max)
        for lc in range(top, -1, -1):
            self._ensure_node(lc, node_id)
            found = self._search_layer(
                vec, [ep], self.ef_construction, lc, include_deleted=True
            )
            cap = self._max_degree(lc)
            selected = self._select_neighbors(node_id, found, cap)
            for nb in selected:
                self._add_edge(lc, node_id, nb)
                if len(self.layers[lc][nb]) > cap:
                    self._prune(lc, nb)
            if found:
                ep = found[0][1]

        # Algorithm 1 step 3: expose the node on layers above the previous
        # max level and, when needed, promote it to the entry point.
        if level > old_max:
            for lc in range(old_max + 1, level + 1):
                self._ensure_node(lc, node_id)
            self.entry_point = node_id
            self.max_level = level

        return {
            "op": "insert", "ok": True, "error_code": None,
            "node_id": node_id, "level": level,
            "entry_point": self.entry_point, "max_level": self.max_level,
        }

    def delete(self, node_id):
        if node_id not in self.vectors or node_id in self.deleted:
            return {
                "op": "delete", "ok": True, "error_code": None,
                "node_id": node_id, "deleted": False,
            }
        # Soft deletion: mark as tombstone and deliberately keep every graph
        # edge so that navigation through the node remains possible.
        self.deleted.add(node_id)
        return {
            "op": "delete", "ok": True, "error_code": None,
            "node_id": node_id, "deleted": True,
        }

    def search(self, query, k, ef_search):
        if len(query) != self.dim:
            return {
                "op": "search", "ok": False, "error_code": "DIM_MISMATCH",
                "hits": None,
            }
        q = [float(x) for x in query]

        hits = []
        if self.entry_point is not None:
            ep = self.entry_point
            # Algorithm 5 step 1: descend with ef=1 through the upper layers.
            for lc in range(self.max_level, 0, -1):
                found = self._search_layer(q, [ep], 1, lc, include_deleted=True)
                if not found:
                    break
                ep = found[0][1]

            # Algorithm 5 step 2: extended search on layer 0 collecting up to
            # max(ef_search, k) live candidates while still traversing
            # tombstones.  Finally return the k closest live nodes.
            ef = max(ef_search, k)
            found = self._search_layer(q, [ep], ef, 0, include_deleted=False)
            hits = [
                {"node_id": nid, "distance": round(dist, 6)}
                for dist, nid in found[:k]
            ]

        return {
            "op": "search", "ok": True, "error_code": None, "hits": hits,
        }

    def inspect(self):
        return {
            "op": "inspect",
            "ok": True,
            "error_code": None,
            "entry_point": self.entry_point,
            "max_level": self.max_level,
            "active_count": len(self.vectors) - len(self.deleted),
            "deleted_count": len(self.deleted),
            "layers": {
                str(level): {
                    nid: sorted(nbs)
                    for nid, nbs in sorted(adjacency.items())
                }
                for level, adjacency in sorted(self.layers.items())
            },
        }


def run_scenario(dim, metric, m, ef_construction, select_mode, keep_pruned, operations):
    idx = HNSWIndex(dim, metric, m, ef_construction,
                    select_mode=select_mode, keep_pruned=keep_pruned)
    out = []
    for item in operations:
        op = item["op"]
        if op == "insert":
            out.append(idx.insert(item["node_id"], item["vector"], item["level"]))
        elif op == "delete":
            out.append(idx.delete(item["node_id"]))
        elif op == "search":
            out.append(idx.search(item["query"], item["k"], item["ef_search"]))
        elif op == "inspect":
            out.append(idx.inspect())
    return out

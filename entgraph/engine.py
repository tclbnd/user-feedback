"""Knowledge-graph entity merging backed by a replayable merge journal.

Equivalence semantics follow OWL 2 RDF-Based Semantics §5.10 (``owl:sameAs``):
accepted ``same_as`` assertions form an equivalence relation (reflexive,
symmetric and transitive).  The merge journal is append-only: every accepted
``same_as`` op becomes a merge record carrying its pairs, and a ``split`` op
withdraws one record.  Equivalence classes are always rebuilt by replaying
the still-active records through a union-find, so a withdrawal of one link
in a chain neither leaves stale pointers nor drops the other confirmed
associations.
"""
import json

DEFAULT_QUERY_K = 2
MAX_QUERY_K = 6

ALREADY_SPLIT = "ALREADY_SPLIT"
DEPTH_LIMIT = "DEPTH_LIMIT"
DUPLICATE_MERGE_ID = "DUPLICATE_MERGE_ID"
TYPE_CONFLICT = "TYPE_CONFLICT"
UNKNOWN_ENTITY = "UNKNOWN_ENTITY"
UNKNOWN_MERGE_ID = "UNKNOWN_MERGE_ID"


class GraphError(ValueError):
    """Invalid input document."""


def load_graph(doc):
    if not isinstance(doc, dict) or not doc.get("name") or not doc.get("entities"):
        raise GraphError("expected a named graph with entities")
    types = {row["entity_id"]: row["type"] for row in doc["entities"]}
    edges = [(row["src"], row["rel"], row["dst"]) for row in doc.get("edges", [])]
    for src, _, dst in edges:
        if src not in types or dst not in types:
            raise GraphError("edge references an unknown entity")
    return types, edges


def equivalence_canonical(types, records):
    """Replay merge records with union-find.

    ``records`` is an iterable of mappings containing ``pairs`` (sequences of
    ``[left, right]``).  Returns ``canonical`` mapping every entity id to the
    canonical id of its equivalence class, which is the minimum id in the
    class (README: 规范 ID 为类内最小 ID).
    """
    parent = {ident: ident for ident in types}

    def find(ident):
        root = ident
        while parent[root] != root:
            root = parent[root]
        while parent[ident] != ident:
            nxt = parent[ident]
            parent[ident] = root
            ident = nxt
        return root

    def union(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for record in records:
        for left, right in record["pairs"]:
            union(left, right)

    groups = {}
    for ident in types:
        groups.setdefault(find(ident), []).append(ident)

    canonical = {}
    for members in groups.values():
        canonical_id = min(members)
        for member in members:
            canonical[member] = canonical_id
    return canonical


def redirected_edges(edges, canonical):
    """Redirect every edge endpoint to its canonical equivalence id."""
    return sorted(
        (canonical.get(src, src), rel, canonical.get(dst, dst))
        for src, rel, dst in edges
    )


def _attribute_rank(record):
    # README: 属性取最大的 (updated_at, priority, entity_id)。
    return (record["updated_at"], record.get("priority", 0), record["entity_id"])


def entity_rows(types, attributes, canonical):
    members, fields = {}, {}
    for ident in sorted(types):
        root = canonical.get(ident, ident)
        members.setdefault(root, []).append(ident)
    for record in attributes:
        ident = record["entity_id"]
        root = canonical.get(ident, ident)
        slot = fields.setdefault(root, {})
        key = record["key"]
        rank = _attribute_rank(record)
        previous = slot.get(key)
        if previous is None or rank > previous["_rank"]:
            slot[key] = {
                "value": record["value"],
                "source": ident,
                "updated_at": record["updated_at"],
                "_rank": rank,
            }
    rows = []
    for root in sorted(members):
        attrs = {}
        for key, entry in fields.get(root, {}).items():
            attrs[key] = {
                "value": entry["value"],
                "source": entry["source"],
                "updated_at": entry["updated_at"],
            }
        rows.append({
            "entity_id": root,
            "type": types[root],
            "members": members[root],
            "attributes": attrs,
        })
    return rows


def edge_rows(edges, canonical):
    """Build canonical edges, dropping self loops and duplicate triples.

    Returns ``(rows, self_loops_dropped, duplicate_edges_dropped)`` where the
    counters count redirected triples removed at each stage.
    """
    redirected = redirected_edges(edges, canonical)
    self_loops = [triple for triple in redirected if triple[0] == triple[2]]
    connected = [triple for triple in redirected if triple[0] != triple[2]]
    unique = sorted(set(connected))
    duplicate_dropped = len(connected) - len(unique)
    rows = [{"src": src, "rel": rel, "dst": dst} for src, rel, dst in unique]
    return rows, len(self_loops), duplicate_dropped


def query_one(index, op, canonical, edges):
    """BFS over the canonical merged graph up to depth ``k``.

    ``rels`` is an optional allow-list of relationship names; absent means
    every relationship is traversed.  Nodes are sorted by
    ``(depth, entity_id)`` per the README.
    """
    source = op["from"]
    start = canonical.get(source, source)
    k = op.get("k", DEFAULT_QUERY_K)
    rels = op.get("rels")
    allowed_rels = set(rels) if rels is not None else None

    adjacency = {}
    for src, rel, dst in redirected_edges(edges, canonical):
        if src == dst:
            continue
        if allowed_rels is not None and rel not in allowed_rels:
            continue
        adjacency.setdefault(src, set()).add(dst)

    nodes = []
    seen = {start}
    frontier = [start]
    depth = 0
    while frontier and depth < k:
        depth += 1
        next_frontier = set()
        for node in frontier:
            for neighbour in adjacency.get(node, ()):  # keys are canonical ids
                if neighbour not in seen:
                    seen.add(neighbour)
                    next_frontier.add(neighbour)
                    nodes.append({"entity_id": neighbour, "depth": depth})
        frontier = sorted(next_frontier)

    nodes.sort(key=lambda node: (node["depth"], node["entity_id"]))
    return {"index": index, "start": start, "k": k, "nodes": nodes}


class CaseRunner:
    """Replay an operation document against the append-only merge journal."""

    def __init__(self, doc):
        if not isinstance(doc, dict):
            raise GraphError("expected a named graph document")
        self.doc = doc
        self.types, self.edges = load_graph(doc)
        self.attributes = doc.get("attributes", []) or []
        self.ops = doc.get("ops", []) or []
        # Append-only accepted merge records: {merge_id, op_index, pairs}.
        self.journal = []
        self.known_merge_ids = set()
        self.withdrawn = set()
        self.queries = []
        self.op_errors = []
        # One snapshot step per op, used by the replay/audit API.
        self.timeline = []

    # -- state derived by replaying the journal ---------------------------------
    def active_records(self):
        return [record for record in self.journal
                if record["merge_id"] not in self.withdrawn]

    def canonical(self, extra_pairs=()):
        records = self.active_records()
        if extra_pairs:
            records = list(records) + [{"pairs": extra_pairs}]
        return equivalence_canonical(self.types, records)

    def snapshot(self):
        canonical = self.canonical()
        entities = entity_rows(self.types, self.attributes, canonical)
        edges, self_loops, duplicate_edges = edge_rows(self.edges, canonical)
        return {
            "entities": entities,
            "edges": edges,
            "stats": {
                "active_merges": [record["merge_id"] for record in self.active_records()],
                "self_loops_dropped": self_loops,
                "duplicate_edges_dropped": duplicate_edges,
            },
        }

    # -- operation handlers -------------------------------------------------------
    def _reject(self, index, code):
        self.op_errors.append({"index": index, "code": code})

    def _handle_same_as(self, index, op):
        merge_id = op["merge_id"]
        # A merge id names one journal record and can never be reused.
        if merge_id in self.known_merge_ids:
            self._reject(index, DUPLICATE_MERGE_ID)
            return

        pairs = op.get("pairs", []) or []
        for pair in pairs:
            left, right = pair
            if left not in self.types or right not in self.types:
                self._reject(index, UNKNOWN_ENTITY)
                return

        # Closure-aware type check: the tentative union must not join types.
        tentative = self.canonical(extra_pairs=pairs)
        type_of_class = {}
        for ident, canonical_id in tentative.items():
            entity_type = self.types[ident]
            previous = type_of_class.get(canonical_id)
            if previous is not None and previous != entity_type:
                self._reject(index, TYPE_CONFLICT)
                return
            type_of_class[canonical_id] = entity_type

        self.journal.append({
            "merge_id": merge_id,
            "op_index": index,
            "pairs": [list(pair) for pair in pairs],
        })
        self.known_merge_ids.add(merge_id)

    def _handle_split(self, index, op):
        merge_id = op["merge_id"]
        if merge_id not in self.known_merge_ids:
            self._reject(index, UNKNOWN_MERGE_ID)
        elif merge_id in self.withdrawn:
            self._reject(index, ALREADY_SPLIT)
        else:
            # Withdraw the record; the next canonical rebuild replays the
            # remaining active records, so chained links stay consistent.
            self.withdrawn.add(merge_id)

    def _handle_query(self, index, op):
        source = op.get("from")
        if source not in self.types:
            self._reject(index, UNKNOWN_ENTITY)
            return
        k = op.get("k", DEFAULT_QUERY_K)
        if isinstance(k, bool) or not isinstance(k, int) or k > MAX_QUERY_K:
            self._reject(index, DEPTH_LIMIT)
            return
        self.queries.append(query_one(index, op, self.canonical(), self.edges))

    def run(self):
        for index, op in enumerate(self.ops):
            if not isinstance(op, dict):
                raise GraphError("each op must be an object")
            error_count_before = len(self.op_errors)
            kind = op.get("op")
            if kind == "same_as":
                self._handle_same_as(index, op)
            elif kind == "split":
                self._handle_split(index, op)
            elif kind == "query":
                self._handle_query(index, op)
            else:
                raise GraphError(f"unknown op type: {kind!r}")

            error = self.op_errors[-1] if len(self.op_errors) > error_count_before else None
            snapshot = self.snapshot()
            self.timeline.append({
                "index": index,
                "op": op,
                "code": error["code"] if error is not None else None,
                "active_merges": snapshot["stats"]["active_merges"],
                "snapshot": snapshot,
            })

        final = self.snapshot()
        return {
            "name": self.doc["name"],
            "valid": True,
            "error": None,
            "entities": final["entities"],
            "edges": final["edges"],
            "stats": final["stats"],
            "queries": self.queries,
            "op_errors": self.op_errors,
        }


def evaluate_case(doc):
    """Evaluate a document and return the report described in README.md."""
    return CaseRunner(doc).run()


def read_report(path):
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        report = {"file": path.name, "name": name if isinstance(name, str) else path.stem,
                  "valid": False, "error": str(exc) or type(exc).__name__}
        report.update(dict.fromkeys(("entities", "edges", "stats", "queries", "op_errors")))
        return report

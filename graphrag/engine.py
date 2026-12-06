"""GraphRAG-style local retrieval and evidence packing for replay cases.

The module turns a replay document (entities, citation relations, community
summaries and source chunks plus queries carrying seeds and a context budget)
into a traceable evidence package that a QA service can consume directly:

* weighted multi-hop expansion over the citation graph, honouring the optional
  ``directed`` flag and a per-hop ``decay`` discount (GraphRAG local search);
* fusion of four evidence kinds -- ``entity`` original text, ``relation``
  citation text, ``community`` hierarchy summary and ``chunk`` source passage
  -- into one deterministically ordered candidate list;
* a UTF-8 byte budget packer that reports the real occupancy and records every
  deferred item as ``kind:id`` so reviewers can follow citations and see what
  the generation side never received;
* six-decimal rounding and fully specified ordering so a reviewer can replay
  the exact same result.

The legacy one-hop helpers (:func:`index_graph`, :func:`expand`,
:func:`pack_entities`, :func:`run_query`) are kept for backward compatibility.
"""
import json
from collections import deque
from pathlib import Path

#: Evidence kinds in the canonical tie-break order from the README contract.
KIND_ORDER = {"entity": 0, "relation": 1, "community": 2, "chunk": 3}

SCORE_PRECISION = 6
DEFAULT_MAX_HOPS = 2
DEFAULT_COMMUNITY_LEVEL = 1
DEFAULT_DECAY = 1.0


class CaseError(ValueError):
    """Invalid input document."""


def round6(value):
    """Round a score/priority to the contract's six decimal places."""
    return round(float(value), SCORE_PRECISION)


def text_tokens(text):
    """Cost of a piece of evidence in UTF-8 bytes (the context budget unit)."""
    return len(text.encode("utf-8"))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# ---------------------------------------------------------------------------
# Legacy one-hop implementation (pre-dating the GraphRAG local retrieval).
# ---------------------------------------------------------------------------
def index_graph(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    texts = {row["id"]: row["text"] for row in doc["entities"]}
    neighbours = {ident: [] for ident in texts}
    for edge in doc["relations"]:
        source, target = edge["source"], edge["target"]
        if source not in texts or target not in texts:
            raise CaseError("relation references an unknown entity")
        neighbours[source].append((target, edge["weight"]))
        neighbours[target].append((source, edge["weight"]))
    return texts, neighbours


def expand(seeds, neighbours):
    found = {seed: (1.0, 0) for seed in seeds}
    for seed in seeds:
        if seed not in neighbours:
            raise CaseError("query references an unknown seed")
        for ident, weight in neighbours[seed]:
            if ident not in seeds and weight > found.get(ident, (0, 0))[0]:
                found[ident] = (weight, 1)
    return [
        {"id": ident, "hops": hops, "score": score}
        for ident, (score, hops) in sorted(found.items(), key=lambda item: (-item[1][0], item[1][1], item[0]))
    ]


def pack_entities(entities, texts, budget):
    context = []
    skipped = []
    used = 0
    for entity in entities:
        ident = entity["id"]
        text = texts[ident]
        cost = len(text)
        if used + cost > budget:
            skipped.append(f"entity:{ident}")
            continue
        context.append({
            "kind": "entity",
            "id": ident,
            "priority": entity["score"],
            "tokens": cost,
            "truncated": False,
            "text": text,
        })
        used += cost
    return context, used, skipped


def run_query(query, texts, neighbours):
    entities = expand(query["seeds"], neighbours)
    context, used, skipped = pack_entities(entities, texts, query["budget"])
    return {
        "id": query["id"],
        "entities": entities,
        "context": context,
        "used_tokens": used,
        "skipped": skipped,
    }


# ---------------------------------------------------------------------------
# Case parsing and schema validation.
# ---------------------------------------------------------------------------
def _require_list(doc, key):
    value = doc.get(key)
    if not isinstance(value, list):
        raise CaseError(f"{key} must be a list")
    return value


def parse_case(doc):
    """Validate ``doc`` and return a normalized case index.

    Raises :class:`CaseError` for any schema or reference problem.
    """
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    name = doc["name"]
    if not isinstance(name, str) or not name.strip():
        raise CaseError("expected a named case")

    directed = bool(doc.get("directed", False))
    decay = doc.get("decay", DEFAULT_DECAY)
    if not _is_number(decay):
        raise CaseError("decay must be a number")
    decay = float(decay)

    # Entities -------------------------------------------------------------
    entities = {}
    for row in _require_list(doc, "entities"):
        if not isinstance(row, dict):
            raise CaseError("each entity must be an object")
        ident = row.get("id")
        text = row.get("text")
        if not isinstance(ident, str) or not ident:
            raise CaseError("entity requires a non-empty string id")
        if not isinstance(text, str):
            raise CaseError(f"entity {ident!r} requires a string text")
        if ident in entities:
            raise CaseError(f"duplicate entity id: {ident}")
        entities[ident] = {"id": ident, "text": text}

    # Relations -----------------------------------------------------------
    relations = []
    relation_ids = set()
    for row in _require_list(doc, "relations"):
        if not isinstance(row, dict):
            raise CaseError("each relation must be an object")
        rid = row.get("id")
        source = row.get("source")
        target = row.get("target")
        weight = row.get("weight")
        text = row.get("text")
        if not isinstance(rid, str) or not rid:
            raise CaseError("relation requires a non-empty string id")
        if rid in relation_ids:
            raise CaseError(f"duplicate relation id: {rid}")
        if source not in entities or target not in entities:
            raise CaseError("relation references an unknown entity")
        if not _is_number(weight):
            raise CaseError(f"relation {rid!r} requires a numeric weight")
        if not isinstance(text, str):
            raise CaseError(f"relation {rid!r} requires a string text")
        relation_ids.add(rid)
        relations.append({
            "id": rid,
            "source": source,
            "target": target,
            "weight": float(weight),
            "text": text,
        })

    # Communities (parent references may be declared later in the list) ---
    communities = {}
    for row in _require_list(doc, "communities"):
        if not isinstance(row, dict):
            raise CaseError("each community must be an object")
        cid = row.get("id")
        if not isinstance(cid, str) or not cid:
            raise CaseError("community requires a non-empty string id")
        if cid in communities:
            raise CaseError(f"duplicate community id: {cid}")
        level = row.get("level")
        rank = row.get("rank")
        members = row.get("entities")
        text = row.get("text")
        if not isinstance(level, int) or isinstance(level, bool):
            raise CaseError(f"community {cid!r} requires an integer level")
        if not _is_number(rank):
            raise CaseError(f"community {cid!r} requires a numeric rank")
        if not isinstance(members, list) or not all(isinstance(member, str) for member in members):
            raise CaseError(f"community {cid!r} requires a list of entity ids")
        if not isinstance(text, str):
            raise CaseError(f"community {cid!r} requires a string text")
        communities[cid] = {
            "id": cid,
            "level": level,
            "parent": row.get("parent"),
            "rank": float(rank),
            "entities": list(members),
            "text": text,
        }
    for cid, com in communities.items():
        parent = com["parent"]
        if parent is not None and parent not in communities:
            raise CaseError(f"community {cid!r} references an unknown parent community: {parent}")
        for member in com["entities"]:
            if member not in entities:
                raise CaseError(f"community {cid!r} references an unknown entity: {member}")

    # Chunks --------------------------------------------------------------
    chunks = {}
    for row in _require_list(doc, "chunks"):
        if not isinstance(row, dict):
            raise CaseError("each chunk must be an object")
        kid = row.get("id")
        text = row.get("text")
        members = row.get("entities")
        if not isinstance(kid, str) or not kid:
            raise CaseError("chunk requires a non-empty string id")
        if kid in chunks:
            raise CaseError(f"duplicate chunk id: {kid}")
        if not isinstance(text, str):
            raise CaseError(f"chunk {kid!r} requires a string text")
        if not isinstance(members, list) or not all(isinstance(member, str) for member in members):
            raise CaseError(f"chunk {kid!r} requires a list of entity ids")
        for member in members:
            if member not in entities:
                raise CaseError(f"chunk {kid!r} references an unknown entity: {member}")
        chunks[kid] = {"id": kid, "text": text, "entities": list(members)}

    # Queries -------------------------------------------------------------
    queries = []
    query_ids = set()
    for row in _require_list(doc, "queries"):
        if not isinstance(row, dict):
            raise CaseError("each query must be an object")
        qid = row.get("id")
        seeds = row.get("seeds")
        budget = row.get("budget")
        if not isinstance(qid, str) or not qid:
            raise CaseError("query requires a non-empty string id")
        if qid in query_ids:
            raise CaseError(f"duplicate query id: {qid}")
        if not isinstance(seeds, list) or not seeds or not all(isinstance(seed, str) for seed in seeds):
            raise CaseError(f"query {qid!r} requires a non-empty list of seed ids")
        for seed in seeds:
            if seed not in entities:
                raise CaseError("query references an unknown seed")
        if not _is_number(budget) or budget < 0:
            raise CaseError(f"query {qid!r} requires a non-negative numeric budget")
        max_hops = row.get("max_hops", DEFAULT_MAX_HOPS)
        community_level = row.get("community_level", DEFAULT_COMMUNITY_LEVEL)
        if not isinstance(max_hops, int) or isinstance(max_hops, bool) or max_hops < 0:
            raise CaseError(f"query {qid!r} requires a non-negative integer max_hops")
        if not isinstance(community_level, int) or isinstance(community_level, bool) or community_level < 0:
            raise CaseError(f"query {qid!r} requires a non-negative integer community_level")
        query_ids.add(qid)
        queries.append({
            "id": qid,
            "seeds": list(seeds),
            "budget": float(budget),
            "max_hops": max_hops,
            "community_level": community_level,
        })

    return {
        "name": name,
        "directed": directed,
        "decay": decay,
        "entities": entities,
        "relations": relations,
        "communities": communities,
        "chunks": chunks,
        "queries": queries,
    }


def build_adjacency(case):
    """Return ``entity id -> [(neighbour id, weight, relation id), ...]``."""
    adjacency = {eid: [] for eid in case["entities"]}
    for rel in case["relations"]:
        source, target = rel["source"], rel["target"]
        adjacency[source].append((target, rel["weight"], rel["id"]))
        if not case["directed"]:
            adjacency[target].append((source, rel["weight"], rel["id"]))
    return adjacency


# ---------------------------------------------------------------------------
# Multi-hop weighted local expansion.
# ---------------------------------------------------------------------------
def retrieve_entities(query, case, adjacency):
    """Expand seeds along the graph up to ``max_hops``.

    ``hops`` is the shortest graph distance from any seed (BFS discovery
    depth).  ``score`` is the best discounted weighted path score over all
    paths of at most ``max_hops`` edges::

        score(path) = product(edge weight) * decay ** path length

    Seeds always retain score ``1.0`` at hop ``0``.  Returned rows are sorted
    by score desc, hops asc, id asc and carry six-decimal scores.
    """
    seeds = list(dict.fromkeys(query["seeds"]))
    max_hops = query["max_hops"]
    decay = case["decay"]

    hops = {seed: 0 for seed in seeds}
    queue = deque(seeds)
    while queue:
        node = queue.popleft()
        depth = hops[node]
        if depth >= max_hops:
            continue
        for neighbour, _weight, _rid in adjacency.get(node, ()):
            if neighbour not in hops:
                hops[neighbour] = depth + 1
                queue.append(neighbour)

    # Layered dynamic programming over exact path lengths keeps the best
    # weighted discounted score for every reachable node.
    score = {seed: 1.0 for seed in seeds}
    layer = dict(score)
    for _ in range(max_hops):
        next_layer = {}
        for node, accumulated in layer.items():
            for neighbour, weight, _rid in adjacency.get(node, ()):
                candidate = accumulated * weight * decay
                if candidate > next_layer.get(neighbour, float("-inf")):
                    next_layer[neighbour] = candidate
        for node, value in next_layer.items():
            if value > score.get(node, float("-inf")):
                score[node] = value
        layer = next_layer

    rows = [
        {"id": ident, "hops": hops[ident], "score": round6(score.get(ident, 0.0))}
        for ident in hops
    ]
    rows.sort(key=lambda row: (-row["score"], row["hops"], row["id"]))
    return rows


def project_communities(query, case, reached):
    """Select community summaries at the query's ``community_level``.

    Communities are matched when their member set intersects the reached
    entities; a match sitting below the requested level is projected up the
    ``parent`` hierarchy to the requested level (so a level-0 overview is
    still reachable from a level-1/2 cluster).  Results are de-duplicated by
    community id.
    """
    target_level = query["community_level"]
    selected = {}
    for community in case["communities"].values():
        if not any(member in reached for member in community["entities"]):
            continue
        current = community
        guard = set()
        while current["level"] > target_level:
            parent_id = current["parent"]
            if parent_id is None or parent_id in guard or parent_id not in case["communities"]:
                break
            guard.add(parent_id)
            current = case["communities"][parent_id]
        selected[current["id"]] = current
    return list(selected.values())


def build_evidence(query, case, entities):
    """Fuse all evidence kinds into ordered candidate rows.

    Each candidate is ``{kind, id, priority, text}`` with a unified priority:

    * entity    -- its multi-hop retrieval score;
    * relation -- the citation edge's own weight (only edges whose both ends
      are reached, i.e. the induced citation subgraph);
    * community -- the community's GraphRAG-style ``rank``;
    * chunk     -- the best retrieval score of its linked reached entities.

    Candidates are sorted by priority desc, then the canonical kind order,
    then id asc.  Priorities are rounded to six decimals before sorting so the
    reported order is exactly the contract order.
    """
    score_by_id = {row["id"]: row["score"] for row in entities}
    reached = set(score_by_id)
    candidates = []

    for row in entities:
        candidates.append({
            "kind": "entity",
            "id": row["id"],
            "priority": row["score"],
            "text": case["entities"][row["id"]]["text"],
        })

    for rel in case["relations"]:
        if rel["source"] in reached and rel["target"] in reached:
            candidates.append({
                "kind": "relation",
                "id": rel["id"],
                "priority": round6(rel["weight"]),
                "text": rel["text"],
            })

    for community in project_communities(query, case, reached):
        candidates.append({
            "kind": "community",
            "id": community["id"],
            "priority": round6(community["rank"]),
            "text": community["text"],
        })

    for chunk in case["chunks"].values():
        linked = [score_by_id[member] for member in chunk["entities"] if member in score_by_id]
        if linked:
            candidates.append({
                "kind": "chunk",
                "id": chunk["id"],
                "priority": round6(max(linked)),
                "text": chunk["text"],
            })

    for candidate in candidates:
        candidate["priority"] = round6(candidate["priority"])
    candidates.sort(key=lambda item: (-item["priority"], KIND_ORDER[item["kind"]], item["id"]))
    return candidates


def pack_evidence(candidates, budget):
    """Greedy UTF-8 byte-budget packing.

    Candidates are considered in the already-specified order.  A row that does
    not fit is recorded as ``kind:id`` in ``skipped`` and packing continues
    with later smaller rows (best-effort fill).  Returns
    ``(context, used_tokens, skipped)`` where ``used_tokens`` is the actual
    UTF-8 byte occupancy and equals the sum of the packed rows' token costs.
    """
    context = []
    skipped = []
    used = 0
    budget = float(budget)
    for candidate in candidates:
        cost = text_tokens(candidate["text"])
        if used + cost > budget:
            skipped.append(f"{candidate['kind']}:{candidate['id']}")
            continue
        context.append({
            "kind": candidate["kind"],
            "id": candidate["id"],
            "priority": candidate["priority"],
            "tokens": cost,
            "truncated": False,
            "text": candidate["text"],
        })
        used += cost
    return context, used, skipped


def run_replay_query(query, case, adjacency=None):
    """Build the full traceable evidence package for one replay query."""
    if adjacency is None:
        adjacency = build_adjacency(case)
    entities = retrieve_entities(query, case, adjacency)
    candidates = build_evidence(query, case, entities)
    context, used, skipped = pack_evidence(candidates, query["budget"])
    return {
        "id": query["id"],
        "entities": entities,
        "context": context,
        "used_tokens": used,
        "skipped": skipped,
    }


def evaluate_case(doc):
    """Validate and replay every query in ``doc``; return the report body."""
    case = parse_case(doc)
    adjacency = build_adjacency(case)
    results = [run_replay_query(query, case, adjacency) for query in case["queries"]]
    return {"name": case["name"], "valid": True, "error": None, "queries": results}


def read_report(path):
    """Read a replay JSON file and return its CLI report object."""
    path = Path(path)
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        return {
            "file": path.name,
            "name": name if isinstance(name, str) else path.stem,
            "valid": False,
            "error": str(exc) or type(exc).__name__,
            "queries": None,
        }

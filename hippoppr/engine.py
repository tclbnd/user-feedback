"""Knowledge-graph Personalized PageRank for HippoRAG-style passage retrieval.

The graph follows the HippoRAG pipeline (Gutierrez et al., 2024): entities and
passages are nodes, entity/passage mentions, OpenIE triples and synonym links
are weighted edges, and query entities seed a Personalized PageRank run whose
teleport vector ``p`` mixes the seed distribution with a prior distribution
over passages.

The exact semantics are the contract in ``README.md``:

* every node-pair edge weight is the total strength of all relations between
  the pair; self loops and zero-weight edges are dropped;
* entity/passage and synonym edges are bidirectional; triples are oriented
  only when ``directed`` is true; synonym links fire at ``score >= threshold``;
* ``exclude_docs`` passages are removed before the graph is built and their
  priors are ignored;
* ``p = (1 - passage_weight_factor) * seed_dist + factor * prior_dist``;
* iteration starts at ``r0 = p``, keeps ``sum(r) == 1`` and routes every
  restart (teleport and dangling-node mass) through ``p`` only;
* the L1 residual ``< tol`` stops the iteration, otherwise ``converged`` is
  false after ``max_iter`` steps.

All fixture/option problems are reported through :class:`FixtureError` with
one of the README error codes.
"""
import json
import math

DEFAULTS = {
    "damping": 0.5,
    "tol": 1e-9,
    "max_iter": 100,
    "top_k": 5,
    "passage_weight_factor": 0.05,
    "synonym_threshold": 0.8,
    "directed": False,
    "exclude_docs": [],
}

TOP_LEVEL_FIELDS = ("name", "entities", "passages", "query",
                    "triples", "synonyms", "options")
REQUIRED_FIELDS = ("name", "entities", "passages", "query")

# Error codes declared by the README contract.
INVALID_FIXTURE = "INVALID_FIXTURE"
INVALID_OPTION = "INVALID_OPTION"
INVALID_DAMPING = "INVALID_DAMPING"
NEGATIVE_WEIGHT = "NEGATIVE_WEIGHT"
UNKNOWN_NODE = "UNKNOWN_NODE"
DUPLICATE_NODE = "DUPLICATE_NODE"
EMPTY_SEEDS = "EMPTY_SEEDS"


class FixtureError(Exception):
    """Contract violation carrying one of the documented error codes."""

    code = property(lambda self: self.args[0])


def _finite_number(value):
    """True for real, finite, non-bool numbers (JSON numbers exclude bools)."""
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value))


def _validate_options(raw):
    """Validate the ``options`` object and return a merged option dict."""
    if raw is None:
        return dict(DEFAULTS)
    if not isinstance(raw, dict):
        raise FixtureError(INVALID_OPTION)
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise FixtureError(INVALID_OPTION)

    opts = dict(DEFAULTS)
    opts.update(raw)

    damping = opts["damping"]
    if not _finite_number(damping):
        raise FixtureError(INVALID_OPTION)
    if not (0.0 < float(damping) < 1.0):
        raise FixtureError(INVALID_DAMPING)

    tol = opts["tol"]
    if not _finite_number(tol) or tol < 0:
        raise FixtureError(INVALID_OPTION)

    max_iter = opts["max_iter"]
    if isinstance(max_iter, bool) or not isinstance(max_iter, int) or max_iter < 1:
        raise FixtureError(INVALID_OPTION)

    top_k = opts["top_k"]
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise FixtureError(INVALID_OPTION)

    factor = opts["passage_weight_factor"]
    if not _finite_number(factor) or not (0.0 <= float(factor) <= 1.0):
        raise FixtureError(INVALID_OPTION)

    threshold = opts["synonym_threshold"]
    if not _finite_number(threshold) or not (0.0 <= float(threshold) <= 1.0):
        raise FixtureError(INVALID_OPTION)

    if not isinstance(opts["directed"], bool):
        raise FixtureError(INVALID_OPTION)

    excludes = opts["exclude_docs"]
    if (not isinstance(excludes, list)
            or any(not isinstance(doc, str) or not doc for doc in excludes)):
        raise FixtureError(INVALID_OPTION)

    return opts


def _validate_fixture(data):
    """Validate the whole fixture and return a normalized context dict."""
    if not isinstance(data, dict):
        raise FixtureError(INVALID_FIXTURE)

    if set(data) - set(TOP_LEVEL_FIELDS):
        raise FixtureError(INVALID_FIXTURE)
    for key in REQUIRED_FIELDS:
        if key not in data:
            raise FixtureError(INVALID_FIXTURE)

    if not isinstance(data["name"], str):
        raise FixtureError(INVALID_FIXTURE)

    entities = data["entities"]
    if (not isinstance(entities, list)
            or any(not isinstance(entity, str) or not entity for entity in entities)):
        raise FixtureError(INVALID_FIXTURE)
    if len(set(entities)) != len(entities):
        raise FixtureError(DUPLICATE_NODE)

    passages = data["passages"]
    if (not isinstance(passages, dict)
            or any(not isinstance(doc, str) or not doc for doc in passages)):
        raise FixtureError(INVALID_FIXTURE)
    for mentions in passages.values():
        if not isinstance(mentions, dict):
            raise FixtureError(INVALID_FIXTURE)
        for entity, count in mentions.items():
            if not isinstance(entity, str) or not entity:
                raise FixtureError(INVALID_FIXTURE)
            if not _finite_number(count):
                raise FixtureError(INVALID_FIXTURE)
            if count < 0:
                raise FixtureError(NEGATIVE_WEIGHT)

    query = data["query"]
    if not isinstance(query, dict):
        raise FixtureError(INVALID_FIXTURE)

    seeds = query.get("seeds")
    if (not isinstance(seeds, dict)
            or any(not isinstance(node, str) or not node for node in seeds)):
        raise FixtureError(INVALID_FIXTURE)
    for weight in seeds.values():
        if not _finite_number(weight):
            raise FixtureError(INVALID_FIXTURE)
        if weight < 0:
            raise FixtureError(NEGATIVE_WEIGHT)

    priors = query.get("priors", {})
    if priors is None:
        priors = {}
    if (not isinstance(priors, dict)
            or any(not isinstance(doc, str) or not doc for doc in priors)):
        raise FixtureError(INVALID_FIXTURE)
    for weight in priors.values():
        if not _finite_number(weight):
            raise FixtureError(INVALID_FIXTURE)
        if weight < 0:
            raise FixtureError(NEGATIVE_WEIGHT)

    triples = data.get("triples", [])
    if not isinstance(triples, list):
        raise FixtureError(INVALID_FIXTURE)
    for row in triples:
        if not isinstance(row, list) or len(row) not in (3, 4):
            raise FixtureError(INVALID_FIXTURE)
        subject, _relation, obj = row[0], row[1], row[2]
        if not all(isinstance(node, str) and node for node in (subject, _relation, obj)):
            raise FixtureError(INVALID_FIXTURE)
        if len(row) == 4:
            weight = row[3]
            if not _finite_number(weight):
                raise FixtureError(INVALID_FIXTURE)
            if weight < 0:
                raise FixtureError(NEGATIVE_WEIGHT)

    synonyms = data.get("synonyms", [])
    if not isinstance(synonyms, list):
        raise FixtureError(INVALID_FIXTURE)
    for row in synonyms:
        if not isinstance(row, list) or len(row) != 3:
            raise FixtureError(INVALID_FIXTURE)
        left, right, score = row
        if not all(isinstance(node, str) and node for node in (left, right)):
            raise FixtureError(INVALID_FIXTURE)
        if not _finite_number(score):
            raise FixtureError(INVALID_FIXTURE)
        if score < 0:
            raise FixtureError(NEGATIVE_WEIGHT)

    opts = _validate_options(data.get("options"))

    entity_set = set(entities)
    doc_set = set(passages)
    if entity_set & doc_set:
        # The graph has a single node namespace: an id declared both as an
        # entity and as a passage is a duplicated node declaration.
        raise FixtureError(DUPLICATE_NODE)

    excluded = set(opts["exclude_docs"])
    active_docs = [doc for doc in passages if doc not in excluded]
    node_ids = list(entities) + active_docs
    node_set = set(node_ids)

    def require_node(node):
        if node not in node_set:
            raise FixtureError(UNKNOWN_NODE)

    # References in relations / links must name graph nodes that survive the
    # exclude-docs removal.
    for row in triples:
        require_node(row[0])
        require_node(row[2])
    for left, right, _score in synonyms:
        require_node(left)
        require_node(right)
    for node in seeds:
        require_node(node)
    for doc in priors:
        if doc not in doc_set:
            raise FixtureError(UNKNOWN_NODE)
    for doc in active_docs:
        for entity in passages[doc]:
            require_node(entity)

    # An empty / all-zero seed set cannot define the seed distribution.
    if not seeds or sum(seeds.values()) <= 0:
        raise FixtureError(EMPTY_SEEDS)

    return {
        "name": data["name"],
        "entities": entities,
        "passages": passages,
        "active_docs": active_docs,
        "node_ids": node_ids,
        "seeds": seeds,
        "priors": priors,
        "triples": triples,
        "synonyms": synonyms,
        "opts": opts,
    }


def _add_weighted_edge(adj, source, target, weight):
    """Accumulate one relation contribution, enforcing no-loop/no-zero edges."""
    if source == target or weight == 0:
        return
    row = adj[source]
    row[target] = row.get(target, 0.0) + float(weight)


def build_graph(ctx):
    """Build the aggregated weighted adjacency dict for a validated context."""
    adj = {node: {} for node in ctx["node_ids"]}
    opts = ctx["opts"]

    # Triples: default weight 1; bidirectional unless ``directed`` is true.
    for row in ctx["triples"]:
        subject, obj = row[0], row[2]
        weight = row[3] if len(row) > 3 else 1.0
        _add_weighted_edge(adj, subject, obj, weight)
        if not opts["directed"]:
            _add_weighted_edge(adj, obj, subject, weight)

    # Synonyms: bidirectional links once the similarity reaches the threshold.
    threshold = opts["synonym_threshold"]
    for left, right, score in ctx["synonyms"]:
        if float(score) >= threshold:
            _add_weighted_edge(adj, left, right, score)
            _add_weighted_edge(adj, right, left, score)

    # Entity/passage mentions: always bidirectional, weight is the count.
    for doc in ctx["active_docs"]:
        for entity, count in ctx["passages"][doc].items():
            _add_weighted_edge(adj, entity, doc, count)
            _add_weighted_edge(adj, doc, entity, count)

    return adj


def build(data, opts):
    """Backward-compatible graph builder for raw fixture data + option dict."""
    merged = dict(DEFAULTS)
    merged.update(opts or {})
    excluded = set(merged["exclude_docs"])
    entities = list(data["entities"])
    active_docs = [doc for doc in data["passages"] if doc not in excluded]
    ctx = {
        "node_ids": entities + active_docs,
        "passages": data["passages"],
        "active_docs": active_docs,
        "triples": data.get("triples", []),
        "synonyms": data.get("synonyms", []),
        "opts": merged,
    }
    return build_graph(ctx)


def personalization(ctx):
    """Construct the normalized teleport vector ``p``.

    ``p`` is the convex mixture ``(1 - factor) * seed_dist + factor *
    prior_dist``. Priors on excluded documents are ignored; when no positive
    prior mass exists the seed distribution is used on its own.
    """
    opts = ctx["opts"]
    factor = float(opts["passage_weight_factor"])
    seeds = ctx["seeds"]
    priors = ctx["priors"]
    excluded = set(opts["exclude_docs"])
    node_ids = ctx["node_ids"]

    seed_mass = sum(seeds.values())
    p = {node: 0.0 for node in node_ids}
    for node, weight in seeds.items():
        p[node] += (1.0 - factor) * (float(weight) / seed_mass)

    prior_items = [(doc, float(weight)) for doc, weight in priors.items()
                   if doc not in excluded]
    prior_mass = sum(weight for _doc, weight in prior_items)
    if prior_mass > 0:
        for doc, weight in prior_items:
            p[doc] += factor * (weight / prior_mass)

    total = sum(p.values())
    if total <= 0:
        raise FixtureError(EMPTY_SEEDS)
    for node in p:
        p[node] /= total
    return p


def iterate_ppr(adj, p, opts):
    """Run the PPR power iteration from ``r0 = p``.

    Update (``d`` is the edge-following / damping probability)::

        D_t = sum of r_t over dangling nodes
        r_{t+1}[v] = (1 - d) p[v] + d * D_t * p[v]
                   + d * sum_{u -> v} r_t[u] * w_uv / out[u]

    The first two terms are restarts that land only on ``p``; the dangling
    mass is therefore never spread uniformly across unrelated nodes. The
    recurrence preserves ``sum(r) = 1``.
    """
    damping = float(opts["damping"])
    tol = float(opts["tol"])
    max_iter = opts["max_iter"]
    nodes = list(adj)
    out_strength = {node: sum(row.values()) for node, row in adj.items()}

    rank = dict(p)
    residual = math.inf
    iterations = 0
    for iterations in range(1, max_iter + 1):
        dangling_mass = sum(rank[node] for node in nodes if not adj[node])
        nxt = {node: ((1.0 - damping) * p[node]
                      + damping * dangling_mass * p[node])
               for node in nodes}
        for source, row in adj.items():
            outgoing = out_strength[source]
            source_mass = rank[source]
            for target, weight in row.items():
                nxt[target] += damping * source_mass * weight / outgoing
        residual = sum(abs(nxt[node] - rank[node]) for node in nodes)
        rank = nxt
        if residual < tol:
            break

    return rank, iterations, residual < tol, residual


def _rounded_desc(items):
    """Sort ``(id, value)`` by rounded value descending, id ascending on ties."""
    return sorted(items, key=lambda item: (-round(item[1], 6), item[0]))


def retrieve(data):
    """Validate, build the graph, run PPR and assemble the contract report."""
    ctx = _validate_fixture(data)
    opts = ctx["opts"]
    adj = build_graph(ctx)
    p = personalization(ctx)
    rank, iterations, converged, _residual = iterate_ppr(adj, p, opts)

    ranked_docs = _rounded_desc((doc, rank[doc]) for doc in ctx["active_docs"])
    results = [
        {"rank": index + 1, "doc_id": doc, "score": round(score, 6)}
        for index, (doc, score) in enumerate(ranked_docs[:opts["top_k"]])
    ]

    seed_components = [(node, p[node]) for node in ctx["node_ids"] if p[node] > 0]
    seeds_out = [
        {"id": node, "weight": round(weight, 6)}
        for node, weight in _rounded_desc(seed_components)
    ]

    return {
        "name": ctx["name"],
        "error": None,
        "nodes": len(ctx["node_ids"]),
        "converged": converged,
        "iterations": iterations,
        "edges": sum(len(row) for row in adj.values()),
        "dangling": sorted(node for node in ctx["node_ids"] if not adj[node]),
        "seeds": seeds_out,
        "results": results,
    }


def run_file(path):
    """Load a fixture JSON file and return its report or ``{"error": CODE}``."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return retrieve(data)
    except FixtureError as exc:
        return {"error": exc.code}
    except (OSError, ValueError):
        return {"error": INVALID_FIXTURE}

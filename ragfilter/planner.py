"""RAG metadata filter: Kleene three-valued evaluation, algebraic simplification,
numeric interval folding / contradiction short-circuiting and safe index
pushdown planning with residual splitting.

The public contract is described in README.md:

* :func:`evaluate_filter` evaluates an AST against one document meta dict using
  Kleene's strong three-valued logic (``TRUE`` / ``FALSE`` / ``UNKNOWN``).
* :func:`plan_filter` validates the expression and capabilities, pushes
  negations down (De Morgan), flattens / canonicalises, folds numeric (and
  ordered) intervals, detects static contradictions and splits the resulting
  conjunction into a fully pushable part and a residual part.
* :func:`execute_filter` runs the two-stage (pushdown candidates + residual
  re-check) pipeline.
* :func:`evaluate_case` validates and executes a top-level case payload.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

# ---------------------------------------------------------------------------
# Kleene three-valued constants
# ---------------------------------------------------------------------------
TRUE = "TRUE"
FALSE = "FALSE"
UNKNOWN = "UNKNOWN"

ATOM_OPS = frozenset({
    "eq", "ne", "gt", "gte", "lt", "lte", "in", "exists", "regex", "contains",
})
ORDER_OPS = frozenset({"gt", "gte", "lt", "lte"})
# Atom operators that the default capability set can push down.
DEFAULT_SUPPORTED_OPS = ["eq", "ne", "gt", "gte", "lt", "lte", "in", "exists"]

# Three-valued leaf-level negation reversal (not(eq) == ne, ...).
_LEAF_REVERSAL = {
    "eq": "ne",
    "ne": "eq",
    "gt": "lte",
    "gte": "lt",
    "lt": "gte",
    "lte": "gt",
}

# Sentinel returned by the simplifier when a sub-tree is statically unsatisfiable.
_UNSAT = object()


class FilterSchemaError(ValueError):
    """Raised when a filter expression, capabilities, regex or document schema is invalid."""


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def _valid_field(name: Any) -> bool:
    """A field name must be a non-empty string without any whitespace."""
    return isinstance(name, str) and len(name) > 0 and not any(ch.isspace() for ch in name)


def _is_allowed_scalar(value: Any, *, allow_bool: bool) -> bool:
    """Check the scalar value grammar used by atom predicates.

    ``None`` and containers are never allowed; floating point values must be
    finite (``NaN``/``Inf`` are rejected).  Booleans are accepted only where the
    grammar explicitly allows them (comparison/ordering operators reject them
    so that ``True`` is never silently treated as ``1``).
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return allow_bool
    if isinstance(value, str):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    return False


def validate_expr(node: Any) -> None:
    """Recursively validate a filter AST according to README section 1."""
    if not isinstance(node, dict):
        raise FilterSchemaError("filter node must be a JSON object")
    op = node.get("op")
    if not isinstance(op, str) or not op:
        raise FilterSchemaError("filter node is missing a valid non-empty 'op'")

    if op in ("and", "or"):
        args = node.get("args")
        if not isinstance(args, list) or len(args) == 0:
            raise FilterSchemaError(f"{op}: 'args' must be a non-empty list of expressions")
        for index, child in enumerate(args):
            try:
                validate_expr(child)
            except FilterSchemaError as exc:
                raise FilterSchemaError(f"{op}.args[{index}] is invalid: {exc}") from None
        return

    if op == "not":
        arg = node.get("arg")
        if not isinstance(arg, dict):
            raise FilterSchemaError("not: 'arg' must be a filter expression object")
        validate_expr(arg)
        return

    if op not in ATOM_OPS:
        raise FilterSchemaError(f"unsupported filter operator: {op!r}")

    field = node.get("field")
    if not _valid_field(field):
        raise FilterSchemaError(f"{op}: 'field' must be a non-empty string without whitespace")

    if op == "exists":
        if set(node.keys()) != {"op", "field"}:
            raise FilterSchemaError("exists: node may only contain 'op' and 'field'")
        return

    if op in ("eq", "ne", "contains"):
        if "value" not in node or not _is_allowed_scalar(node["value"], allow_bool=True):
            raise FilterSchemaError(
                f"{op}: 'value' must be one of str/int/float/bool and must not be null, "
                "NaN or Infinity"
            )
        return

    if op in ORDER_OPS:
        value = node.get("value")
        numeric = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        if not (isinstance(value, str) or numeric):
            raise FilterSchemaError(
                f"{op}: 'value' must be a finite number (booleans are rejected) or a string"
            )
        return

    if op == "in":
        values = node.get("values")
        if not isinstance(values, list) or len(values) == 0:
            raise FilterSchemaError("in: 'values' must be a non-empty list")
        for index, item in enumerate(values):
            if not _is_allowed_scalar(item, allow_bool=True):
                raise FilterSchemaError(
                    f"in: values[{index}] must be one of str/int/float/bool and must not be "
                    "null, NaN or Infinity"
                )
        return

    if op == "regex":
        pattern = node.get("pattern")
        if not isinstance(pattern, str):
            raise FilterSchemaError("regex: 'pattern' must be a string")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise FilterSchemaError(f"regex: pattern {pattern!r} failed to compile: {exc}") from None
        return

    raise FilterSchemaError(f"unsupported filter operator: {op!r}")


def validate_capabilities(capabilities: Any) -> dict:
    """Validate and normalise planner capabilities."""
    if not isinstance(capabilities, dict):
        raise FilterSchemaError("capabilities must be an object")

    indexed = capabilities.get("indexed_fields", [])
    if not isinstance(indexed, list) or not all(_valid_field(f) for f in indexed):
        raise FilterSchemaError("capabilities.indexed_fields must be a list of valid field name strings")

    supported = capabilities.get("supported_ops", DEFAULT_SUPPORTED_OPS)
    if not isinstance(supported, list) or not all(isinstance(op, str) and op for op in supported):
        raise FilterSchemaError("capabilities.supported_ops must be a list of operator strings")
    for op in supported:
        if op not in ATOM_OPS:
            raise FilterSchemaError(f"capabilities.supported_ops contains unknown operator: {op!r}")

    return {"indexed_fields": list(indexed), "supported_ops": list(supported)}


def validate_documents(documents: Any) -> None:
    """Validate the document list schema (unique non-empty id + dict meta)."""
    if not isinstance(documents, list):
        raise FilterSchemaError("documents must be a list")
    seen_ids: set[str] = set()
    for index, doc in enumerate(documents):
        if not isinstance(doc, dict):
            raise FilterSchemaError(f"documents[{index}] must be an object")
        doc_id = doc.get("id")
        if not isinstance(doc_id, str) or not doc_id:
            raise FilterSchemaError(f"documents[{index}]: 'id' must be a non-empty string")
        if doc_id in seen_ids:
            raise FilterSchemaError(f"documents[{index}]: duplicate document id {doc_id!r}")
        seen_ids.add(doc_id)
        if not isinstance(doc.get("meta"), dict):
            raise FilterSchemaError(f"document {doc_id!r}: 'meta' must be an object")


# ---------------------------------------------------------------------------
# Kleene three-valued evaluation
# ---------------------------------------------------------------------------

def _not3(value: str) -> str:
    if value == TRUE:
        return FALSE
    if value == FALSE:
        return TRUE
    return UNKNOWN


def _and3(values: Any) -> str:
    values = list(values)
    if any(v == FALSE for v in values):
        return FALSE
    if all(v == TRUE for v in values):
        return TRUE
    return UNKNOWN


def _or3(values: Any) -> str:
    values = list(values)
    if any(v == TRUE for v in values):
        return TRUE
    if all(v == FALSE for v in values):
        return FALSE
    return UNKNOWN


def _value_category(value: Any) -> str | None:
    """Strict scalar category used for type-compatibility rules.

    ``bool`` is its own category so that ``True`` never compares equal to ``1``
    under the metadata filter's strict typing.
    """
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str"
    return None


def _compatible(field_value: Any, expected_value: Any) -> bool:
    """Whether a metadata value and an expression value share a compatible type."""
    left = _value_category(field_value)
    right = _value_category(expected_value)
    return left is not None and left == right


def evaluate_filter(expr: dict, meta: dict) -> str:
    """Evaluate ``expr`` against ``meta`` using Kleene three-valued logic.

    Returns one of ``"TRUE"``, ``"FALSE"`` or ``"UNKNOWN"``. Documents are kept
    by the execution layer only when the result is exactly ``"TRUE"``.
    """
    validate_expr(expr)
    if not isinstance(meta, dict):
        raise FilterSchemaError("meta must be a dictionary")
    return _eval(expr, meta)


def _eval(node: dict, meta: dict) -> str:
    op = node["op"]

    if op == "and":
        return _and3(_eval(child, meta) for child in node["args"])
    if op == "or":
        return _or3(_eval(child, meta) for child in node["args"])
    if op == "not":
        return _not3(_eval(node["arg"], meta))

    field = node["field"]

    # exists is the only atom that never yields UNKNOWN.
    if op == "exists":
        return TRUE if field in meta and meta[field] is not None else FALSE

    # Every other predicate is UNKNOWN when the field is absent or null.
    if field not in meta or meta[field] is None:
        return UNKNOWN

    value = meta[field]

    if op in ("eq", "ne"):
        expected = node["value"]
        if not _compatible(value, expected):
            return UNKNOWN
        equal = value == expected
        return TRUE if (equal if op == "eq" else not equal) else FALSE

    if op in ORDER_OPS:
        expected = node["value"]
        if not _compatible(value, expected):
            return UNKNOWN
        try:
            if op == "gt":
                matched = value > expected
            elif op == "gte":
                matched = value >= expected
            elif op == "lt":
                matched = value < expected
            else:  # lte
                matched = value <= expected
        except TypeError:  # pragma: no cover - guarded by category compatibility
            return UNKNOWN
        return TRUE if matched else FALSE

    if op == "in":
        # TRUE on a compatible equal member; FALSE if at least one member is
        # type-compatible but none equals; UNKNOWN when every member is incompatible.
        has_compatible = False
        for member in node["values"]:
            if _compatible(value, member):
                has_compatible = True
                if value == member:
                    return TRUE
        return FALSE if has_compatible else UNKNOWN

    if op == "regex":
        if not isinstance(value, str):
            return UNKNOWN
        return TRUE if re.search(node["pattern"], value) is not None else FALSE

    if op == "contains":
        if not isinstance(value, list):
            return UNKNOWN
        target = node["value"]
        for element in value:
            if _compatible(element, target) and element == target:
                return TRUE
        return FALSE

    raise FilterSchemaError(f"unsupported filter operator: {op!r}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Algebraic normalisation: De Morgan push-down, flattening, canonicalisation
# ---------------------------------------------------------------------------

def _normalise(node: dict) -> dict:
    """Push negations to leaves and remove double negations (step 1)."""
    op = node["op"]
    if op == "not":
        return _negate(node["arg"])
    if op in ("and", "or"):
        return {"op": op, "args": [_normalise(child) for child in node["args"]]}
    return dict(node)


def _negate(node: dict) -> dict:
    """Return the De Morgan-normalised expression equivalent to ``not(node)``."""
    op = node["op"]
    if op == "not":
        # not(not(x)) -> x
        return _normalise(node["arg"])
    if op == "and":
        return {"op": "or", "args": [_negate(child) for child in node["args"]]}
    if op == "or":
        return {"op": "and", "args": [_negate(child) for child in node["args"]]}
    reversed_op = _LEAF_REVERSAL.get(op)
    if reversed_op is not None:
        inverted = dict(node)
        inverted["op"] = reversed_op
        return inverted
    # not(exists) / not(in) / not(regex) / not(contains) stay wrapped.
    return {"op": "not", "arg": dict(node)}


def _flatten(node: dict) -> dict:
    """Flatten nested same-operator and/or nodes (step 2)."""
    op = node["op"]
    if op in ("and", "or"):
        flattened_args: list[dict] = []
        for child in node["args"]:
            flat_child = _flatten(child)
            if flat_child["op"] == op:
                flattened_args.extend(flat_child["args"])
            else:
                flattened_args.append(flat_child)
        return {"op": op, "args": flattened_args}
    if op == "not":
        return {"op": "not", "arg": _flatten(node["arg"])}
    return dict(node)


def _canonical_key(node: dict) -> str:
    """Deterministic serialisation key used for sorting and de-duplication."""
    return json.dumps(node, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _canonical_args(args: list[dict]) -> list[dict]:
    """De-duplicate identical nodes and sort the rest by a deterministic key."""
    unique: dict[str, dict] = {}
    for node in args:
        unique.setdefault(_canonical_key(node), node)
    return [unique[key] for key in sorted(unique)]


def _canonicalise(node: dict) -> dict:
    """Recursively sort and de-duplicate the arguments of every and/or node."""
    op = node["op"]
    if op in ("and", "or"):
        return {"op": op, "args": _canonical_args([_canonicalise(child) for child in node["args"]])}
    if op == "not":
        return {"op": "not", "arg": _canonicalise(node["arg"])}
    return dict(node)


# ---------------------------------------------------------------------------
# Contradiction detection and interval folding (step 3)
# ---------------------------------------------------------------------------

def _child_field(child: dict) -> Any:
    """Return the field a direct leaf child binds to, or ``None`` for composites."""
    if child["op"] == "not":
        arg = child.get("arg")
        return arg.get("field") if isinstance(arg, dict) else None
    return child.get("field")


def _same_scalar(left: Any, right: Any) -> bool:
    """Strict scalar equality: same category (bool/num/str) and Python equality."""
    return _compatible(left, right) and left == right


def _simplify(node: dict) -> Any:
    """Recursively simplify a normalised tree.

    Returns a simplified node dict or the :data:`_UNSAT` sentinel when the
    sub-tree is statically unsatisfiable.
    """
    op = node["op"]

    if op == "and":
        children = [_simplify(child) for child in node["args"]]
        if any(child is _UNSAT for child in children):
            return _UNSAT
        return _simplify_and(children)

    if op == "or":
        children = [_simplify(child) for child in node["args"]]
        live = [child for child in children if child is not _UNSAT]
        if not live:
            return _UNSAT  # every branch is statically false
        if len(live) == 1:
            return live[0]  # single surviving branch: drop the or
        return {"op": "or", "args": _canonical_args(live)}

    # After De Morgan push-down a ``not`` only wraps an atomic predicate, and
    # atoms carry no intra-node contradictions.
    return dict(node)


def _simplify_and(children: list[dict]) -> Any:
    """Apply same-conjunction contradiction checks and interval folding."""
    # Group direct field-bound leaves by field; composite (e.g. or) children
    # are tracked separately and never participate in cross-atom folding.
    by_field: dict[Any, list[dict]] = {}
    for child in children:
        field = _child_field(child)
        if field is not None:
            by_field.setdefault(field, []).append(child)

    # -- Explicit contradiction checks -------------------------------------
    for field, nodes in by_field.items():
        has_exists = any(n["op"] == "exists" for n in nodes)
        negated_exists = [
            n for n in nodes
            if n["op"] == "not" and isinstance(n.get("arg"), dict) and n["arg"]["op"] == "exists"
        ]

        # exists(f) AND not(exists(f))
        if has_exists and negated_exists:
            return _UNSAT

        # not(exists(f)) together with any direct predicate that can only be
        # TRUE when f is present and non-null (comparisons, in/regex/contains
        # and their remaining not-wrappers all evaluate to UNKNOWN on a missing
        # field, hence can never be TRUE inside this conjunction).
        if negated_exists:
            for node in nodes:
                if node["op"] == "exists":
                    continue
                if node["op"] == "not" and node["arg"]["op"] == "exists":
                    continue
                return _UNSAT

        eq_nodes = [n for n in nodes if n["op"] == "eq"]
        ne_nodes = [n for n in nodes if n["op"] == "ne"]

        # Two equality constraints on the same field: incompatible types or
        # different values can never hold simultaneously.
        for i in range(len(eq_nodes)):
            for j in range(i + 1, len(eq_nodes)):
                if not _same_scalar(eq_nodes[i]["value"], eq_nodes[j]["value"]):
                    return _UNSAT

        # eq(f, v) AND ne(f, w) is contradictory only when v and w are
        # type-compatible and equal.  Compatible-but-different ne is a useful
        # narrowing and is retained.
        for eq_node in eq_nodes:
            for ne_node in ne_nodes:
                if _same_scalar(eq_node["value"], ne_node["value"]):
                    return _UNSAT

    # -- Numeric / ordered interval intersection and folding ----------------
    consumed_keys: set[str] = set()
    replacements: list[dict] = []

    for field, nodes in by_field.items():
        # Each constraint is ("lo"|"hi", bound_value, inclusive).
        constraints: list[tuple[str, Any, bool]] = []
        has_bool_equality = False

        for node in nodes:
            op = node["op"]
            if op == "gt":
                constraints.append(("lo", node["value"], False))
                consumed_keys.add(_canonical_key(node))
            elif op == "gte":
                constraints.append(("lo", node["value"], True))
                consumed_keys.add(_canonical_key(node))
            elif op == "lt":
                constraints.append(("hi", node["value"], False))
                consumed_keys.add(_canonical_key(node))
            elif op == "lte":
                constraints.append(("hi", node["value"], True))
                consumed_keys.add(_canonical_key(node))
            elif op == "eq":
                category = _value_category(node["value"])
                if category in ("num", "str"):
                    # An equality is a closed point interval [v, v].
                    constraints.append(("lo", node["value"], True))
                    constraints.append(("hi", node["value"], True))
                    consumed_keys.add(_canonical_key(node))
                elif category == "bool":
                    has_bool_equality = True

        categories = {_value_category(bound) for _, bound, _ in constraints}
        if has_bool_equality and constraints:
            # eq(f, true/false) cannot intersect any ordered numeric/string range.
            return _UNSAT
        if len(categories) > 1:
            # e.g. eq(f, "zh") AND gt(f, 10): the eq value and the interval
            # bounds have incompatible types.
            return _UNSAT
        if not constraints:
            continue

        lower = None  # [value, inclusive]
        upper = None
        for side, bound, inclusive in constraints:
            if side == "lo":
                if lower is None:
                    lower = [bound, inclusive]
                elif bound > lower[0]:
                    lower = [bound, inclusive]
                elif bound == lower[0]:
                    # Same boundary: the intersection requires both incidences.
                    lower[1] = lower[1] and inclusive
            else:
                if upper is None:
                    upper = [bound, inclusive]
                elif bound < upper[0]:
                    upper = [bound, inclusive]
                elif bound == upper[0]:
                    upper[1] = upper[1] and inclusive

        if lower is not None and upper is not None:
            lo_value, lo_inc = lower
            hi_value, hi_inc = upper

            if lo_value > hi_value:
                return _UNSAT  # empty intersection (e.g. x > 10 AND x <= 10)
            if lo_value == hi_value and not (lo_inc and hi_inc):
                return _UNSAT  # point excluded by at least one strict bound

            if lo_value == hi_value and lo_inc and hi_inc:
                # Closed point intersection -> single equality.
                replacements.append({"op": "eq", "field": field, "value": lo_value})
                continue

        # Emit at most one tightened lower bound and one tightened upper bound.
        # A one-sided group (e.g. a lone gte) only has the side it constrains.
        if lower is not None:
            lo_value, lo_inc = lower
            replacements.append({
                "op": "gte" if lo_inc else "gt",
                "field": field,
                "value": lo_value,
            })
        if upper is not None:
            hi_value, hi_inc = upper
            replacements.append({
                "op": "lte" if hi_inc else "lt",
                "field": field,
                "value": hi_value,
            })

    kept = [child for child in children if _canonical_key(child) not in consumed_keys]
    final_args = _canonical_args(kept + replacements)

    if len(final_args) == 1:
        return final_args[0]  # drop the redundant conjunction wrapper
    return {"op": "and", "args": final_args}


# ---------------------------------------------------------------------------
# Safe pushdown splitting (step 4) and execution
# ---------------------------------------------------------------------------

def _is_fully_pushable(node: dict, indexed: set[str], supported: set[str]) -> bool:
    """Recursively decide whether a node can be evaluated by the index layer.

    Atomic predicates need their operator in ``supported_ops`` **and** their
    field in ``indexed_fields``; ``not`` follows its child; ``and``/``or`` are
    pushable only when *every* child is pushable.  In particular an ``or``
    containing a single non-pushable branch is not split apart: the whole
    sub-tree stays in the residual.
    """
    op = node.get("op")
    if op in ("and", "or"):
        return all(_is_fully_pushable(child, indexed, supported) for child in node["args"])
    if op == "not":
        return _is_fully_pushable(node["arg"], indexed, supported)
    return op in supported and node.get("field") in indexed


def _wrap_items(items: list[dict]) -> dict | None:
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    return {"op": "and", "args": items}


def plan_filter(expr: dict, capabilities: dict) -> dict:
    """Optimise ``expr`` and produce the two-stage pushdown/residual plan."""
    validate_expr(expr)
    caps = validate_capabilities(capabilities)
    indexed = set(caps["indexed_fields"])
    supported = set(caps["supported_ops"])

    # Steps 1-3: De Morgan -> flatten -> canonical sort/dedup -> simplify/fold.
    optimised = _simplify(_canonicalise(_flatten(_normalise(expr))))

    if optimised is _UNSAT:
        return {
            "short_circuit_empty": True,
            "pushdown": None,
            "residual": None,
        }

    # The optimised top-level expression is treated as a conjunction of items.
    if optimised["op"] == "and":
        top_items = optimised["args"]
    else:
        top_items = [optimised]

    push_items: list[dict] = []
    residual_items: list[dict] = []
    for item in top_items:
        if _is_fully_pushable(item, indexed, supported):
            push_items.append(item)
        else:
            residual_items.append(item)

    return {
        "short_circuit_empty": False,
        "pushdown": _wrap_items(push_items),
        "residual": _wrap_items(residual_items),
    }


def execute_filter(expr: dict, capabilities: dict, documents: list[dict]) -> dict:
    """Build the plan and run pushdown candidate selection plus residual re-check."""
    validate_expr(expr)
    validate_capabilities(capabilities)
    validate_documents(documents)

    plan = plan_filter(expr, capabilities)

    if plan["short_circuit_empty"]:
        return {"plan": plan, "candidate_ids": [], "matched_ids": []}

    pushdown = plan["pushdown"]
    residual = plan["residual"]

    candidates: list[dict] = []
    for doc in documents:
        if pushdown is None or evaluate_filter(pushdown, doc["meta"]) == TRUE:
            candidates.append(doc)

    matched = [
        doc for doc in candidates
        if residual is None or evaluate_filter(residual, doc["meta"]) == TRUE
    ]

    return {
        "plan": plan,
        "candidate_ids": [doc["id"] for doc in candidates],
        "matched_ids": [doc["id"] for doc in matched],
    }


# ---------------------------------------------------------------------------
# Case payload execution
# ---------------------------------------------------------------------------

def evaluate_case(payload: dict) -> dict:
    """Validate a top-level case payload and execute all of its operations."""
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise FilterSchemaError("case payload requires a non-empty string 'name'")

    operations = payload.get("operations")
    if not isinstance(operations, list) or len(operations) == 0:
        raise FilterSchemaError("case payload requires a non-empty 'operations' list")

    results: list[dict] = []
    for index, item in enumerate(operations):
        if not isinstance(item, dict):
            raise FilterSchemaError(f"operations[{index}] must be an object")
        op = item.get("op")

        if op == "eval":
            if "filter" not in item or "meta" not in item:
                raise FilterSchemaError(f"operations[{index}] eval requires 'filter' and 'meta'")
            results.append({"op": "eval", "result": evaluate_filter(item["filter"], item["meta"])})

        elif op == "plan":
            if "filter" not in item or "capabilities" not in item:
                raise FilterSchemaError(f"operations[{index}] plan requires 'filter' and 'capabilities'")
            results.append({"op": "plan", "plan": plan_filter(item["filter"], item["capabilities"])})

        elif op == "execute":
            for key in ("filter", "capabilities", "documents"):
                if key not in item:
                    raise FilterSchemaError(
                        f"operations[{index}] execute requires {key!r}"
                    )
            outcome = execute_filter(item["filter"], item["capabilities"], item["documents"])
            results.append({"op": "execute", **outcome})

        else:
            raise FilterSchemaError(f"operations[{index}] has unsupported op: {op!r}")

    return {"name": payload["name"], "valid": True, "results": results, "error": None}

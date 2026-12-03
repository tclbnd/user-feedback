"""GraphQL document analysis and guard engine.

Pipeline implemented per README.md:

1. Parse (syntax errors surface as SYNTAX_ERROR results).
2. Operation selection validation (NO_OPERATION, DUPLICATE_OPERATION,
   ANONYMOUS_NOT_ALONE, OPERATION_NAME_REQUIRED, UNKNOWN_OPERATION).
3. Document-wide fragment validation (DUPLICATE_FRAGMENT,
   UNDEFINED_FRAGMENT, FRAGMENT_CYCLE, UNUSED_FRAGMENT).
4. Static @skip/@include pruning with variable/default resolution
   (INVALID_DIRECTIVE_ARG).
5. Cycle-safe, fragment-transparent expansion computing response paths,
   depth and complexity with introspection ignoring, a field cost table and
   first/last/limit style multipliers (INVALID_MULTIPLIER,
   MAX_DEPTH_EXCEEDED, MAX_COMPLEXITY_EXCEEDED).
6. evaluate_case validates the JSON case schema and dispatches parse/analyze.
"""

from .parser import GraphQLSyntaxError, parse_document


class GuardError(ValueError):
    """Raised on invalid input cases (schema-level violations)."""


DEFAULT_MULTIPLIER_ARGS = ["first", "last", "limit"]
ROOT_TYPE_NAMES = {
    "query": "Query",
    "mutation": "Mutation",
    "subscription": "Subscription",
}

_MISSING = object()


def _is_real_int(value):
    """A strict int: bool is not accepted as an integer."""
    return isinstance(value, int) and not isinstance(value, bool)


def normalize_policy(policy):
    """Validate a policy mapping and return a fully defaulted copy."""
    if policy is None:
        return {
            "max_depth": None,
            "max_complexity": None,
            "ignore_introspection": True,
            "field_costs": {},
            "multiplier_args": list(DEFAULT_MULTIPLIER_ARGS),
        }
    if not isinstance(policy, dict):
        raise GuardError("policy must be an object")

    normalized = {
        "max_depth": None,
        "max_complexity": None,
        "ignore_introspection": True,
        "field_costs": {},
        "multiplier_args": list(DEFAULT_MULTIPLIER_ARGS),
    }

    if "max_depth" in policy and policy["max_depth"] is not None:
        value = policy["max_depth"]
        if not _is_real_int(value) or value < 1:
            raise GuardError("policy.max_depth must be an integer >= 1 or null")
        normalized["max_depth"] = value

    if "max_complexity" in policy and policy["max_complexity"] is not None:
        value = policy["max_complexity"]
        if not _is_real_int(value) or value < 1:
            raise GuardError(
                "policy.max_complexity must be an integer >= 1 or null"
            )
        normalized["max_complexity"] = value

    if "ignore_introspection" in policy:
        value = policy["ignore_introspection"]
        if not isinstance(value, bool):
            raise GuardError("policy.ignore_introspection must be a boolean")
        normalized["ignore_introspection"] = value

    if "field_costs" in policy:
        costs = policy["field_costs"]
        if not isinstance(costs, dict):
            raise GuardError("policy.field_costs must be an object")
        field_costs = {}
        for key, cost in costs.items():
            if not isinstance(key, str):
                raise GuardError("policy.field_costs keys must be strings")
            if not _is_real_int(cost) or cost < 0:
                raise GuardError(
                    "policy.field_costs[%r] must be an integer >= 0" % key
                )
            field_costs[key] = cost
        normalized["field_costs"] = field_costs

    if "multiplier_args" in policy:
        args = policy["multiplier_args"]
        if not isinstance(args, list):
            raise GuardError(
                "policy.multiplier_args must be a list of non-empty strings"
            )
        for name in args:
            if not isinstance(name, str) or not name:
                raise GuardError(
                    "policy.multiplier_args entries must be non-empty strings"
                )
        normalized["multiplier_args"] = list(args)

    return normalized


def normalize_variables(variables):
    if variables is None:
        return {}
    if not isinstance(variables, dict):
        raise GuardError("variables must be an object")
    return dict(variables)


def _literal_value(node):
    """Convert a literal value node to native Python data."""
    kind = node["kind"]
    if kind == "list":
        return [_literal_value(item) for item in node["value"]]
    if kind == "object":
        return {key: _literal_value(item) for key, item in node["value"].items()}
    return node["value"]


def _resolve_value(node, variables, defaults):
    """Resolve a value node against runtime variables and op defaults.

    Returns the native Python value, or _MISSING when a variable has no
    runtime value and no default.
    """
    if node["kind"] == "variable":
        name = node["value"]
        if name in variables:
            return variables[name]
        default_node = defaults.get(name)
        if default_node is not None:
            return _literal_value(default_node)
        return _MISSING
    return _literal_value(node)


def _eval_conditional(directive, resolve):
    """Evaluate a skip/include directive's single if argument.

    Returns (ok, bool_value). ok is False for malformed directives or
    non-boolean/unresolvable if values.
    """
    arguments = directive.get("arguments") or {}
    if set(arguments.keys()) != {"if"}:
        return False, None
    value = resolve(arguments["if"])
    if value is _MISSING or not isinstance(value, bool):
        return False, None
    return True, value


def _iter_spreads(selections):
    """Yield every FragmentSpread node inside a selection tree."""
    for selection in selections:
        kind = selection["kind"]
        if kind == "FragmentSpread":
            yield selection
        elif kind == "Field":
            if selection.get("selection_set"):
                yield from _iter_spreads(selection["selection_set"])
        elif kind == "InlineFragment":
            yield from _iter_spreads(selection["selection_set"])


def _has_fragment_cycle(names, edges):
    """Detect a direct or indirect cycle in the fragment reference graph."""
    color = {name: 0 for name in names}  # 0=white, 1=gray, 2=black

    def visit(name):
        color[name] = 1
        for target in edges.get(name, ()):
            if target not in color:
                continue
            if color[target] == 1:
                return True
            if color[target] == 0 and visit(target):
                return True
        color[name] = 2
        return False

    for name in names:
        if color[name] == 0 and visit(name):
            return True
    return False


def _extract_arguments(ast):
    """Return normalized argument records for fields carrying arguments.

    Records are produced in document traversal order:
    {"path", "alias", "field", "arguments": {name: value_node}}.
    """
    records = []

    def walk(selections, prefix):
        for selection in selections:
            if selection["kind"] == "Field":
                segment = selection["alias"] or selection["name"]
                path = prefix + "." + segment if prefix else segment
                if selection["arguments"]:
                    records.append(
                        {
                            "path": path,
                            "alias": selection["alias"],
                            "field": selection["name"],
                            "arguments": dict(selection["arguments"]),
                        }
                    )
                walk(selection.get("selection_set") or [], path)
            elif selection["kind"] == "InlineFragment":
                walk(selection["selection_set"], prefix)
            # Fragment spreads are transparent here; the referenced fragment
            # definition is traversed on its own in document order.

    for definition in ast["definitions"]:
        if definition["kind"] in ("OperationDefinition", "FragmentDefinition"):
            walk(definition["selection_set"], "")
    return records


def _parse_result(document):
    try:
        ast = parse_document(document)
    except GraphQLSyntaxError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "operations": [],
            "fragments": [],
            "extracted_args": [],
        }

    operations = []
    for definition in ast["definitions"]:
        if definition["kind"] == "OperationDefinition":
            operations.append(
                {
                    "type": definition["operation"],
                    "name": definition["name"],
                    "variables": [
                        {
                            "name": var["name"],
                            "type": var["type"],
                            "default": var["default"],
                        }
                        for var in definition["variables"]
                    ],
                }
            )

    fragments = [
        {"name": definition["name"], "type_condition": definition["type_condition"]}
        for definition in ast["definitions"]
        if definition["kind"] == "FragmentDefinition"
    ]

    return {
        "ok": True,
        "error": None,
        "operations": operations,
        "fragments": fragments,
        "extracted_args": _extract_arguments(ast),
    }


def _syntax_error_result():
    return {
        "allowed": False,
        "errors": ["SYNTAX_ERROR"],
        "operation": None,
        "depth": None,
        "complexity": None,
        "resolved_fields": [],
        "used_fragments": [],
        "unused_fragments": [],
    }


def analyze_query(document, operation_name=None, variables=None, policy=None):
    """Validate and guard one GraphQL document.

    Returns the result dict described in README.md: allowed, errors,
    operation, depth, complexity, resolved_fields, used_fragments and
    unused_fragments.
    """
    if not isinstance(document, str):
        raise GuardError("document must be a string")
    pol = normalize_policy(policy)
    runtime_variables = normalize_variables(variables)

    try:
        ast = parse_document(document)
    except GraphQLSyntaxError:
        return _syntax_error_result()

    definitions = ast["definitions"]
    operations = [
        definition
        for definition in definitions
        if definition["kind"] == "OperationDefinition"
    ]
    fragment_definitions = [
        definition
        for definition in definitions
        if definition["kind"] == "FragmentDefinition"
    ]

    errors = []

    def add_error(code):
        if code not in errors:
            errors.append(code)

    # -- Operation selection ------------------------------------------------
    if not operations:
        return {
            "allowed": False,
            "errors": ["NO_OPERATION"],
            "operation": None,
            "depth": None,
            "complexity": None,
            "resolved_fields": [],
            "used_fragments": [],
            "unused_fragments": [],
        }

    named_operations = [op["name"] for op in operations if op["name"] is not None]
    if len(named_operations) != len(set(named_operations)):
        add_error("DUPLICATE_OPERATION")
    if len(operations) > 1 and any(op["name"] is None for op in operations):
        add_error("ANONYMOUS_NOT_ALONE")

    selected = None
    if operation_name is None:
        if len(operations) == 1:
            selected = operations[0]
        else:
            add_error("OPERATION_NAME_REQUIRED")
    else:
        matches = [op for op in operations if op["name"] == operation_name]
        if not matches:
            add_error("UNKNOWN_OPERATION")
        else:
            selected = matches[0]
            if len(matches) > 1:
                add_error("DUPLICATE_OPERATION")

    if selected is None:
        return {
            "allowed": False,
            "errors": errors,
            "operation": None,
            "depth": None,
            "complexity": None,
            "resolved_fields": [],
            "used_fragments": [],
            "unused_fragments": [],
        }

    # -- Fragment graph validation (document-wide, directive independent) --
    frags = {}
    duplicate_fragment_names = set()
    for fragment in fragment_definitions:
        if fragment["name"] in frags:
            duplicate_fragment_names.add(fragment["name"])
        else:
            frags[fragment["name"]] = fragment
    if duplicate_fragment_names:
        add_error("DUPLICATE_FRAGMENT")

    edges = {}
    all_spread_names = set()
    seed_spreads = []
    for operation in operations:
        for spread in _iter_spreads(operation["selection_set"]):
            all_spread_names.add(spread["name"])
            seed_spreads.append(spread["name"])
    for fragment in fragment_definitions:
        targets = [
            spread["name"]
            for spread in _iter_spreads(fragment["selection_set"])
        ]
        edges[fragment["name"]] = targets
        all_spread_names.update(targets)

    if any(name not in frags for name in all_spread_names):
        add_error("UNDEFINED_FRAGMENT")

    graph_edges = {
        name: [target for target in targets if target in frags]
        for name, targets in edges.items()
    }
    if _has_fragment_cycle(list(frags.keys()), graph_edges):
        # Cycles are reported even when the spread is guarded by
        # @skip(if: true): the graph scan ignores directives entirely.
        add_error("FRAGMENT_CYCLE")

    reachable = set()
    stack = list(seed_spreads)
    while stack:
        name = stack.pop()
        if name in reachable or name not in frags:
            continue
        reachable.add(name)
        for target in graph_edges.get(name, []):
            if target not in reachable:
                stack.append(target)
    unused_fragments = sorted(name for name in frags if name not in reachable)
    if unused_fragments:
        add_error("UNUSED_FRAGMENT")

    # -- Pruning + expansion + cost/depth -----------------------------------
    defaults = {
        var["name"]: var["default"] for var in selected["variables"]
    }
    field_costs = pol["field_costs"]
    multiplier_args = set(pol["multiplier_args"])
    ignore_introspection = pol["ignore_introspection"]

    resolved_fields = []
    used_fragments = set()

    def resolve(node):
        return _resolve_value(node, runtime_variables, defaults)

    def evaluate_directives(directives):
        """Return True when the node survives skip/include pruning.

        Records INVALID_DIRECTIVE_ARG for duplicate conditional directives,
        unknown/missing arguments or non-boolean/unresolvable if values.
        """
        skip_dirs = [d for d in directives if d["name"] == "skip"]
        include_dirs = [d for d in directives if d["name"] == "include"]
        if len(skip_dirs) > 1 or len(include_dirs) > 1:
            add_error("INVALID_DIRECTIVE_ARG")

        skip = False
        include = True
        for directive in skip_dirs:
            ok, value = _eval_conditional(directive, resolve)
            if not ok:
                add_error("INVALID_DIRECTIVE_ARG")
            elif value:
                skip = True
        for directive in include_dirs:
            ok, value = _eval_conditional(directive, resolve)
            if not ok:
                add_error("INVALID_DIRECTIVE_ARG")
            elif not value:
                include = False

        return (not skip) and include

    def field_multiplier(field):
        """Product of active multiplier-argument factors for one field."""
        multiplier = 1
        for arg_name, value_node in field["arguments"].items():
            if arg_name not in multiplier_args:
                continue
            value = resolve(value_node)
            if value is _MISSING or value is None:
                # Unprovided variable or explicit null -> factor 1.
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                add_error("INVALID_MULTIPLIER")
                continue
            multiplier *= value
        return multiplier

    def evaluate_field(field, parent_type, prefix, active_fragments):
        name = field["name"]
        segment = field["alias"] if field["alias"] else name
        path = prefix + "." + segment if prefix else segment
        resolved_fields.append(path)

        # Introspection fields are recorded but contribute no depth/cost and
        # their subtrees are skipped entirely.
        if ignore_introspection and name.startswith("__"):
            return 0, 0

        multiplier = field_multiplier(field)
        child_depth, child_cost = walk_selection(
            field.get("selection_set") or [],
            None,  # no schema type is inferred under a plain nested field
            path,
            active_fragments,
        )

        qualified = parent_type + "." + name if parent_type is not None else "None." + name
        base_cost = field_costs.get(qualified, field_costs.get(name, 1))
        cost = base_cost + multiplier * child_cost
        depth = 1 + child_depth
        return depth, cost

    def walk_selection(selections, parent_type, prefix, active_fragments):
        """Evaluate a selection list; return (max_depth, total_cost)."""
        depth = 0
        cost = 0
        for selection in selections:
            kind = selection["kind"]

            if kind == "Field":
                # Field-level @skip/@include prunes the field and its whole
                # subtree before any path/depth/cost is recorded.
                if not evaluate_directives(selection.get("directives", [])):
                    continue
                field_depth, field_cost = evaluate_field(
                    selection, parent_type, prefix, active_fragments
                )
                if field_depth > depth:
                    depth = field_depth
                cost += field_cost

            elif kind == "FragmentSpread":
                if not evaluate_directives(selection.get("directives", [])):
                    continue
                fragment_name = selection["name"]
                fragment = frags.get(fragment_name)
                if fragment is None:
                    # UNDEFINED_FRAGMENT already recorded document-wide.
                    continue
                used_fragments.add(fragment_name)
                if fragment_name in active_fragments:
                    # Cycle back-edge: stop expansion; FRAGMENT_CYCLE is
                    # reported by the graph check above.
                    continue
                fragment_depth, fragment_cost = walk_selection(
                    fragment["selection_set"],
                    fragment["type_condition"],
                    prefix,  # fragments are transparent for response paths
                    active_fragments | {fragment_name},
                )
                if fragment_depth > depth:
                    depth = fragment_depth
                cost += fragment_cost

            else:  # InlineFragment
                if not evaluate_directives(selection.get("directives", [])):
                    continue
                type_condition = selection.get("type_condition")
                inline_depth, inline_cost = walk_selection(
                    selection["selection_set"],
                    type_condition,
                    prefix,
                    active_fragments,
                )
                if inline_depth > depth:
                    depth = inline_depth
                cost += inline_cost

        return depth, cost

    depth, complexity = walk_selection(
        selected["selection_set"],
        ROOT_TYPE_NAMES[selected["operation"]],
        "",
        set(),
    )

    if pol["max_depth"] is not None and depth > pol["max_depth"]:
        add_error("MAX_DEPTH_EXCEEDED")
    if pol["max_complexity"] is not None and complexity > pol["max_complexity"]:
        add_error("MAX_COMPLEXITY_EXCEEDED")

    return {
        "allowed": not errors,
        "errors": errors,
        "operation": {"type": selected["operation"], "name": selected["name"]},
        "depth": depth,
        "complexity": complexity,
        "resolved_fields": resolved_fields,
        "used_fragments": sorted(used_fragments),
        "unused_fragments": unused_fragments,
    }


def evaluate_case(case, default_name="case"):
    """Validate a case object and evaluate every operation in order."""
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    else:
        name = default_name

    try:
        if not isinstance(case, dict):
            raise GuardError("case must be an object with an operations list")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise GuardError("case.operations must be a list")

        results = []
        for index, operation in enumerate(operations):
            if not isinstance(operation, dict):
                raise GuardError("operations[%d] must be an object" % index)
            op_kind = operation.get("op")
            document = operation.get("document")
            if not isinstance(document, str):
                raise GuardError(
                    "operations[%d].document must be a string" % index
                )

            if op_kind == "parse":
                result = _parse_result(document)
            elif op_kind == "analyze":
                result = analyze_query(
                    document,
                    operation.get("operation_name"),
                    operation.get("variables"),
                    operation.get("policy"),
                )
            else:
                raise GuardError("unsupported op: %r" % op_kind)

            results.append({"op": op_kind, **result})

        return {"name": name, "valid": True, "error": None, "results": results}
    except GuardError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

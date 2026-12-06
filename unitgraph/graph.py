"""Systemd unit parser, drop-in merger and dependency topology analyzer.

The implemented subset follows ``systemd.unit(5)`` and ``systemd.syntax(7)``
as constrained by the repository specification in ``README.md``:

* lexical parsing of ``[Section]`` headers, ``Key=Value`` directives,
  ``#``/``;`` full-line comments and backslash line continuations — a
  continuation is carried across full-line comment/blank lines that appear
  between the backslash line and the next fragment;
* merging a main unit with its ``*.conf`` drop-ins (main first, drop-ins in
  ASCII file-name order), with empty assignments resetting list keys and
  deleting scalar keys, and last-assignment-wins for scalars;
* single-pass template specifier expansion (``%%`` ``%n`` ``%N`` ``%p``
  ``%i``) bound to the instantiated unit name, so replacement text is never
  re-scanned;
* activation closure over ``Requires``/``BindsTo``/``Wants``;
* hard/soft missing-dependency reporting;
* ``Conflicts`` reporting inside the activation set;
* lexicographically smallest topological boot order over the in-set
  ``After``/``Before`` ordering graph, with SCC-accurate cycle nodes.
"""
from __future__ import annotations

import heapq
import re
from typing import Any

#: Unit type suffixes accepted by the case schema (systemd.unit(5)).
UNIT_SUFFIXES: tuple[str, ...] = (
    ".service", ".socket", ".target", ".timer", ".mount",
)

#: List keys whose value is a whitespace-separated word list. Assignments are
#: merged word-by-word with order-preserving de-duplication; an empty value
#: resets the whole list.
_SPACE_LIST_KEYS = {
    ("Unit", "Requires"), ("Unit", "Wants"), ("Unit", "BindsTo"),
    ("Unit", "PartOf"), ("Unit", "Conflicts"), ("Unit", "After"), ("Unit", "Before"),
    ("Install", "WantedBy"), ("Install", "RequiredBy"),
}

#: List keys whose value is one complete line per assignment (the line is
#: appended verbatim; an empty value resets the list).
_LINE_LIST_KEYS = {
    ("Service", "ExecStart"), ("Service", "ExecStartPre"),
    ("Service", "ExecStartPost"), ("Service", "Environment"),
}

#: Activation-dependency relations and whether a missing target is hard.
#: ``Requires``/``BindsTo`` are hard dependencies; ``Wants`` is soft.
_ACTIVATION_RELATIONS: tuple[tuple[str, bool], ...] = (
    ("Requires", True),
    ("BindsTo", True),
    ("Wants", False),
)

_SECTION_HEADER_RE = re.compile(r"^\[([^\[\]\r\n]+)\]$")


class UnitGraphError(ValueError):
    """Raised when unit syntax, a file name or a case schema is invalid."""


# ---------------------------------------------------------------------------
# File-name / schema validation
# ---------------------------------------------------------------------------

def _validate_unit_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise UnitGraphError("unit name must be a non-empty string")
    if "/" in name or "\\" in name:
        raise UnitGraphError(f"unit name must be a bare file name, got {name!r}")
    if not name.endswith(UNIT_SUFFIXES):
        raise UnitGraphError(
            f"unsupported unit suffix in {name!r}; supported suffixes: "
            + ", ".join(UNIT_SUFFIXES)
        )
    return name


def _validate_dropin_name(filename: Any) -> str:
    if not isinstance(filename, str) or not filename:
        raise UnitGraphError("drop-in file name must be a non-empty string")
    if "/" in filename or "\\" in filename or not filename.endswith(".conf"):
        raise UnitGraphError(
            f"invalid drop-in file name {filename!r}; expected a bare *.conf file"
        )
    if filename == ".conf":
        raise UnitGraphError(f"invalid drop-in file name {filename!r}")
    return filename


# ---------------------------------------------------------------------------
# Lexical parsing (systemd.syntax(7) subset)
# ---------------------------------------------------------------------------

def _trailing_backslashes(line: str) -> int:
    """Count consecutive trailing backslashes on a stripped line."""
    count = 0
    while count < len(line) and line[-1 - count] == "\\":
        count += 1
    return count


def _split_continuation(line: str) -> tuple[str, bool]:
    """Return ``(core, continued)`` for one stripped physical line.

    A line ends a continuation when it carries an odd number of trailing
    backslashes (the final one is the continuation marker and is removed).
    """
    if _trailing_backslashes(line) % 2 == 1:
        return line[:-1], True
    return line, False


def _logical_lines(text: str) -> list[str]:
    """Collapse backslash continuations into logical lines.

    While a continuation buffer is open, full-line comments (``#``/``;``)
    and blank lines are skipped — the continuation reaches across them to
    the next fragment. Every returned line is stripped of surrounding
    whitespace; continuation fragments are concatenated directly after the
    continuation backslash is removed (any spacing in the source is retained
    via the fragment characters themselves).
    """
    logical: list[str] = []
    buffer: str | None = None

    for raw in text.splitlines():
        line = raw.strip()

        if buffer is not None:
            # Inside a continued directive: comments and blanks are ignored
            # rather than terminating the continuation.
            if not line or line[0] in "#;":
                continue
            core, continued = _split_continuation(line)
            buffer += core
            if not continued:
                logical.append(buffer)
                buffer = None
            continue

        if not line:
            continue
        if line[0] in "#;":
            # Full-line comment: never part of the directive stream.
            continue

        core, continued = _split_continuation(line)
        if continued:
            buffer = core
        else:
            logical.append(core)

    if buffer is not None:  # continuation run to EOF
        logical.append(buffer)

    return logical


def parse_unit_text(text: str) -> list[tuple[str, str, str]]:
    """Parse unit/drop-in text into an ordered ``(section, key, value)`` stream.

    Section headers switch the current section; ``#``/``;`` full-line
    comments and blank lines are ignored; backslash continuations are joined
    (also across intervening comment lines). Inline ``#`` characters that are
    not the first non-whitespace character of a line are part of the value,
    matching systemd unit syntax.
    """
    if not isinstance(text, str):
        raise UnitGraphError("unit text must be a string")

    directives: list[tuple[str, str, str]] = []
    section: str | None = None

    for line in _logical_lines(text):
        line = line.strip()
        if not line:
            continue
        if line[0] in "#;":
            continue

        header = _SECTION_HEADER_RE.match(line)
        if header is not None:
            section = header.group(1).strip()
            continue

        if "=" not in line:
            raise UnitGraphError(f"invalid unit line (missing '='): {line!r}")
        if section is None:
            raise UnitGraphError(f"directive appears before any section header: {line!r}")

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise UnitGraphError(f"empty directive key in line: {line!r}")
        directives.append((section, key, value))

    return directives


# ---------------------------------------------------------------------------
# Template specifier expansion (single pass)
# ---------------------------------------------------------------------------

def _unit_name_parts(unit_name: str) -> tuple[str, str, str, str]:
    """Return ``(full_name, name_without_suffix, template_prefix, instance)``.

    For ``app@blue.service`` this is ``("app@blue.service", "app@blue",
    "app", "blue")``; for a non-template ``db.service`` the prefix equals
    the suffix-less name and the instance is empty.
    """
    base = unit_name
    for suffix in UNIT_SUFFIXES:
        if unit_name.endswith(suffix):
            base = unit_name[: -len(suffix)]
            break

    if "@" in base:
        prefix, instance = base.split("@", 1)
    else:
        prefix, instance = base, ""

    return unit_name, base, prefix, instance


def expand_specifiers(value: str, unit_name: str) -> str:
    """Expand ``%%``, ``%n``, ``%N``, ``%p``, ``%i`` in a single scan.

    The scan is left-to-right and every replacement is emitted verbatim, so
    placeholder text produced by one substitution is never expanded again
    (single-pass rule). Unknown ``%X`` sequences are left untouched.
    """
    full, base, prefix, instance = _unit_name_parts(unit_name)
    replacements = {
        "%n": full,
        "%N": base,
        "%p": prefix,
        "%i": instance,
    }

    out: list[str] = []
    i = 0
    length = len(value)
    while i < length:
        char = value[i]
        if char == "%" and i + 1 < length:
            two = value[i:i + 2]
            if two == "%%":
                out.append("%")
                i += 2
                continue
            replacement = replacements.get(two)
            if replacement is not None:  # note: "" is a valid %i expansion
                out.append(replacement)
                i += 2
                continue
        out.append(char)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Main unit + drop-in merging
# ---------------------------------------------------------------------------

def merge_unit_with_dropins(
    unit_name: str,
    content: str,
    dropins: dict[str, str] | None = None,
) -> dict:
    """Merge the main unit text and its drop-ins into a normalized section dict.

    The main file is applied first, then drop-ins sorted by ASCII file name.
    Values are specifier-expanded against ``unit_name``. Space-list keys are
    order-preserving de-duplicated word lists; line-list keys accumulate one
    entry per assignment; other keys are scalars with last assignment wins.
    An empty assignment resets a list (to ``[]``) or deletes a scalar key.

    Returns ``{section: {key: str | list[str]}}`` with sections and keys
    sorted alphabetically.
    """
    _validate_unit_name(unit_name)
    if not isinstance(content, str):
        raise UnitGraphError(f"unit {unit_name!r} content must be a string")
    if dropins is not None and not isinstance(dropins, dict):
        raise UnitGraphError("dropins must be a mapping of file name to content")

    instructions = parse_unit_text(content)

    if dropins:
        # systemd applies drop-ins in lexical (ASCII) order of file name.
        for filename in sorted(dropins):
            _validate_dropin_name(filename)
            dropin_content = dropins[filename]
            if not isinstance(dropin_content, str):
                raise UnitGraphError(
                    f"drop-in {filename!r} for {unit_name!r} content must be a string"
                )
            instructions.extend(parse_unit_text(dropin_content))

    sections: dict[str, dict[str, Any]] = {}

    for section, key, raw_value in instructions:
        value = expand_specifiers(raw_value, unit_name)
        section_dict = sections.setdefault(section, {})
        slot = (section, key)

        if slot in _SPACE_LIST_KEYS:
            current = section_dict.get(key)
            if not isinstance(current, list):
                current = []
                section_dict[key] = current
            if value == "":
                # Empty assignment resets the list (systemd drop-in semantics).
                current.clear()
            else:
                for token in value.split():
                    if token not in current:
                        current.append(token)

        elif slot in _LINE_LIST_KEYS:
            current = section_dict.get(key)
            if not isinstance(current, list):
                current = []
                section_dict[key] = current
            if value == "":
                current.clear()
            else:
                current.append(value)

        else:
            if value == "":
                # Empty assignment removes the scalar directive entirely.
                section_dict.pop(key, None)
            else:
                section_dict[key] = value

    return {
        section: {key: sections[section][key] for key in sorted(sections[section])}
        for section in sorted(sections)
    }


# ---------------------------------------------------------------------------
# Dependency / conflict / topology analysis
# ---------------------------------------------------------------------------

def _as_list(value: Any) -> list[str]:
    """Coerce a merged directive value to a list of strings."""
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str) and value:
        return [value]
    return []


def _normalize_units(
    units: Any,
    target_units: list[str] | None,
) -> list[dict[str, Any]]:
    if not isinstance(units, list) or not units:
        raise UnitGraphError("analyze requires a non-empty 'units' list")

    normalized: list[dict[str, Any]] = []
    names: set[str] = set()

    for index, unit in enumerate(units):
        if not isinstance(unit, dict):
            raise UnitGraphError(f"units[{index}] must be an object")
        name = unit.get("name")
        if not isinstance(name, str) or not name.strip():
            raise UnitGraphError(f"units[{index}].name must be a non-empty string")
        _validate_unit_name(name)

        content = unit.get("content")
        if not isinstance(content, str):
            raise UnitGraphError(f"units[{index}] ({name}) content must be a string")

        dropins = unit.get("dropins")
        if dropins is not None:
            if not isinstance(dropins, dict):
                raise UnitGraphError(f"units[{index}] ({name}) dropins must be an object")
            for filename, dropin_content in dropins.items():
                _validate_dropin_name(filename)
                if not isinstance(dropin_content, str):
                    raise UnitGraphError(
                        f"drop-in {filename!r} of unit {name!r} content must be a string"
                    )

        if name in names:
            raise UnitGraphError(f"duplicate unit name in units list: {name!r}")
        names.add(name)
        normalized.append({"name": name, "content": content, "dropins": dropins})

    if target_units is not None:
        if not isinstance(target_units, list) or not target_units:
            raise UnitGraphError("target_units must be a non-empty list of unit names or null")
        for target in target_units:
            if not isinstance(target, str) or not target.strip():
                raise UnitGraphError("target_units entries must be non-empty strings")
            if target not in names:
                raise UnitGraphError(f"target_units references undefined unit: {target!r}")

    return normalized


def _activation_closure(
    seeds: list[str],
    merged: dict[str, dict[str, Any]],
) -> set[str]:
    """Fixed-point closure over Requires/BindsTo/Wants edges to defined units."""
    activated: set[str] = set()
    stack = list(seeds)
    while stack:
        name = stack.pop()
        if name in activated or name not in merged:
            continue
        activated.add(name)
        unit_section = merged[name].get("Unit", {})
        for relation, _hard in _ACTIVATION_RELATIONS:
            for target in _as_list(unit_section.get(relation)):
                if target in merged and target not in activated:
                    stack.append(target)
    return activated


def _build_order_edges(
    activated: set[str],
    merged: dict[str, dict[str, Any]],
) -> dict[str, set[str]]:
    """Build the After/Before ordering graph restricted to the activation set.

    ``After=t`` on ``u`` adds ``t -> u``; ``Before=t`` on ``u`` adds
    ``u -> t``. References outside the activation set are ignored.
    """
    edges: dict[str, set[str]] = {name: set() for name in activated}
    for unit in activated:
        unit_section = merged[unit].get("Unit", {})
        for target in _as_list(unit_section.get("After")):
            if target in activated:
                edges[target].add(unit)
        for target in _as_list(unit_section.get("Before")):
            if target in activated:
                edges[unit].add(target)
    return edges


def _lexicographic_toposort(
    nodes: list[str],
    edges: dict[str, set[str]],
) -> list[str]:
    """Lexicographically smallest topological order via min-heap Kahn."""
    indegree = {node: 0 for node in nodes}
    adjacency: dict[str, list[str]] = {node: [] for node in nodes}
    for source in nodes:
        for target in edges.get(source, ()):  # type: ignore[arg-type]
            if target in indegree:
                adjacency[source].append(target)
                indegree[target] += 1

    ready = [node for node in nodes if indegree[node] == 0]
    heapq.heapify(ready)
    order: list[str] = []

    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for target in sorted(adjacency[node]):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)

    return order


def _cycle_nodes(
    nodes: list[str],
    edges: dict[str, set[str]],
) -> list[str]:
    """Return exactly the nodes belonging to a directed cycle (SCC analysis).

    Uses Kosaraju's algorithm; a singleton SCC is cyclic only when it has a
    self-loop. Nodes downstream of a cycle but not part of it are excluded.
    """
    node_set = set(nodes)
    adjacency = {node: {nxt for nxt in edges.get(node, ()) if nxt in node_set} for node in nodes}
    reverse: dict[str, set[str]] = {node: set() for node in nodes}
    for source, targets in adjacency.items():
        for target in targets:
            reverse[target].add(source)

    # First Kosaraju pass: DFS finish order (iterative, deterministic).
    seen: set[str] = set()
    finish_order: list[str] = []
    for start in sorted(nodes):
        if start in seen:
            continue
        seen.add(start)
        stack: list[tuple[str, list[str]]] = [(start, sorted(adjacency[start]))]
        while stack:
            node, successors = stack[-1]
            advanced = False
            for nxt in successors:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, sorted(adjacency[nxt])))
                    advanced = True
                    break
            if not advanced:
                finish_order.append(node)
                stack.pop()

    # Second pass on the reversed graph in reverse finish order.
    component_of: dict[str, int] = {}
    components: list[list[str]] = []
    for start in reversed(finish_order):
        if start in component_of:
            continue
        cid = len(components)
        members: list[str] = []
        component_of[start] = cid
        stack = [start]
        while stack:
            node = stack.pop()
            members.append(node)
            for predecessor in reverse[node]:
                if predecessor not in component_of:
                    component_of[predecessor] = cid
                    stack.append(predecessor)
        components.append(members)

    cyclic: set[str] = set()
    for cid, members in enumerate(components):
        if len(members) > 1:
            cyclic.update(members)
        elif members[0] in adjacency[members[0]]:  # self-loop
            cyclic.add(members[0])

    return sorted(cyclic)


def analyze_units(
    units: list[dict],
    target_units: list[str] | None = None,
) -> dict:
    """Merge units, compute the activation closure and audit dependencies/order.

    Returns the contract described in ``README.md``: merged ``units``, sorted
    ``activated`` closure, sorted de-duplicated ``missing_dependencies``,
    sorted de-duplicated ``conflicts`` pairs, ``has_cycle``, the
    lexicographically smallest ``boot_order`` (empty when a cycle exists) and
    the SCC-accurate ``cycle_nodes``.
    """
    normalized = _normalize_units(units, target_units)

    merged: dict[str, dict[str, dict[str, Any]]] = {}
    for unit in normalized:
        merged[unit["name"]] = merge_unit_with_dropins(
            unit["name"], unit["content"], unit.get("dropins")
        )

    all_names = sorted(merged)

    if target_units is None:
        seeds = list(all_names)
    else:
        # Validation guaranteed every target is defined; de-duplicate seeds
        # while preserving the sorted output ordering downstream.
        seeds = list(dict.fromkeys(target_units))

    activated_set = _activation_closure(seeds, merged)
    activated = sorted(activated_set)
    activated_set = set(activated)

    # --- Missing activation dependencies (hard: Requires/BindsTo) ----------
    missing: list[dict[str, Any]] = []
    for unit_name in activated:
        unit_section = merged[unit_name].get("Unit", {})
        for relation, hard in _ACTIVATION_RELATIONS:
            for target in _as_list(unit_section.get(relation)):
                if target not in merged:
                    missing.append({
                        "unit": unit_name,
                        "relation": relation,
                        "target": target,
                        "hard": hard,
                    })
    missing.sort(key=lambda item: (item["unit"], item["relation"], item["target"]))
    deduped_missing: list[dict[str, Any]] = []
    seen_missing: set[tuple[str, str, str]] = set()
    for item in missing:
        key = (item["unit"], item["relation"], item["target"])
        if key in seen_missing:
            continue
        seen_missing.add(key)
        deduped_missing.append(item)

    # --- Conflicts inside the activation set (pair-wise, de-duplicated) ----
    conflict_pairs: set[tuple[str, str]] = set()
    for unit_name in activated:
        for target in _as_list(merged[unit_name].get("Unit", {}).get("Conflicts")):
            if target in activated_set:
                left, right = sorted((unit_name, target))
                conflict_pairs.add((left, right))
    conflicts = [list(pair) for pair in sorted(conflict_pairs)]

    # --- Ordering graph, cycle audit and boot topology ---------------------
    edges = _build_order_edges(activated_set, merged)
    cycle_nodes = _cycle_nodes(activated, edges)
    has_cycle = bool(cycle_nodes)

    if has_cycle:
        boot_order: list[str] = []
    else:
        boot_order = _lexicographic_toposort(activated, edges)

    return {
        "op": "analyze",
        "units": {name: merged[name] for name in all_names},
        "activated": activated,
        "missing_dependencies": deduped_missing,
        "conflicts": conflicts,
        "has_cycle": has_cycle,
        "boot_order": boot_order,
        "cycle_nodes": cycle_nodes,
    }


# ---------------------------------------------------------------------------
# Case evaluation
# ---------------------------------------------------------------------------

def evaluate_case(payload: dict) -> dict:
    """Validate a top-level case payload and execute every ``operations`` item."""
    if not isinstance(payload, dict):
        raise UnitGraphError("case payload must be a JSON object")

    case_name = payload.get("name")
    if not isinstance(case_name, str) or not case_name.strip():
        raise UnitGraphError("case 'name' must be a non-empty string")

    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise UnitGraphError("case 'operations' must be a non-empty list")

    results: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        if not isinstance(operation, dict):
            raise UnitGraphError(f"operations[{index}] must be an object")

        op = operation.get("op")
        if op == "merge":
            if "name" not in operation or "content" not in operation:
                raise UnitGraphError(
                    f"operations[{index}] merge requires 'name' and 'content'"
                )
            sections = merge_unit_with_dropins(
                operation["name"],
                operation["content"],
                operation.get("dropins"),
            )
            results.append({
                "op": "merge",
                "unit": operation["name"],
                "sections": sections,
            })
        elif op == "analyze":
            if "units" not in operation:
                raise UnitGraphError(f"operations[{index}] analyze requires 'units'")
            results.append(
                analyze_units(operation["units"], operation.get("target_units"))
            )
        else:
            raise UnitGraphError(
                f"operations[{index}] has unsupported op {op!r}; expected 'merge' or 'analyze'"
            )

    return {"name": case_name, "valid": True, "results": results, "error": None}

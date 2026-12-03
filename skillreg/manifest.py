"""Manifest parsing, schema validation, dependency audit and capability gating."""
import heapq
import re
from collections import defaultdict

SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
TOOL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$")
SLASH_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")

_CONSTRAINT_PREFIXES = (">=", "<=", ">", "<", "=", "^", "~")


class RegistrySchemaError(ValueError):
    """Raised when a case or manifest container has invalid schema."""


def parse_semver(version):
    """Parse a strict ``X.Y.Z`` SemVer string into a 3-int tuple.

    Leading zeros and pre-release/build suffixes are rejected.  Returns
    ``None`` for anything that is not a strict semantic version.
    """
    if not isinstance(version, str):
        return None
    match = SEMVER_RE.match(version)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def parse_constraint(constraint):
    """Parse a comma-separated AND constraint into ``(op, version_tuple)`` preds.

    Raises ``ValueError`` for malformed constraints.
    """
    if not isinstance(constraint, str) or not constraint.strip():
        raise ValueError("constraint must be a non-empty string")
    predicates = []
    for raw_clause in constraint.split(","):
        clause = raw_clause.strip()
        if not clause:
            raise ValueError("empty clause in constraint: " + repr(constraint))
        if clause == "*":
            continue
        op = None
        rest = clause
        for prefix in _CONSTRAINT_PREFIXES:
            if clause.startswith(prefix):
                op = prefix
                rest = clause[len(prefix):].strip()
                break
        if op is None:
            op = "="
            rest = clause
        target = parse_semver(rest)
        if target is None:
            raise ValueError("invalid constraint clause: " + repr(clause))
        predicates.append((op, target))
    return predicates


def _predicate_matches(version, op, target):
    if op == "=":
        return version == target
    if op == ">=":
        return version >= target
    if op == "<=":
        return version <= target
    if op == ">":
        return version > target
    if op == "<":
        return version < target
    if op == "~":
        # ~X.Y.Z -> >=X.Y.Z, <X.(Y+1).0
        return target <= version < (target[0], target[1] + 1, 0)
    if op == "^":
        major, minor, patch = target
        if major > 0:
            upper = (major + 1, 0, 0)
        elif minor > 0:
            upper = (0, minor + 1, 0)
        else:
            upper = (0, 0, patch + 1)
        return target <= version < upper
    raise ValueError("unknown constraint operator: " + op)


def satisfies_constraint(version, constraint):
    """Return whether ``version`` satisfies every clause of ``constraint``."""
    parsed_version = parse_semver(version)
    if parsed_version is None:
        return False
    try:
        predicates = parse_constraint(constraint)
    except ValueError:
        return False
    return all(_predicate_matches(parsed_version, op, target) for op, target in predicates)


def _normalize_term_list(value, field_name):
    if value is None:
        return []
    if not isinstance(value, list):
        raise RegistrySchemaError(field_name + " must be a list")
    normalized = []
    for item in value:
        if isinstance(item, str):
            term = item.strip().lower()
            if term:
                normalized.append(term)
    return normalized


class _Record:
    __slots__ = (
        "sid", "raw", "errors", "tools", "commands", "requires",
        "valid_requires", "capabilities", "priority", "state",
    )

    def __init__(self, sid, raw):
        self.sid = sid
        self.raw = raw
        self.errors = []          # list[(code, detail)]
        self.tools = []           # well-formed unique tool names
        self.commands = []        # well-formed slash command names
        self.requires = {}        # dep_id -> raw constraint
        self.valid_requires = {}  # dep_id -> parsed predicates
        self.capabilities = []
        self.priority = 0
        self.state = None


def _build_record(entry):
    sid = entry.get("skill_id")
    valid_sid = isinstance(sid, str) and SKILL_ID_RE.match(sid) is not None
    record = _Record(sid if valid_sid else None, entry)
    if not valid_sid:
        record.errors.append(("INVALID_SKILL_ID", "invalid skill_id " + repr(sid)))

    version = entry.get("version")
    if parse_semver(version) is None:
        record.errors.append(("INVALID_VERSION", "invalid version " + repr(version)))

    # tools ----------------------------------------------------------------
    tools = entry.get("tools", [])
    if not isinstance(tools, list):
        raise RegistrySchemaError("tools must be a list")
    seen_tools = set()
    for tool in tools:
        if not isinstance(tool, str) or TOOL_NAME_RE.match(tool) is None:
            record.errors.append(("INVALID_TOOL_NAME", "invalid tool name " + repr(tool)))
            continue
        if tool in seen_tools:
            record.errors.append(("DUPLICATE_TOOL_IN_SKILL", "duplicate tool " + tool))
            continue
        seen_tools.add(tool)
        record.tools.append(tool)

    # slash aliases --------------------------------------------------------
    aliases = entry.get("slash_aliases", [])
    if not isinstance(aliases, list):
        raise RegistrySchemaError("slash_aliases must be a list")
    if valid_sid:
        record.commands.append(sid)
    for alias in aliases:
        if not isinstance(alias, str) or SLASH_ALIAS_RE.match(alias) is None:
            record.errors.append(("INVALID_SLASH_ALIAS", "invalid slash alias " + repr(alias)))
            continue
        if alias not in record.commands:
            record.commands.append(alias)

    # capabilities ---------------------------------------------------------
    capabilities = entry.get("capabilities", [])
    if not isinstance(capabilities, list):
        raise RegistrySchemaError("capabilities must be a list")
    for cap in capabilities:
        if not isinstance(cap, str) or CAPABILITY_RE.match(cap) is None:
            record.errors.append(("INVALID_CAPABILITY", "invalid capability " + repr(cap)))
        elif cap not in record.capabilities:
            record.capabilities.append(cap)

    # requires -------------------------------------------------------------
    requires = entry.get("requires", {})
    if requires is None:
        requires = {}
    if not isinstance(requires, dict):
        raise RegistrySchemaError("requires must be a dict")
    for dep_id, constraint in requires.items():
        if not isinstance(dep_id, str) or not dep_id:
            record.errors.append(("INVALID_CONSTRAINT", "invalid dependency id " + repr(dep_id)))
            continue
        record.requires[dep_id] = constraint
        try:
            record.valid_requires[dep_id] = parse_constraint(constraint)
        except ValueError:
            record.errors.append(
                ("INVALID_CONSTRAINT", dep_id + ": invalid constraint " + repr(constraint))
            )

    # priority -------------------------------------------------------------
    priority = entry.get("priority", 0)
    if (
        isinstance(priority, bool)
        or not isinstance(priority, int)
        or not (-100 <= priority <= 100)
    ):
        raise RegistrySchemaError("priority must be an integer in range -100..100")
    record.priority = priority
    return record


def _find_simple_cycles(graph):
    """Enumerate simple cycles, rotated to start at the lexicographically min node."""
    cycles = []
    for start in sorted(graph):
        path = [start]
        on_path = {start}

        def dfs(node):
            for nxt in sorted(graph.get(node, ())):
                if nxt < start:
                    continue
                if nxt == start:
                    cycles.append(path + [start])
                elif nxt not in on_path:
                    path.append(nxt)
                    on_path.add(nxt)
                    dfs(nxt)
                    path.pop()
                    on_path.remove(nxt)

        dfs(start)
    cycles.sort()
    unique = []
    for cycle in cycles:
        if not unique or unique[-1] != cycle:
            unique.append(cycle)
    return unique


def audit_manifests(manifests, allowed_capabilities=None):
    """Validate manifests, audit the dependency graph and compute load order."""
    if not isinstance(manifests, list):
        raise RegistrySchemaError("manifests must be a list")
    if allowed_capabilities is not None and not isinstance(allowed_capabilities, list):
        raise RegistrySchemaError("allowed_capabilities must be a list or null")

    records = []
    id_counts = defaultdict(int)
    for entry in manifests:
        if not isinstance(entry, dict):
            raise RegistrySchemaError("manifest entry must be a dict")
        record = _build_record(entry)
        records.append(record)
        if record.sid is not None:
            id_counts[record.sid] += 1

    # duplicate skill ids --------------------------------------------------
    for record in records:
        if record.sid is not None and id_counts[record.sid] > 1:
            record.errors.append(("DUPLICATE_SKILL_ID", "duplicate skill_id " + record.sid))

    # global tool name collision ------------------------------------------
    tool_owners = defaultdict(list)
    for record in records:
        if record.sid is None:
            continue
        for tool in record.tools:
            if record.sid not in tool_owners[tool]:
                tool_owners[tool].append(record.sid)
    for tool, owners in tool_owners.items():
        if len(owners) >= 2:
            for record in records:
                if record.sid is not None and tool in record.tools:
                    record.errors.append(
                        ("TOOL_COLLISION", "tool " + tool + " claimed by " + str(sorted(owners)))
                    )

    # slash command (skill_id + aliases) collision ------------------------
    command_owners = defaultdict(list)
    for record in records:
        if record.sid is None:
            continue
        for command in record.commands:
            if record.sid not in command_owners[command]:
                command_owners[command].append(record.sid)
    for command, owners in command_owners.items():
        if len(owners) >= 2:
            for record in records:
                if record.sid is not None and command in record.commands:
                    record.errors.append(
                        ("SLASH_COLLISION",
                         "command /" + command + " claimed by " + str(sorted(owners)))
                    )

    structurally_invalid = {r.sid for r in records if r.errors}
    by_id = {r.sid: r for r in records if r.sid is not None}
    valid_records = [r for r in records if r.sid is not None and r.sid not in structurally_invalid]
    valid_ids = {r.sid for r in valid_records}

    # static dependency audit ---------------------------------------------
    graph = defaultdict(set)
    dependency_blocked = set()
    for record in valid_records:
        sid = record.sid
        for dep_id, constraint in record.requires.items():
            if dep_id == sid:
                record.errors.append(("SELF_DEPENDENCY", "skill " + sid + " requires itself"))
                dependency_blocked.add(sid)
                continue
            if dep_id not in valid_ids:
                record.errors.append(("MISSING_DEPENDENCY", "missing dependency " + dep_id))
                dependency_blocked.add(sid)
                continue
            dep_record = by_id[dep_id]
            dep_version = dep_record.raw.get("version")
            if not satisfies_constraint(dep_version, constraint):
                record.errors.append((
                    "VERSION_MISMATCH",
                    dep_id + " " + constraint + " does not match " + str(dep_version),
                ))
                dependency_blocked.add(sid)
                continue
            graph[sid].add(dep_id)

    cycles = _find_simple_cycles(graph)
    self_cycles = sorted(
        record.sid for record in valid_records
        if any(code == "SELF_DEPENDENCY" for code, _ in record.errors)
    )
    cycles = sorted(cycles + [[sid, sid] for sid in self_cycles])
    for cycle in cycles:
        for node in cycle[:-1]:
            dependency_blocked.add(node)
            if not (len(cycle) == 2 and cycle[0] == cycle[1]):
                by_id[node].errors.append(("CYCLE_DETECTED", " -> ".join(cycle)))

    # transitive dependency blocking (fixpoint) ---------------------------
    changed = True
    while changed:
        changed = False
        for record in valid_records:
            sid = record.sid
            if sid in dependency_blocked:
                continue
            for dep_id in record.requires:
                dep_record = by_id.get(dep_id)
                if dep_record is None:
                    continue  # missing dependency already seeded the block
                if dep_record.sid in structurally_invalid or dep_record.sid in dependency_blocked:
                    dependency_blocked.add(sid)
                    changed = True
                    break

    for sid in dependency_blocked:
        by_id[sid].state = "blocked_by_dependency"
    for sid in structurally_invalid:
        if sid is not None:
            by_id[sid].state = "invalid"

    # capability gate ------------------------------------------------------
    capability_blocked = set()
    capability_blocks = []
    cascade_blocked = set()
    if isinstance(allowed_capabilities, list):
        allowed_set = set(allowed_capabilities)
        for record in valid_records:
            if record.state is not None:
                continue
            unauthorized = sorted(c for c in record.capabilities if c not in allowed_set)
            if unauthorized:
                capability_blocked.add(record.sid)
                record.state = "blocked_by_capability"
                capability_blocks.append(
                    {"skill_id": record.sid, "unauthorized": unauthorized}
                )
        changed = True
        while changed:
            changed = False
            for record in valid_records:
                if record.state is not None:
                    continue
                for dep_id in record.requires:
                    if dep_id in capability_blocked or dep_id in cascade_blocked:
                        cascade_blocked.add(record.sid)
                        record.state = "blocked_by_upstream_capability"
                        changed = True
                        break
        capability_blocks.sort(key=lambda item: item["skill_id"])

    active_records = [r for r in valid_records if r.state is None]
    active_ids = {r.sid for r in active_records}

    # deterministic Kahn topological ordering with a min-heap --------------
    indegree = {sid: 0 for sid in active_ids}
    dependents = defaultdict(list)
    for record in active_records:
        for dep_id in record.requires:
            if dep_id in active_ids:
                indegree[record.sid] += 1
                dependents[dep_id].append(record.sid)
    heap = [sid for sid, degree in indegree.items() if degree == 0]
    heapq.heapify(heap)
    load_order = []
    while heap:
        sid = heapq.heappop(heap)
        load_order.append(sid)
        for dependent in sorted(dependents[sid]):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(heap, dependent)

    error_rows = []
    for record in records:
        for code, detail in record.errors:
            error_rows.append(
                {"code": code, "skill_id": record.sid or "", "detail": detail}
            )
    error_rows.sort(key=lambda row: (row["code"], row["skill_id"], row["detail"]))

    skill_states = {}
    for record in records:
        if record.sid is None:
            continue
        skill_states[record.sid] = record.state if record.state is not None else "active"

    return {
        "op": "audit",
        "ok": not error_rows,
        "errors": error_rows,
        "cycles": cycles,
        "load_order": load_order,
        "active_skills": sorted(active_ids),
        "blocked_by_capability": sorted(capability_blocked),
        "cascade_blocked_by_capability": sorted(cascade_blocked),
        "blocked_by_dependency": sorted(dependency_blocked),
        "capability_blocks": capability_blocks,
        "skill_states": skill_states,
    }

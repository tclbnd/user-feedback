"""Multi-stage Dockerfile parser and security/best-practice auditor.

Pure standard-library implementation.

Pipeline
--------
1. Lexical pre-processing: scan top-of-file parser directives (``# key=value``),
   choose the continuation / variable-escape character (``\\`` or backtick),
   then join escape-continued physical lines.  Blank lines and ``#`` comment
   lines that appear *inside* a continuation are ignored.
2. Structural parse: ``FROM`` stages, ``AS`` aliases, and instructions.
   JSON Exec arrays (``CMD ["...", "..."]`` etc.) are detected and kept as
   lists without variable substitution.
3. Scoped variable expansion: global ``ARG`` before the first ``FROM`` (usable
   in the ``FROM`` image reference) vs. per-stage ``ARG`` (must be redeclared
   to import the global value); stage ``ENV`` overrides same-name ``ARG``;
   stages built ``FROM <previous-stage>`` inherit its ``ENV``/``USER``.
4. Multi-stage validation (``NO_FROM``, duplicate aliases, invalid
   ``COPY --from`` references).
5. Security / best-practice audit rules from ``README.md``.
"""

import json
import re


# ---------------------------------------------------------------------------
# Error code
# ---------------------------------------------------------------------------


class DockerfileParseError(Exception):
    """Raised when a Dockerfile violates the parsing contract."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# Lexical layer: parser directives + continuation joining
# ---------------------------------------------------------------------------

_DIRECTIVE_RE = re.compile(
    r"^[ \t]*#[ \t]*([A-Za-z][A-Za-z0-9-]*)[ \t]*=[ \t]*(.*?)[ \t]*$"
)
_ESCAPE_VALUES = ("\\", "`")

_CMD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)[ \t]*(.*)$", re.S)

_SECRET_RE = re.compile(
    r"(PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY)", re.IGNORECASE
)
_ARCHIVE_SUFFIXES = (
    ".tar.bz2",
    ".tar.xz",
    ".tar.gz",
    ".tgz",
    ".tar",
)
_HTTP_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_COPY_FROM_RE = re.compile(r"--from(?:=([^\s]+)|[ \t]+([^\s]+))")
_APT_INSTALL_RE = re.compile(r"apt-get[ \t]+install\b")


def _scan_directives(lines):
    """Scan the contiguous top directive block.

    Returns ``(escape_char, number_of_consumed_physical_lines)``.  The block
    ends at the first blank line, plain comment or build instruction.
    """
    escape = "\\"
    consumed = 0
    escape_seen = False
    for raw in lines:
        match = _DIRECTIVE_RE.match(raw)
        if match is None:
            break
        key = match.group(1).lower()
        value = match.group(2)
        if key == "escape":
            if escape_seen:
                raise DockerfileParseError("INVALID_ESCAPE")
            if value not in _ESCAPE_VALUES:
                raise DockerfileParseError("INVALID_ESCAPE")
            escape = value
            escape_seen = True
        consumed += 1
    return escape, consumed


def _is_blank_or_comment(line):
    stripped = line.strip()
    return stripped == "" or stripped.startswith("#")


def _build_logical_lines(lines, start, escape):
    """Group physical lines into normalized logical instruction lines.

    A physical line ending with ``escape`` (trailing spaces/tabs allowed)
    continues onto the next non-blank, non-comment physical line.  Blank and
    comment lines interspersed inside a continuation are skipped.  Whitespace
    runs are collapsed for stable argument text.
    """
    logicals = []
    i = start
    n = len(lines)
    continuation_re = re.compile(re.escape(escape) + r"[ \t]*$")

    while i < n:
        raw = lines[i]
        if _is_blank_or_comment(raw):
            i += 1
            continue

        fragments = [raw]
        i += 1

        while True:
            last = fragments[-1]
            marker = continuation_re.search(last)
            if marker is None:
                break
            # Drop the escape marker (and any trailing whitespace after it).
            fragments[-1] = last[: marker.start()]

            # Find the next content line; skip comments/blanks inside the
            # continuation.
            j = i
            while j < n and _is_blank_or_comment(lines[j]):
                j += 1
            if j >= n:
                i = j
                break
            fragments.append(lines[j])
            i = j + 1

        joined = " ".join("".join(fragments).split())
        if joined:
            logicals.append(joined)

    return logicals


def _split_command(line):
    match = _CMD_RE.match(line)
    if match is None:
        return line.upper(), ""
    return match.group(1).upper(), match.group(2).strip()


# ---------------------------------------------------------------------------
# Variable expansion
# ---------------------------------------------------------------------------


class _Scope:
    """Variable lookup with ENV precedence over ARG."""

    __slots__ = ("env", "args", "escape")

    def __init__(self, env=None, args=None, escape="\\"):
        self.env = dict(env or {})
        self.args = dict(args or {})
        self.escape = escape

    def defined(self, name):
        return name in self.env or name in self.args

    def get(self, name):
        if name in self.env:
            return self.env[name]
        return self.args[name]


_BRACED_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)"
    r"(?::(-)|(-)|(:\+)|(\+))?"
    r"(.*)$",
    re.S,
)
_BARE_VAR_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


def _eval_braced(expr, scope, depth):
    match = _BRACED_RE.match(expr)
    if match is None:
        # Unparseable reference: preserve the original text.
        return "${" + expr + "}"

    name = match.group(1)
    if match.group(2) is not None:
        operator = ":-"
    elif match.group(3) is not None:
        operator = "-"
    elif match.group(4) is not None:
        operator = ":+"
    elif match.group(5) is not None:
        operator = "+"
    else:
        operator = None
    word = match.group(6) or ""

    defined = scope.defined(name)
    value = scope.get(name) if defined else ""

    if operator is None:
        chosen = value if defined else ""
    elif operator == ":-":
        chosen = value if (defined and value != "") else word
    elif operator == "-":
        chosen = value if defined else word
    elif operator == ":+":
        chosen = word if (defined and value != "") else ""
    else:  # "+"
        chosen = word if defined else ""

    if depth >= 20:
        return chosen
    return expand_variables(chosen, scope, depth + 1)


def expand_variables(text, scope, depth=0):
    """Expand ``$VAR`` / ``${VAR...}`` using ``scope``.

    Supports ``${VAR}``, ``${VAR:-def}``, ``${VAR-def}``,
    ``${VAR:+alt}``, ``${VAR+alt}`` and ``<escape>$`` literal dollar.
    ``scope`` may be a :class:`_Scope` or any mapping (mappings are treated
    as fully defined string tables).
    """
    if not isinstance(scope, _Scope):
        scope = _Scope(args=dict(scope or {}))
    escape = scope.escape

    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]

        # Escaped dollar / escaped escape character.
        if ch == escape and i + 1 < n and text[i + 1] in ("$", escape):
            out.append(text[i + 1])
            i += 2
            continue

        if ch == "$":
            if i + 1 < n and text[i + 1] == "{":
                end = text.find("}", i + 2)
                if end != -1:
                    out.append(_eval_braced(text[i + 2 : end], scope, depth))
                    i = end + 1
                    continue
            bare = _BARE_VAR_RE.match(text, i)
            if bare is not None:
                name = bare.group(1)
                out.append(scope.get(name) if scope.defined(name) else "")
                i = bare.end()
                continue
            out.append("$")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


# ---------------------------------------------------------------------------
# Reference / declaration helpers
# ---------------------------------------------------------------------------


def parse_image_ref(ref):
    """Split an image reference into host / repo / tag / digest parts.

    Correctly distinguishes a registry port (``registry.local:5000/app``)
    from an image tag (``python:3.11-slim``).
    """
    digest = None
    name = ref
    if "@" in ref:
        name, digest = ref.rsplit("@", 1)

    host = None
    repo_part = name
    if "/" in name:
        first, remainder = name.split("/", 1)
        if "." in first or ":" in first or first == "localhost":
            host = first
            repo_part = remainder

    tag = None
    last_slash = repo_part.rfind("/")
    last_component = repo_part[last_slash + 1 :] if last_slash != -1 else repo_part
    if ":" in last_component:
        _repo, tag = last_component.rsplit(":", 1)

    return {"raw": ref, "host": host, "tag": tag, "digest": digest}


def _parse_from_args(rest):
    """Return ``(image_reference, alias)`` for a FROM instruction."""
    tokens = rest.split()
    i = 0
    if tokens and tokens[0].startswith("--platform"):
        if "=" not in tokens[0] and len(tokens) > 1:
            i = 2
        else:
            i = 1
    if i >= len(tokens):
        return "", None
    image = tokens[i]
    alias = None
    if len(tokens) > i + 2 and tokens[i + 1].upper() == "AS":
        alias = tokens[i + 2]
    return image, alias


def _parse_arg_decl(rest):
    if "=" in rest:
        name, value = rest.split("=", 1)
        return name.strip(), value.strip()
    return rest.strip(), None


_ENV_PAIR_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)="
    r'(?:"([^"]*)"|\'([^\']*)\'|([^\s]+))'
)


def _parse_env_decl(rest):
    """Parse an ENV instruction.

    Returns ``(modern_form, [(key, raw_value), ...])``.  Supports both
    ``ENV K=V K2=V2`` and the legacy ``ENV K V`` form.
    """
    tokens = rest.split()
    if not tokens:
        return True, []
    if "=" in tokens[0]:
        pairs = []
        for match in _ENV_PAIR_RE.finditer(rest):
            value = match.group(2)
            if value is None:
                value = match.group(3)
            if value is None:
                value = match.group(4)
            pairs.append((match.group(1), value or ""))
        return True, pairs
    key = tokens[0]
    value = rest[len(tokens[0]) :].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return False, [(key, value)]


def _json_string_array(rest):
    """Return the parsed list when ``rest`` is a JSON array of strings."""
    stripped = rest.strip()
    if not stripped.startswith("["):
        return None
    try:
        value = json.loads(stripped)
    except (ValueError, TypeError):
        return None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return None


def _copy_from_ref(raw_args):
    match = _COPY_FROM_RE.search(raw_args)
    if match is None:
        return None
    return match.group(1) if match.group(1) is not None else match.group(2)


def _strip_path_flags(raw_args):
    """Remove Docker flag tokens from an ADD/COPY argument string."""
    value_flags = {"--chown", "--checksum", "--from"}
    tokens = raw_args.split()
    paths = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.startswith("--"):
            if "=" not in token and token in value_flags and i + 1 < len(tokens):
                i += 2  # skip flag and its value
                continue
            i += 1  # boolean / --flag=value
            continue
        paths.append(token)
        i += 1
    return paths


# ---------------------------------------------------------------------------
# Core parse
# ---------------------------------------------------------------------------


def _parse_bundle(text, build_args=None):
    build_args = dict(build_args or {})
    lines = text.splitlines()

    escape, directive_end = _scan_directives(lines)
    logicals = _build_logical_lines(lines, directive_end, escape)

    from_positions = [
        idx
        for idx, line in enumerate(logicals)
        if _split_command(line)[0] == "FROM"
    ]
    if not from_positions:
        raise DockerfileParseError("NO_FROM")
    first_from = from_positions[0]

    # Global ARG scope: everything before the first FROM.
    global_args = {}
    global_scope = _Scope(args=global_args, escape=escape)
    for line in logicals[:first_from]:
        cmd, rest = _split_command(line)
        if cmd != "ARG":
            continue
        name, default = _parse_arg_decl(rest)
        if not name:
            continue
        if name in build_args:
            global_args[name] = build_args[name]
        elif default is not None:
            global_args[name] = expand_variables(default, global_scope)
        else:
            global_args[name] = build_args.get(name, "")

    stages = []
    alias_index = {}
    current = None

    for line in logicals:
        cmd, rest = _split_command(line)

        if cmd == "FROM":
            image_raw, alias = _parse_from_args(rest)
            base_image = expand_variables(
                image_raw, _Scope(args=global_args, escape=escape)
            )
            index = len(stages)
            alias_lower = alias.lower() if alias else None
            if alias_lower is not None and alias_lower in alias_index:
                raise DockerfileParseError("DUPLICATE_STAGE_ALIAS")

            # A FROM referencing a previous stage inherits its ENV and USER.
            inherited_env = {}
            inherited_user = None
            target = alias_index.get(base_image.lower())
            if target is not None:
                previous = stages[target]
                inherited_env = dict(previous["env"])
                inherited_user = previous["user"]

            current = {
                "index": index,
                "alias": alias,
                "alias_lower": alias_lower,
                "base_raw": image_raw,
                "base_image": base_image,
                "env": inherited_env,
                "user": inherited_user,
                "arg_values": {},
                "instructions": [],
            }
            stages.append(current)
            if alias_lower is not None:
                alias_index[alias_lower] = index
            continue

        if current is None:
            # Pre-FROM lines other than ARG are tolerated/ignored.
            continue

        scope = _Scope(
            env=current["env"], args=current["arg_values"], escape=escape
        )
        instruction = {
            "cmd": cmd,
            "raw_args": rest,
            "args": rest,
            "exec_form": False,
        }

        if cmd in ("RUN", "CMD", "ENTRYPOINT"):
            exec_array = _json_string_array(rest)
            if exec_array is not None:
                instruction["exec_form"] = True
                instruction["args"] = exec_array
            else:
                instruction["args"] = expand_variables(rest, scope)

        elif cmd == "ARG":
            name, default = _parse_arg_decl(rest)
            if name:
                if name in build_args:
                    value = build_args[name]
                elif default is not None:
                    value = expand_variables(default, scope)
                elif name in global_args:
                    # Redeclaring a global ARG inside the stage imports the
                    # resolved global value (build arg / global default).
                    value = global_args[name]
                else:
                    value = ""
                current["arg_values"][name] = value
            instruction["args"] = expand_variables(rest, scope)

        elif cmd == "ENV":
            modern, pairs = _parse_env_decl(rest)
            expanded_pairs = []
            for key, raw_value in pairs:
                value = expand_variables(raw_value, scope)
                current["env"][key] = value
                expanded_pairs.append((key, value))
            if modern:
                instruction["args"] = " ".join(
                    f"{key}={value}" for key, value in expanded_pairs
                )
            elif expanded_pairs:
                key, value = expanded_pairs[0]
                instruction["args"] = f"{key} {value}"

        elif cmd == "USER":
            current["user"] = expand_variables(rest, scope).strip()
            instruction["args"] = current["user"]

        else:
            instruction["args"] = expand_variables(rest, scope)

        current["instructions"].append(instruction)

    # Multi-stage reference validation for COPY --from.
    stage_count = len(stages)
    for stage in stages:
        for instruction in stage["instructions"]:
            if instruction["cmd"] != "COPY":
                continue
            ref = _copy_from_ref(instruction["raw_args"])
            if ref is None:
                continue
            if ref.isdigit():
                target = int(ref)
                # Numeric indexes are 0-based and must name an earlier stage.
                if target >= stage_count or target >= stage["index"]:
                    raise DockerfileParseError("COPY_FROM_INVALID")
            else:
                target = alias_index.get(ref.lower())
                if target is not None and target >= stage["index"]:
                    # Reference to self or a later stage.
                    raise DockerfileParseError("COPY_FROM_INVALID")

    return {"escape": escape, "stages": stages}


def _public_stage(stage):
    return {
        "index": stage["index"],
        "alias": stage["alias"],
        "base_image": stage["base_image"],
        "env": dict(stage["env"]),
        "user": stage["user"],
        "instructions": [
            {
                "cmd": item["cmd"],
                "args": item["args"],
                "exec_form": item["exec_form"],
            }
            for item in stage["instructions"]
        ],
    }


def parse_dockerfile(text, build_args=None):
    """Parse a Dockerfile into the public report contract."""
    try:
        bundle = _parse_bundle(text, build_args)
    except DockerfileParseError as exc:
        return {
            "op": "parse",
            "ok": False,
            "error_code": exc.code,
            "escape": "\\",
            "stages": [],
        }
    return {
        "op": "parse",
        "ok": True,
        "error_code": None,
        "escape": bundle["escape"],
        "stages": [_public_stage(stage) for stage in bundle["stages"]],
    }


# ---------------------------------------------------------------------------
# Audit rules
# ---------------------------------------------------------------------------


def _issue(issues, seen, code, stage_index, detail):
    key = (code, stage_index, detail)
    if key in seen:
        return
    seen.add(key)
    issues.append(
        {"code": code, "stage_index": stage_index, "detail": detail}
    )


def _rule_latest_tag(stages, issues, seen):
    aliases = {
        stage["alias"].lower()
        for stage in stages
        if stage["alias"]
    }
    for stage in stages:
        image = stage["base_image"]
        if image.lower() == "scratch":
            continue
        if image.lower() in aliases:
            # Reference to a sibling/previous stage, not an external image.
            continue
        ref = parse_image_ref(image)
        if ref["digest"] is not None:
            continue
        tag = ref["tag"]
        if tag is None:
            _issue(
                issues, seen, "LATEST_TAG", stage["index"],
                f"base image {image!r} has no tag (registry port is not a "
                f"tag) and is not pinned by digest",
            )
        elif tag.lower() == "latest":
            _issue(
                issues, seen, "LATEST_TAG", stage["index"],
                f"base image {image!r} uses the floating 'latest' tag and "
                f"is not pinned by digest",
            )


def _rule_run_as_root(stages, issues, seen):
    final = stages[-1]
    user = final["user"]
    if user is None or user.strip() == "":
        _issue(
            issues, seen, "RUN_AS_ROOT", final["index"],
            "final stage has no USER instruction; builds run as root",
        )
        return
    user_name = user.split(":", 1)[0].strip()
    if user_name in ("root", "0"):
        _issue(
            issues, seen, "RUN_AS_ROOT", final["index"],
            f"final stage effective USER is {user!r} (root uid/name)",
        )


def _rule_secrets(stages, issues, seen):
    for stage in stages:
        for instruction in stage["instructions"]:
            cmd = instruction["cmd"]
            raw = instruction["raw_args"]
            if cmd == "ARG":
                name, default = _parse_arg_decl(raw)
                if not name or default is None:
                    continue
                literal = default.strip().strip("\"'")
                if _SECRET_RE.search(name) and literal != "":
                    _issue(
                        issues, seen, "SECRET_IN_ENV_OR_ARG", stage["index"],
                        f"ARG {name} declares a non-empty hardcoded default "
                        f"{default!r}",
                    )
            elif cmd == "ENV":
                _modern, pairs = _parse_env_decl(raw)
                for name, value in pairs:
                    literal = (value or "").strip().strip("\"'")
                    if _SECRET_RE.search(name) and literal != "":
                        _issue(
                            issues, seen, "SECRET_IN_ENV_OR_ARG", stage["index"],
                            f"ENV {name} declares a non-empty hardcoded value "
                            f"{value!r}",
                        )


def _rule_add_local_file(stages, issues, seen):
    for stage in stages:
        for instruction in stage["instructions"]:
            if instruction["cmd"] != "ADD":
                continue
            paths = _strip_path_flags(instruction["raw_args"])
            if len(paths) < 2:
                continue
            for source in paths[:-1]:
                src = source.strip().strip("\"'")
                lowered = src.lower()
                if _HTTP_URL_RE.match(lowered):
                    continue
                if any(lowered.endswith(suffix) for suffix in _ARCHIVE_SUFFIXES):
                    continue
                _issue(
                    issues, seen, "ADD_FOR_LOCAL_FILE", stage["index"],
                    f"ADD copies local source {src!r}; prefer COPY for local "
                    f"files or use a remote URL/archive source",
                )


def _rule_unused_stage(stages, issues, seen):
    count = len(stages)
    alias_index = {
        stage["alias"].lower(): stage["index"]
        for stage in stages
        if stage["alias"]
    }
    dependencies = {stage["index"]: set() for stage in stages}

    for stage in stages:
        base = stage["base_image"].lower()
        target = alias_index.get(base)
        if target is not None:
            dependencies[stage["index"]].add(target)
        for instruction in stage["instructions"]:
            if instruction["cmd"] != "COPY":
                continue
            ref = _copy_from_ref(instruction["raw_args"])
            if ref is None:
                continue
            if ref.isdigit():
                target = int(ref)
                if 0 <= target < count:
                    dependencies[stage["index"]].add(target)
            else:
                target = alias_index.get(ref.lower())
                if target is not None:
                    dependencies[stage["index"]].add(target)

    # Reachability from the final stage through FROM / COPY --from edges.
    reachable = set()
    stack = [count - 1]
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        stack.extend(dependencies[current])

    for stage in stages:
        if stage["index"] == count - 1:
            continue
        if stage["index"] not in reachable:
            label = stage["alias"] or stage["base_image"]
            _issue(
                issues, seen, "UNUSED_STAGE", stage["index"],
                f"stage {stage['index']} ({label!r}) is neither the final "
                f"stage nor referenced (via FROM or COPY --from) by any "
                f"reachable stage",
            )


def _rule_apt_cache(stages, issues, seen):
    for stage in stages:
        for instruction in stage["instructions"]:
            if instruction["cmd"] != "RUN":
                continue
            text = instruction["raw_args"]
            if not _APT_INSTALL_RE.search(text):
                continue
            if "/var/lib/apt/lists" in text:
                continue
            snippet = " ".join(text.split())[:120]
            _issue(
                issues, seen, "UNPINNED_APT_CACHE", stage["index"],
                f"RUN apt-get install without cleaning /var/lib/apt/lists "
                f"in the same instruction: {snippet!r}",
            )


def _run_audit_rules(stages):
    issues = []
    seen = set()
    _rule_latest_tag(stages, issues, seen)
    _rule_run_as_root(stages, issues, seen)
    _rule_secrets(stages, issues, seen)
    _rule_add_local_file(stages, issues, seen)
    _rule_unused_stage(stages, issues, seen)
    _rule_apt_cache(stages, issues, seen)
    issues.sort(
        key=lambda item: (item["code"], item["stage_index"], item["detail"])
    )
    return issues


def audit_dockerfile(text, build_args=None):
    """Parse then run the security/best-practice audit rules."""
    try:
        bundle = _parse_bundle(text, build_args)
    except DockerfileParseError as exc:
        return {
            "op": "audit",
            "ok": False,
            "error_code": exc.code,
            "stage_count": 0,
            "issue_count": 0,
            "issues": [],
        }
    stages = bundle["stages"]
    issues = _run_audit_rules(stages)
    return {
        "op": "audit",
        "ok": len(issues) == 0,
        "error_code": None,
        "stage_count": len(stages),
        "issue_count": len(issues),
        "issues": issues,
    }


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        bargs = item.get("build_args") or {}
        if op == "parse":
            out.append(parse_dockerfile(item["dockerfile"], bargs))
        elif op == "audit":
            out.append(audit_dockerfile(item["dockerfile"], bargs))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out

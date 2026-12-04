"""Workspace path guard and tiered approval policy engine.

This module is the deterministic adjudication layer on top of
:mod:`cmdguard.lexer`:

1. validate the case / policy schema;
2. run the lexical tokenizer (quoting, injection, env allow-list);
3. normalize flags (``--flag=value``, grouped short flags, ``--``);
4. audit positional and flag-value filesystem paths with iterative virtual
   symlink resolution and root containment;
5. apply the deny > require_approval > allow priority and emit sorted,
   deduplicated violation codes.
"""

import posixpath

from .lexer import (
    GuardSchemaError,
    tokenize_command,
    CHAIN_OPERATOR_FORBIDDEN,
    REDIRECTION_FORBIDDEN,
    COMMAND_SUBSTITUTION,
    UNCLOSED_QUOTE,
    DISALLOWED_ENV_VAR,
)

# --- Audit / path violation codes ------------------------------------------

EMPTY_COMMAND = "EMPTY_COMMAND"
COMMAND_NOT_ALLOWED = "COMMAND_NOT_ALLOWED"
BLOCKED_FLAG = "BLOCKED_FLAG"
APPROVAL_REQUIRED_FLAG = "APPROVAL_REQUIRED_FLAG"
TOO_MANY_ARGS = "TOO_MANY_ARGS"
PATH_ESCAPE = "PATH_ESCAPE"
SYMLINK_LOOP = "SYMLINK_LOOP"

MAX_SYMLINK_HOPS = 16

# Every code except APPROVAL_REQUIRED_FLAG is a deny-class violation.
_DENY_CODES = frozenset({
    CHAIN_OPERATOR_FORBIDDEN,
    REDIRECTION_FORBIDDEN,
    COMMAND_SUBSTITUTION,
    UNCLOSED_QUOTE,
    DISALLOWED_ENV_VAR,
    EMPTY_COMMAND,
    COMMAND_NOT_ALLOWED,
    BLOCKED_FLAG,
    TOO_MANY_ARGS,
    PATH_ESCAPE,
    SYMLINK_LOOP,
})


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def _require_str_list(value, field):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise GuardSchemaError("%s must be a list of strings" % field)
    return list(value)


def _require_nonneg_int_or_none(value, field):
    if value is None:
        return None
    # bool is a subclass of int in Python; reject it explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise GuardSchemaError("%s must be a non-negative integer" % field)
    if value < 0:
        raise GuardSchemaError("%s must be a non-negative integer" % field)
    return value


def validate_policy(policy):
    """Validate *policy* and return a normalized copy with defaults applied."""
    if not isinstance(policy, dict):
        raise GuardSchemaError("policy must be an object")

    root = policy.get("workspace_root")
    if not isinstance(root, str) or not posixpath.isabs(root):
        raise GuardSchemaError(
            "policy.workspace_root must be a required absolute POSIX path string"
        )
    root_norm = posixpath.normpath(root)

    allowed_env_keys = policy.get("allowed_env_keys", [])
    if allowed_env_keys is None:
        allowed_env_keys = []
    allowed_env_keys = _require_str_list(
        allowed_env_keys, "policy.allowed_env_keys"
    )

    symlinks = policy.get("symlinks", {})
    if symlinks is None:
        symlinks = {}
    if not isinstance(symlinks, dict) or any(
        not isinstance(key, str) or not isinstance(target, str)
        for key, target in symlinks.items()
    ):
        raise GuardSchemaError(
            "policy.symlinks must be an object mapping absolute path strings "
            "to target path strings"
        )
    symlinks = dict(symlinks)

    commands = policy.get("commands")
    if not isinstance(commands, dict):
        raise GuardSchemaError(
            "policy.commands must be an object mapping bare command names to rules"
        )

    rules = {}
    for name, rule in commands.items():
        if not isinstance(name, str):
            raise GuardSchemaError("policy.commands keys must be strings")
        if "/" in name:
            raise GuardSchemaError(
                "command rule name %r must be a bare command name without '/'" % name
            )
        if not isinstance(rule, dict):
            raise GuardSchemaError("command rule %r must be an object" % name)

        blocked_flags = _require_str_list(
            rule.get("blocked_flags", []),
            "commands.%s.blocked_flags" % name,
        )
        approval_flags = _require_str_list(
            rule.get("approval_flags", []),
            "commands.%s.approval_flags" % name,
        )
        path_flags = _require_str_list(
            rule.get("path_flags", []),
            "commands.%s.path_flags" % name,
        )
        # Absent -> default 0; explicit null -> None disables positional paths.
        path_arg_start = _require_nonneg_int_or_none(
            rule.get("path_arg_start", 0),
            "commands.%s.path_arg_start" % name,
        )
        max_args = _require_nonneg_int_or_none(
            rule.get("max_args", None),
            "commands.%s.max_args" % name,
        )

        rules[name] = {
            "blocked_flags": blocked_flags,
            "approval_flags": approval_flags,
            "path_flags": path_flags,
            "path_arg_start": path_arg_start,
            "max_args": max_args,
        }

    return {
        "workspace_root": root_norm,
        "allowed_env_keys": allowed_env_keys,
        "symlinks": symlinks,
        "commands": rules,
    }


def _validate_cwd_env(target, root_norm, where):
    cwd = target.get("cwd")
    if cwd is not None:
        if not isinstance(cwd, str) or not posixpath.isabs(cwd):
            raise GuardSchemaError("%s.cwd must be an absolute POSIX path" % where)
        cwd_norm = posixpath.normpath(cwd)
        if cwd_norm != root_norm and not cwd_norm.startswith(root_norm + "/"):
            raise GuardSchemaError(
                "%s.cwd %r is outside normalized workspace_root %r"
                % (where, cwd, root_norm)
            )

    env = target.get("env")
    if env is not None:
        if not isinstance(env, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in env.items()
        ):
            raise GuardSchemaError(
                "%s.env must be an object with string keys and string values" % where
            )


def _validate_audit_op(op, policy, index):
    where = "operations[%d]" % index
    if not isinstance(op.get("command"), str):
        raise GuardSchemaError("%s.command must be a string" % where)
    _validate_cwd_env(op, policy["workspace_root"], where)


def _validate_batch_op(op, policy, index):
    where = "operations[%d]" % index
    commands = op.get("commands")
    if not isinstance(commands, list):
        raise GuardSchemaError("%s.commands must be a list" % where)
    for item_index, item in enumerate(commands):
        item_where = "%s.commands[%d]" % (where, item_index)
        if not isinstance(item, dict):
            raise GuardSchemaError("%s must be an object" % item_where)
        if not isinstance(item.get("id"), str):
            raise GuardSchemaError("%s.id must be a string" % item_where)
        if not isinstance(item.get("command"), str):
            raise GuardSchemaError("%s.command must be a string" % item_where)
        _validate_cwd_env(item, policy["workspace_root"], item_where)


# ---------------------------------------------------------------------------
# Workspace path + virtual symlink resolution
# ---------------------------------------------------------------------------

def _normalized_base(cwd, root):
    base = cwd if isinstance(cwd, str) and cwd else root
    if not posixpath.isabs(base):
        base = posixpath.join(root, base)
    return posixpath.normpath(base)


def _find_symlink_prefix(path, symlinks):
    """Return the first component-wise symlink key that prefixes *path*.

    Walking accumulated components guarantees that ``/workspace/link`` does
    not match ``/workspace/link2/x`` (component boundary enforcement).
    """
    acc = ""
    for part in path.split("/"):
        if part == "":
            if acc == "":
                acc = "/"
        elif acc == "/":
            acc = "/" + part
        elif acc == "":
            acc = part
        else:
            acc = acc + "/" + part
        if acc in symlinks:
            return acc
    return None


def resolve_workspace_path(raw_path, workspace_root, cwd=None, symlinks=None):
    """Resolve *raw_path* against the workspace with virtual symlinks.

    Returns a dict::

        {"ok": bool, "resolved": str, "error": Optional[str], "escaped": bool}

    ``error`` is ``PATH_ESCAPE`` when the final target leaves the normalized
    workspace root (or the input starts with ``~``) and ``SYMLINK_LOOP`` when
    more than 16 symlink hops are required.  ``resolved`` always carries the
    best-known absolute normalized path (or the loop path).
    """
    root = posixpath.normpath(workspace_root) if isinstance(workspace_root, str) else "/"
    links = symlinks if isinstance(symlinks, dict) else {}

    if not isinstance(raw_path, str):
        return {
            "ok": False,
            "resolved": str(raw_path),
            "error": PATH_ESCAPE,
            "escaped": True,
        }

    base = _normalized_base(cwd, root)

    # Tilde expansion is never performed: any tilde-prefixed path is suspect.
    if raw_path.startswith("~"):
        cur = posixpath.normpath(posixpath.join(base, raw_path))
        return {"ok": False, "resolved": cur, "error": PATH_ESCAPE, "escaped": True}

    if posixpath.isabs(raw_path):
        cur = posixpath.normpath(raw_path)
    else:
        cur = posixpath.normpath(posixpath.join(base, raw_path))

    hops = 0
    while True:
        link_key = _find_symlink_prefix(cur, links)
        if link_key is None:
            break
        hops += 1
        if hops > MAX_SYMLINK_HOPS:
            return {
                "ok": False,
                "resolved": cur,
                "error": SYMLINK_LOOP,
                "escaped": False,
                "hops": hops,
            }
        target = links[link_key]
        # Everything after the matched link component must survive the hop
        # (e.g. /workspace/link_in/app.py -> <target>/app.py).
        suffix = cur[len(link_key):]
        if posixpath.isabs(target):
            replacement = posixpath.normpath(target)
        else:
            # Relative targets are interpreted relative to the link's parent.
            parent = posixpath.dirname(link_key) or "/"
            replacement = posixpath.normpath(posixpath.join(parent, target))
        if suffix.startswith("/"):
            # Concatenate rather than posixpath.join: the suffix is an
            # in-path tail ("/app.py"), not a fresh absolute argument.
            cur = posixpath.normpath(replacement.rstrip("/") + suffix)
        else:
            cur = posixpath.normpath(posixpath.join(replacement, suffix))

    if cur == root or cur.startswith(root + "/"):
        return {"ok": True, "resolved": cur, "error": None, "escaped": False, "hops": hops}
    return {"ok": False, "resolved": cur, "error": PATH_ESCAPE, "escaped": True, "hops": hops}


# ---------------------------------------------------------------------------
# Argument / flag evaluation
# ---------------------------------------------------------------------------

def _evaluate_arguments(argument_tokens, rule):
    """Normalize lexical argv[1:] into flag hits and path audit slots.

    Returns ``{"flag_hits": [canonical flags...], "path_slots": [paths...]}``
    in traversal order.  Grouped short flags are expanded unless the token is
    a short path flag carrying an attached value (``-o/path``).
    """
    path_flags = set(rule["path_flags"])
    path_arg_start = rule["path_arg_start"]

    flag_hits = []
    path_slots = []
    positional_index = 0
    after_separator = False

    def add_positional(value):
        nonlocal positional_index
        if path_arg_start is not None and positional_index >= path_arg_start:
            path_slots.append(value)
        positional_index += 1

    k = 0
    total = len(argument_tokens)
    while k < total:
        token = argument_tokens[k]

        if not after_separator and token == "--":
            after_separator = True
            k += 1
            continue

        if after_separator:
            # Everything after -- is strictly positional, even if it starts
            # with a dash (e.g. ``rm -- -rf`` removes a file named "-rf").
            add_positional(token)
            k += 1
            continue

        if token == "-" or not token.startswith("-"):
            add_positional(token)
            k += 1
            continue

        if token.startswith("--"):
            body = token[2:]
            if "=" in body:
                name, value = body.split("=", 1)
                flag = "--" + name
                flag_hits.append(flag)
                if flag in path_flags:
                    path_slots.append(value)
                k += 1
                continue
            flag_hits.append(token)
            if token in path_flags and k + 1 < total:
                # ``--flag value``
                path_slots.append(argument_tokens[k + 1])
                k += 2
                continue
            k += 1
            continue

        # Single-dash short option token.
        if len(token) == 2:
            flag_hits.append(token)
            if token in path_flags and k + 1 < total:
                # ``-o value``
                path_slots.append(argument_tokens[k + 1])
                k += 2
                continue
            k += 1
            continue

        # len > 2: either a grouped cluster (-abc) or a short path flag with
        # an attached value (-o/tmp/out).
        attached_flag = token[:2]
        if attached_flag in path_flags:
            value = token[2:]
            if value.startswith("="):
                value = value[1:]
            flag_hits.append(attached_flag)
            path_slots.append(value)
            k += 1
            continue

        for char in token[1:]:
            flag_hits.append("-" + char)
        k += 1

    return {"flag_hits": flag_hits, "path_slots": path_slots}


def _finalize(command_name, argv, resolved_paths, reasons):
    codes = sorted(set(reasons))
    if any(code in _DENY_CODES for code in codes):
        decision = "deny"
    elif APPROVAL_REQUIRED_FLAG in codes:
        decision = "require_approval"
    else:
        decision = "allow"
    return {
        "decision": decision,
        "command": command_name,
        "argv": argv,
        "resolved_paths": resolved_paths,
        "reasons": codes,
    }


# ---------------------------------------------------------------------------
# Public audit entry point
# ---------------------------------------------------------------------------

def audit_command(policy, command, cwd=None, env=None):
    """Audit a single command string against *policy*.

    Returns the result dict documented in README.md::

        {"decision": ..., "command": ..., "argv": [...],
         "resolved_paths": [...], "reasons": [...sorted codes...]}
    """
    pol = validate_policy(policy)
    if not isinstance(command, str):
        raise GuardSchemaError("command must be a string")

    token_result = tokenize_command(
        command, env=env, allowed_env_keys=pol["allowed_env_keys"]
    )
    reasons = list(token_result["errors"])
    argv = token_result["argv"]

    if not argv:
        reasons.append(EMPTY_COMMAND)
        return _finalize(None, [], [], reasons)

    command_name = argv[0]
    rule = pol["commands"].get(command_name)
    if rule is None:
        reasons.append(COMMAND_NOT_ALLOWED)
        return _finalize(command_name, argv, [], reasons)

    model = _evaluate_arguments(argv[1:], rule)

    for flag in model["flag_hits"]:
        if flag in rule["blocked_flags"]:
            reasons.append(BLOCKED_FLAG)
        if flag in rule["approval_flags"]:
            reasons.append(APPROVAL_REQUIRED_FLAG)

    if rule["max_args"] is not None and len(argv) - 1 > rule["max_args"]:
        reasons.append(TOO_MANY_ARGS)

    resolved_paths = []
    for raw_path in model["path_slots"]:
        resolution = resolve_workspace_path(
            raw_path,
            pol["workspace_root"],
            cwd=cwd,
            symlinks=pol["symlinks"],
        )
        resolved_paths.append(resolution["resolved"])
        if resolution["error"] is not None:
            reasons.append(resolution["error"])

    return _finalize(command_name, argv, resolved_paths, reasons)


# ---------------------------------------------------------------------------
# Case evaluation (CLI / JSON input)
# ---------------------------------------------------------------------------

def evaluate_case(case, default_name="case"):
    """Validate and evaluate one JSON case object.

    Always returns a report dict; schema/runtime errors are captured as
    ``{"name": ..., "valid": False, "error": ..., "results": []}``.
    """
    name = default_name
    try:
        if not isinstance(case, dict):
            raise GuardSchemaError("case must be a JSON object")
        raw_name = case.get("name")
        if isinstance(raw_name, str) and raw_name:
            name = raw_name

        operations = case.get("operations")
        if not isinstance(operations, list):
            raise GuardSchemaError("case.operations must be a list")

        results = []
        for index, op in enumerate(operations):
            if not isinstance(op, dict):
                raise GuardSchemaError("operations[%d] must be an object" % index)

            kind = op.get("op")
            if kind not in ("audit", "audit_batch"):
                raise GuardSchemaError(
                    "operations[%d].op must be 'audit' or 'audit_batch' "
                    "(got %r)" % (index, kind)
                )

            policy = validate_policy(op.get("policy"))

            if kind == "audit":
                _validate_audit_op(op, policy, index)
                result = audit_command(
                    policy,
                    op["command"],
                    cwd=op.get("cwd"),
                    env=op.get("env"),
                )
                results.append({"op": "audit", **result})

            else:  # audit_batch
                _validate_batch_op(op, policy, index)
                items = []
                for item in op["commands"]:
                    result = audit_command(
                        policy,
                        item["command"],
                        cwd=item.get("cwd"),
                        env=item.get("env"),
                    )
                    items.append({"id": item["id"], **result})

                summary = {
                    "total": len(items),
                    "allow": sum(1 for item in items if item["decision"] == "allow"),
                    "require_approval": sum(
                        1 for item in items if item["decision"] == "require_approval"
                    ),
                    "deny": sum(1 for item in items if item["decision"] == "deny"),
                }
                results.append(
                    {"op": "audit_batch", "results": items, "summary": summary}
                )

        return {"name": name, "valid": True, "error": None, "results": results}

    except Exception as exc:  # schema violations -> invalid report, never crash
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "results": [],
        }

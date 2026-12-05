"""GNU Make subset incremental build planning engine.

The planner consumes a parsed :class:`~makefilex.parser.ParsedMakefile`,
resolves explicit and pattern rules into a dependency graph and walks it in
depth-first post-order so that every prerequisite gets a ``Step`` before its
dependent.  A target is (re)built when, in priority order:

1. it is declared ``.PHONY`` (always rebuilt, reason ``PHONY``);
2. it has no entry in ``fs_mtimes`` (the file is missing, reason ``MISSING``);
3. a *regular* prerequisite is itself rebuilt in this plan
   (reason ``DEP_REBUILT``);
4. a regular prerequisite has a strictly newer mtime
   (reason ``OUTDATED``).

Order-only prerequisites (after ``|``) participate in the graph and are built
if needed, but their mtimes never trigger a rebuild of their dependent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .errors import (
    CYCLIC_DEPENDENCY,
    MISSING_DEPENDENCY,
    UNKNOWN_TARGET,
    MakefileError,
)
from .expand import Expander, RecipeContext
from .parser import parse_makefile


REASON_PHONY = "PHONY"
REASON_MISSING = "MISSING"
REASON_DEP_REBUILT = "DEP_REBUILT"
REASON_OUTDATED = "OUTDATED"

#: DFS colours.
_UNVISITED = 0
_VISITING = 1
_DONE = 2


@dataclass
class ResolvedRule:
    """Concrete rule with already-instantiated prerequisite words."""

    regular: list = field(default_factory=list)
    order_only: list = field(default_factory=list)
    commands: list = field(default_factory=list)


@dataclass
class PatternRule:
    """A ``pattern: prereq-patterns`` rule in declaration order."""

    pattern: str
    regular_patterns: list
    order_patterns: list
    commands: list


def match_pattern(pattern: str, target: str) -> Optional[str]:
    """Return the stem if ``target`` matches ``pattern`` (one ``%``)."""
    if "%" not in pattern:
        return None
    prefix, suffix = pattern.split("%", 1)
    if len(target) < len(prefix) + len(suffix):
        return None
    if not target.startswith(prefix) or not target.endswith(suffix):
        return None
    return target[len(prefix): len(target) - len(suffix)]


def substitute_stem(pattern_token: str, stem: str) -> str:
    return pattern_token.replace("%", stem)


def plan_build(makefile, targets=None, fs_mtimes=None, overrides=None):
    """Plan a build for one makefile payload.

    Returns the operation result dict described in ``README.md``.  Semantic
    failures (parse/expansion/graph errors) are returned as ``ok: False``
    results carrying an ``error_code`` instead of raised.
    """
    try:
        return _plan(makefile, targets, fs_mtimes, overrides)
    except MakefileError as exc:
        return exc.to_result_error()


def _plan(makefile, targets, fs_mtimes, overrides):
    mtimes = dict(fs_mtimes or {})
    parsed = parse_makefile(makefile, overrides)
    expander = Expander(parsed.env)

    # ---- Final expanded values of every defined variable, name-sorted. ----
    variables = {}
    for name in sorted(parsed.env):
        binding = parsed.env[name]
        if binding.kind == "immediate":
            # ':=' was expanded at the point of assignment and is frozen.
            variables[name] = binding.text
        else:
            # Recursive/override values are expanded against the final env.
            variables[name] = expander.expand(binding.text)

    # ---- Resolve .PHONY declarations. -------------------------------------
    phony = set()
    for raw_token in parsed.phony_raw:
        token = expander.expand(raw_token).strip()
        if token:
            phony.add(token)

    # ---- Build the concrete rule tables. ----------------------------------
    explicit: dict[str, ResolvedRule] = {}
    patterns: list[PatternRule] = []

    def _split_expanded(group: str) -> list:
        return [word for word in expander.expand(group).split() if word]

    for raw_rule in parsed.rules:
        if raw_rule.is_phony_directive:
            continue
        target_tokens = _split_expanded(raw_rule.targets_line)
        regular = _split_expanded(raw_rule.regular_group)
        order_only = _split_expanded(raw_rule.order_group)

        for target in target_tokens:
            if "%" in target:
                patterns.append(
                    PatternRule(
                        pattern=target,
                        regular_patterns=list(regular),
                        order_patterns=list(order_only),
                        commands=list(raw_rule.commands),
                    )
                )
            else:
                rule = explicit.get(target)
                if rule is None:
                    rule = ResolvedRule()
                    explicit[target] = rule
                # Multiple rule headers for one target accumulate
                # prerequisites and recipes in source order.
                rule.regular.extend(regular)
                rule.order_only.extend(order_only)
                rule.commands.extend(raw_rule.commands)

    # ---- Select requested targets. ---------------------------------------
    if targets:
        requested = [str(t) for t in targets]
    elif parsed.default_target_raw is not None:
        default = expander.expand(parsed.default_target_raw).strip()
        requested = [default] if default else []
    else:
        requested = []

    # ---- Graph resolution helpers. ----------------------------------------
    def _resolvable(token: str) -> bool:
        """A prerequisite word can be satisfied by the filesystem or a rule."""
        if token in mtimes or token in explicit:
            return True
        return any(match_pattern(p.pattern, token) is not None for p in patterns)

    def _select_pattern(target: str):
        """First declaration-order pattern matching ``target`` whose
        instantiated prerequisites are all satisfiable; fall back to the
        first matching rule when none passes the satisfiability filter."""
        matches = []
        for rule in patterns:
            stem = match_pattern(rule.pattern, target)
            if stem is not None:
                matches.append((rule, stem))
        if not matches:
            return None, None

        for rule, stem in matches:
            prereqs = [
                substitute_stem(word, stem)
                for word in rule.regular_patterns + rule.order_patterns
            ]
            if all(_resolvable(word) for word in prereqs):
                return rule, stem
        rule, stem = matches[0]
        return rule, stem

    def _resolve(target: str):
        if target in explicit:
            return explicit[target], None
        pattern_rule, stem = _select_pattern(target)
        if pattern_rule is None:
            return None, None
        return (
            ResolvedRule(
                regular=[
                    substitute_stem(word, stem)
                    for word in pattern_rule.regular_patterns
                ],
                order_only=[
                    substitute_stem(word, stem)
                    for word in pattern_rule.order_patterns
                ],
                commands=pattern_rule.commands,
            ),
            stem,
        )

    # ---- Depth-first post-order planning. --------------------------------
    colors: dict[str, int] = {}
    steps: list[dict] = []
    built: set[str] = set()

    def visit(target: str, parent: Optional[str] = None) -> None:
        state = colors.get(target, _UNVISITED)
        if state == _DONE:
            return
        if state == _VISITING:
            raise MakefileError(
                CYCLIC_DEPENDENCY,
                f"cyclic dependency detected while planning target {target!r}",
            )
        colors[target] = _VISITING

        rule, stem = _resolve(target)
        if rule is None:
            if target in mtimes:
                # Existing source/file with no rule: a leaf that is up to date.
                colors[target] = _DONE
                return
            if parent is None:
                raise MakefileError(
                    UNKNOWN_TARGET,
                    f"target {target!r} has no rule and is not present in fs_mtimes",
                )
            raise MakefileError(
                MISSING_DEPENDENCY,
                f"dependency {target!r} required by {parent!r} has no rule "
                f"and is not present in fs_mtimes",
            )

        # Prerequisites first, in declaration order (regular then order-only).
        for dep in rule.regular + rule.order_only:
            visit(dep, target)

        if target in phony:
            reason = REASON_PHONY
        elif target not in mtimes:
            reason = REASON_MISSING
        elif any(dep in built for dep in rule.regular):
            reason = REASON_DEP_REBUILT
        elif any(
            dep in mtimes and mtimes[dep] > mtimes[target]
            for dep in rule.regular
        ):
            reason = REASON_OUTDATED
        else:
            colors[target] = _DONE
            return

        # $? : regular prerequisites that are newer than the target, missing
        # or rebuilt in this plan -- order-preserving de-duplication.
        question = []
        for dep in rule.regular:
            newer = (
                target in mtimes
                and dep in mtimes
                and mtimes[dep] > mtimes[target]
            )
            qualifies = dep in built or dep not in mtimes or newer
            if qualifies and dep not in question:
                question.append(dep)

        ctx = RecipeContext(
            target=target,
            regular=list(rule.regular),
            order_only=list(rule.order_only),
            stem=stem,
            question=question,
        )
        commands = [expander.expand(command, ctx) for command in rule.commands]

        steps.append(
            {"target": target, "reason": reason, "commands": commands}
        )
        built.add(target)
        colors[target] = _DONE

    for requested_target in requested:
        visit(requested_target)

    return {
        "op": "plan",
        "ok": True,
        "error_code": None,
        "variables": variables,
        "up_to_date": not steps,
        "steps": steps,
    }


def run_operations(operations):
    """Run every ``plan`` operation and return one result dict per operation."""
    return [
        plan_build(
            item["makefile"],
            item.get("targets"),
            item.get("fs_mtimes"),
            item.get("overrides"),
        )
        for item in operations
    ]

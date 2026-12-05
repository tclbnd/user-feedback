"""Line-oriented parser for the supported GNU Make subset.

The parser turns Makefile text into a :class:`ParsedMakefile` containing the
variable environment (with assignment flavour preserved), the raw rule blocks
(recipe commands stay raw so they can be expanded in recipe context later)
and the set of ``.PHONY`` targets.

Parsing rules implemented here:

* backslash-newline continuation is collapsed before classification;
* unescaped ``#`` starts a comment on non-recipe lines (recipe lines keep
  their ``#`` text, which the shell would treat as a comment);
* tab-prefixed lines are recipe commands attached to the most recent rule;
* assignments support ``=`` (recursive), ``:=`` (immediate), ``?=``
  (conditional on the variable being *undefined* -- an empty value still
  counts as defined) and ``+=`` (append);
* rule headers split regular prerequisites from ``|`` order-only ones and
  remember pattern targets (containing ``%``) in declaration order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .errors import MakefileError, ORPHAN_RECIPE, SYNTAX_ERROR
from .expand import Binding, Expander


_ASSIGN_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.\-]*)\s*(\?=|:=|\+=|=)(.*)$"
)


@dataclass
class RawRule:
    """A single rule header plus the recipe lines following it."""

    targets_line: str
    regular_group: str
    order_group: str
    commands: list = field(default_factory=list)
    is_phony_directive: bool = False


@dataclass
class ParsedMakefile:
    env: dict
    rules: list
    phony_raw: list
    default_target_raw: Optional[str]


def strip_comment(line: str) -> str:
    """Truncate a non-recipe line at the first unescaped ``#``."""
    for i, ch in enumerate(line):
        if ch == "#" and (i == 0 or line[i - 1] != "\\"):
            line = line[:i]
            break
    # An escaped hash is a literal '#' in the parsed text.
    return line.replace("\\#", "#")


def join_continuations(text: str) -> list:
    """Collapse backslash-newline continuations into logical lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    physical = text.split("\n")
    logical: list = []
    buf = ""
    for line in physical:
        if buf:
            if buf.endswith("\\"):
                buf = buf[:-1] + line
                continue
            logical.append(buf)
            buf = line
        else:
            buf = line
    logical.append(buf)
    return logical


class MakefileParser:
    def __init__(self, makefile: str, overrides: Optional[dict] = None):
        self.makefile = makefile or ""
        self.expander = Expander()
        # Command-line/override variables exist before the makefile is read and
        # are locked against ordinary in-file assignments.
        for name, value in (overrides or {}).items():
            self.expander.env[name] = Binding("lazy", str(value), locked=True)

        self.rules: list[RawRule] = []
        self.phony_raw: list[str] = []
        self.default_target_raw: Optional[str] = None
        self._current_rule: Optional[RawRule] = None

    # ------------------------------------------------------------- assignment
    def _assign(self, name: str, op: str, rhs: str, lineno: int) -> None:
        existing = self.expander.env.get(name)
        if existing is not None and existing.locked:
            # Command-line override: every ordinary makefile assignment to the
            # same name is ignored (GNU Make precedence/locking).
            return

        if op == "?=":
            # Defined means "present in the environment" -- an empty string
            # from ``NAME :=`` still protects the variable.
            if name not in self.expander.env:
                self.expander.env[name] = Binding("lazy", rhs)
        elif op == "=":
            self.expander.env[name] = Binding("lazy", rhs)
        elif op == ":=":
            # Immediate expansion: references are resolved against the
            # environment as it exists at this point in the file.
            value = self.expander.expand(rhs)
            self.expander.env[name] = Binding("immediate", value)
        elif op == "+=":
            self._append(name, rhs)
        else:  # pragma: no cover - regex guarantees one of the operators
            raise MakefileError(SYNTAX_ERROR, f"line {lineno}: unknown assignment operator {op!r}")

    def _append(self, name: str, rhs: str) -> None:
        existing = self.expander.env.get(name)
        if existing is None:
            # Appending to an undefined variable behaves like a recursive
            # assignment in the supported subset.
            self.expander.env[name] = Binding("lazy", rhs)
            return
        if existing.kind == "immediate":
            added = self.expander.expand(rhs)
            self.expander.env[name] = Binding(
                "immediate", f"{existing.text} {added}".strip()
            )
        else:
            self.expander.env[name] = Binding(
                "lazy", f"{existing.text} {rhs}".strip()
            )

    # ------------------------------------------------------------------ rule
    def _parse_rule_header(self, code: str, lineno: int) -> RawRule:
        if "::" in code:
            lhs, rhs = code.split("::", 1)
        else:
            lhs, rhs = code.split(":", 1)

        targets_line = lhs.strip()
        if not targets_line:
            raise MakefileError(
                SYNTAX_ERROR, f"line {lineno}: rule has no target: {code!r}"
            )

        if "|" in rhs:
            regular_group, order_group = rhs.split("|", 1)
        else:
            regular_group, order_group = rhs, ""

        target_tokens = targets_line.split()
        is_phony = ".PHONY" in target_tokens
        return RawRule(
            targets_line=targets_line,
            regular_group=regular_group.strip(),
            order_group=order_group.strip(),
            is_phony_directive=is_phony,
        )

    # ----------------------------------------------------------------- parse
    def parse(self) -> ParsedMakefile:
        for lineno, line in enumerate(join_continuations(self.makefile), start=1):
            if line.startswith("\t"):
                if self._current_rule is None:
                    raise MakefileError(
                        ORPHAN_RECIPE,
                        f"line {lineno}: recipe line appears before any rule: "
                        f"{line[1:]!r}",
                    )
                self._current_rule.commands.append(line[1:])
                continue

            code = strip_comment(line)
            if not code.strip():
                continue

            match = _ASSIGN_RE.match(code)
            if match is not None:
                name, op, rhs = match.group(1), match.group(2), match.group(3).strip()
                self._assign(name, op, rhs, lineno)
                # An assignment ends the recipe block of the preceding rule.
                self._current_rule = None
                continue

            if ":" in code:
                rule = self._parse_rule_header(code, lineno)
                self.rules.append(rule)
                self._current_rule = rule

                if rule.is_phony_directive:
                    self.phony_raw.extend(rule.regular_group.split())
                    self.phony_raw.extend(rule.order_group.split())
                    continue

                if self.default_target_raw is None:
                    for token in rule.targets_line.split():
                        if "%" not in token:
                            self.default_target_raw = token
                            break
                continue

            raise MakefileError(
                SYNTAX_ERROR,
                f"line {lineno}: expected an assignment or rule, got {line!r}",
            )

        return ParsedMakefile(
            env=self.expander.env,
            rules=self.rules,
            phony_raw=self.phony_raw,
            default_target_raw=self.default_target_raw,
        )


def parse_makefile(makefile: str, overrides: Optional[dict] = None) -> ParsedMakefile:
    return MakefileParser(makefile, overrides).parse()

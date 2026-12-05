"""Variable expansion for the makefilex subset.

Models the two GNU Make assignment flavours:

* ``=`` / ``?=`` / command-line overrides are *recursive* (lazy): the raw
  right-hand side is stored and expanded on every use, so later assignments
  to referenced variables are visible.
* ``:=`` is *simple* (immediate): the right-hand side is expanded once at
  assignment time and the resulting string is stored verbatim.

The scanner understands ``$(VAR)`` / ``${VAR}`` (including nested references),
``$$`` (escaped dollar) and the recipe automatic variables ``$@``, ``$<``,
``$^``, ``$+``, ``$?`` and ``$*``.  A bare ``$X`` (single character) is treated
as a one-character variable reference, as in GNU Make.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .errors import MakefileError, RECURSIVE_VAR_LOOP, UNCLOSED_VAR_REF


#: Automatic variables that only have meaning inside a recipe.
AUTO_VARS = frozenset({"@", "<", "^", "+", "?", "*"})


@dataclass
class Binding:
    """A single variable binding.

    ``kind="lazy"`` stores an unexpanded expression in ``text``;
    ``kind="immediate"`` stores the already-expanded value in ``text``.
    ``locked`` marks command-line/``overrides`` variables that ordinary
    makefile assignments must not replace.
    """

    kind: str
    text: str
    locked: bool = False


@dataclass
class RecipeContext:
    """Resolution context for expanding one recipe command."""

    target: str = ""
    regular: list = field(default_factory=list)
    order_only: list = field(default_factory=list)
    stem: Optional[str] = None
    question: list = field(default_factory=list)


def dedup_preserve_order(items):
    """Return ``items`` with duplicates removed, keeping first occurrence."""
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


class Expander:
    """Single-pass ``$`` scanner with recursive variable lookup."""

    def __init__(self, env: Optional[dict] = None):
        self.env: dict[str, Binding] = dict(env or {})

    # ------------------------------------------------------------------ lookup
    def lookup(self, name: str, ctx: Optional[RecipeContext], stack: tuple) -> str:
        if name in stack:
            chain = " -> ".join(stack + (name,))
            raise MakefileError(
                RECURSIVE_VAR_LOOP,
                f"recursive variable reference loop: {chain}",
            )
        binding = self.env.get(name)
        if binding is None:
            return ""
        if binding.kind == "immediate":
            # Already fully expanded at assignment time; substitute verbatim.
            return binding.text
        return self.expand(binding.text, ctx, stack + (name,))

    def automatic(self, name: str, ctx: Optional[RecipeContext]) -> str:
        if ctx is None:
            return ""
        if name == "@":
            return ctx.target
        if name == "<":
            return ctx.regular[0] if ctx.regular else ""
        if name == "^":
            return " ".join(dedup_preserve_order(ctx.regular))
        if name == "+":
            return " ".join(ctx.regular)
        if name == "?":
            return " ".join(dedup_preserve_order(ctx.question))
        if name == "*":
            return ctx.stem if ctx.stem is not None else ""
        return ""

    # --------------------------------------------------------------- expansion
    def expand(self, text: str, ctx: Optional[RecipeContext] = None,
               stack: tuple = ()) -> str:
        out = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch != "$":
                out.append(ch)
                i += 1
                continue

            if i + 1 >= n:
                # A trailing lone '$' is emitted literally by GNU Make.
                out.append("$")
                i += 1
                continue

            nxt = text[i + 1]

            if nxt == "$":
                out.append("$")
                i += 2
                continue

            if nxt in ("(", "{"):
                close = ")" if nxt == "(" else "}"
                depth = 1
                j = i + 2
                while j < n and depth > 0:
                    c = text[j]
                    if c == nxt:
                        depth += 1
                    elif c == close:
                        depth -= 1
                    j += 1
                if depth > 0:
                    opener = "$(" if nxt == "(" else "${"
                    raise MakefileError(
                        UNCLOSED_VAR_REF,
                        f"unclosed variable reference {opener} in {text!r}",
                    )
                inner = text[i + 2:j - 1]
                # The reference name may itself contain references, e.g.
                # $(A$(B)C); expand it before looking the name up.
                name = self.expand(inner, ctx, stack)
                out.append(self.lookup(name, ctx, stack))
                i = j
                continue

            if nxt in AUTO_VARS:
                out.append(self.automatic(nxt, ctx))
                i += 2
                continue

            if nxt.isalpha() or nxt == "_" or nxt.isdigit():
                # GNU Make treats $X as a reference to the one-char variable X.
                out.append(self.lookup(nxt, ctx, stack))
                i += 2
                continue

            # '$' followed by an unrecognised character: keep the '$' and
            # let the following character be processed literally.
            out.append("$")
            i += 1

        return "".join(out)

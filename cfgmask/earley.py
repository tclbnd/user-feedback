"""Earley-based CFG auditor and incremental constrained-decoding mask engine.

This module replaces the depth-capped recursive-descent baseline, which could
neither handle left recursion nor reason about empty productions / dead-end
nonterminals.  It provides:

* static fixed-point analyses: nullable set, productive (terminating) set,
  reachable set and the resulting EMPTY_LANGUAGE / UNREACHABLE / UNPRODUCTIVE
  diagnostics;
* a chart-based Earley prefix matcher that supports arbitrary left recursion,
  right recursion, ambiguity and epsilon productions without any recursion
  depth bound;
* terminable pruning: productions containing unproductive / undefined
  nonterminals are removed before matching, so prefixes that can only lead to
  a dead end are never reported as valid;
* character classes with multiple ranges, leading ``^`` negation and
  backslash escapes.
"""


# ---------------------------------------------------------------------------
# Character classes
# ---------------------------------------------------------------------------

_ESCAPE_MAP = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "\\": "\\",
    "-": "-",
    "^": "^",
}


def _parse_charset(spec):
    """Compile a charset spec into a single-character predicate.

    Supported syntax (mirrors the common regex-style convention):

    * ``a-z`` ranges, any number of them, e.g. ``a-zA-Z0-9``;
    * a leading ``^`` negates the whole class, e.g. ``^0-9``;
    * ``\\`` escapes the next character (``\\n``/``\\t``/``\\r`` are mapped
      to control characters, everything else stands for itself), which also
      allows literal ``-``, ``^`` and ``\\`` inside a class;
    * a ``-`` at the very start or end of the (un-escaped) spec is literal.
    """
    negate = False
    body = spec
    if body.startswith("^"):
        negate = True
        body = body[1:]

    intervals = []
    i = 0
    n = len(body)
    while i < n:
        # First endpoint (possibly escaped).
        if body[i] == "\\" and i + 1 < n:
            lo = _ESCAPE_MAP.get(body[i + 1], body[i + 1])
            i += 2
        else:
            lo = body[i]
            i += 1
        # Range only when a '-' with a character after it follows.
        if i < n and body[i] == "-" and i + 1 < n:
            j = i + 1
            if body[j] == "\\" and j + 1 < n:
                hi = _ESCAPE_MAP.get(body[j + 1], body[j + 1])
                i = j + 2
            else:
                hi = body[j]
                i = j + 1
            if lo > hi:
                lo, hi = hi, lo
            intervals.append((lo, hi))
        else:
            intervals.append((lo, lo))

    def matches(ch):
        inside = any(lo <= ch <= hi for lo, hi in intervals)
        return (not inside) if negate else inside

    return matches


# ---------------------------------------------------------------------------
# Static grammar analysis
# ---------------------------------------------------------------------------

def _analyze(start, rules):
    """Return the fixed-point analyses used by the auditor and the matcher."""
    defined = set(rules)

    undefined = set()
    for prods in rules.values():
        for prod in prods:
            for sym in prod:
                if "nt" in sym and sym["nt"] not in defined:
                    undefined.add(sym["nt"])

    # Nullable set: A is nullable iff it has a production whose symbols are
    # all nullable nonterminals (terminals are never nullable; the empty
    # production vacuously satisfies the condition).
    nullable = set()
    changed = True
    while changed:
        changed = False
        for nt, prods in rules.items():
            if nt in nullable:
                continue
            for prod in prods:
                if all("nt" in sym and sym["nt"] in nullable for sym in prod):
                    nullable.add(nt)
                    changed = True
                    break

    # Productive set: A is productive iff some production consists solely of
    # terminals and productive nonterminals, i.e. A can derive a finite
    # terminal string.  Nonterminals such as ``Dead -> Dead "x"`` never enter
    # the set, and an empty production makes its owner productive immediately.
    productive = set()
    changed = True
    while changed:
        changed = False
        for nt, prods in rules.items():
            if nt in productive:
                continue
            for prod in prods:
                if all(
                    ("lit" in sym)
                    or ("charset" in sym)
                    or ("nt" in sym and sym["nt"] in productive)
                    for sym in prod
                ):
                    productive.add(nt)
                    changed = True
                    break

    # Reachable set: defined nonterminals reachable from the start symbol.
    reachable = set()
    if start in defined:
        stack = [start]
        while stack:
            nt = stack.pop()
            if nt in reachable:
                continue
            reachable.add(nt)
            for prod in rules.get(nt, ()):
                for sym in prod:
                    if "nt" in sym:
                        ref = sym["nt"]
                        if ref in defined and ref not in reachable:
                            stack.append(ref)

    return {
        "defined": defined,
        "undefined": undefined,
        "nullable": nullable,
        "productive": productive,
        "reachable": reachable,
    }


def audit_grammar(start, rules):
    """Run the full static CFG diagnosis described in README.md."""
    info = _analyze(start, rules)
    defined = info["defined"]
    nullable = info["nullable"]
    productive = info["productive"]
    reachable = info["reachable"]

    issues = []
    if start not in defined:
        issues.append(("UNDEFINED_START", start))
    for ref in sorted(info["undefined"]):
        issues.append(("UNDEFINED_NONTERMINAL", ref))
    for nt in sorted(defined):
        if nt not in reachable:
            issues.append(("UNREACHABLE_NONTERMINAL", nt))
        if nt not in productive:
            issues.append(("UNPRODUCTIVE_NONTERMINAL", nt))
    if start in defined and start not in productive:
        issues.append(("EMPTY_LANGUAGE", start))

    issues = sorted(set(issues))
    return {
        "op": "audit_grammar",
        "ok": not issues,
        "nullable": sorted(nullable),
        "issue_count": len(issues),
        "issues": [{"code": code, "symbol": symbol} for code, symbol in issues],
    }


# ---------------------------------------------------------------------------
# Earley incremental prefix matcher
# ---------------------------------------------------------------------------

class _EarleyPrefix:
    """Position-indexed chart Earley matcher over a pruned grammar.

    An Earley item is a 4-tuple ``(rule_nt, rule_index, dot, start)`` where
    ``start`` is the input position at which the item's nonterminal began.
    Literals are flattened into one-character atoms and charsets into
    predicate atoms so every scan step consumes exactly one input character.

    Keeping one chart per input position is what lets *completion* find the
    items waiting for a reduced nonterminal in the chart at that item's
    ``start`` position; a single live chart would lose them across a scan.
    All expansion is iterative (work-list closure), therefore left recursion
    and epsilon productions terminate naturally and there is no recursion
    depth bound.  A forked matcher copies the charts and shares the immutable
    compiled grammar, giving incremental per-token evaluation.
    """

    def __init__(self, start, rules, analysis=None):
        if analysis is None:
            analysis = _analyze(start, rules)
        self._start = start
        self._productive = analysis["productive"]

        # Terminable pruning: keep only productive nonterminals and drop any
        # production referencing an unproductive / undefined nonterminal.
        compiled = {}
        for nt, prods in rules.items():
            if nt not in self._productive:
                continue
            kept = []
            for prod in prods:
                if all(self._symbol_viable(sym) for sym in prod):
                    kept.append(tuple(atom for sym in prod for atom in self._flatten(sym)))
            if kept:
                compiled[nt] = kept
        self._rules = compiled

        # charts[k] holds the item set after k input characters.
        self._charts = [set()]
        if start in self._rules:
            seed = {(start, idx, 0, 0) for idx in range(len(self._rules[start]))}
        else:
            seed = set()
        self._grow(seed, 0)

    # -- grammar preparation ------------------------------------------------

    def _symbol_viable(self, sym):
        if "nt" in sym:
            return sym["nt"] in self._productive
        return True  # every terminal symbol is terminable

    @staticmethod
    def _flatten(sym):
        if "nt" in sym:
            return [("nt", sym["nt"])]
        if "lit" in sym:
            return [("lit", ch) for ch in sym["lit"]]
        return [("cls", _parse_charset(sym["charset"]))]

    # -- Earley machinery ---------------------------------------------------

    def _grow(self, seeds, position):
        """Run prediction/completion to close the chart at ``position``."""
        chart = self._charts[position]
        chart.update(seeds)
        work = list(seeds)
        while work:
            nt, rule_idx, dot, start = work.pop()
            atoms = self._rules[nt][rule_idx]
            if dot == len(atoms):
                # Completion: the finished item began at ``start``, so the
                # items waiting for nt live in charts[start].
                for other_nt, other_idx, other_dot, other_start in list(self._charts[start]):
                    other_atoms = self._rules[other_nt][other_idx]
                    if other_dot < len(other_atoms) and other_atoms[other_dot] == ("nt", nt):
                        new_item = (other_nt, other_idx, other_dot + 1, other_start)
                        if new_item not in chart:
                            chart.add(new_item)
                            work.append(new_item)
            else:
                kind, value = atoms[dot]
                if kind == "nt":
                    # Prediction, including epsilon rules (dot == 0 == len).
                    for idx in range(len(self._rules.get(value, ()))):
                        new_item = (value, idx, 0, position)
                        if new_item not in chart:
                            chart.add(new_item)
                            work.append(new_item)

    def feed(self, ch):
        """Advance the matcher by one input character."""
        position = len(self._charts)
        nxt = set()
        for nt, rule_idx, dot, start in self._charts[position - 1]:
            atoms = self._rules[nt][rule_idx]
            if dot < len(atoms):
                kind, value = atoms[dot]
                if kind == "lit" and value == ch:
                    nxt.add((nt, rule_idx, dot + 1, start))
                elif kind == "cls" and value(ch):
                    nxt.add((nt, rule_idx, dot + 1, start))
        self._charts.append(set())
        if nxt:
            self._grow(nxt, position)
        return self

    def fork(self):
        """Return an independent copy sharing the immutable compiled grammar."""
        clone = self.__new__(_EarleyPrefix)
        clone._start = self._start
        clone._productive = self._productive
        clone._rules = self._rules
        clone._charts = [set(chart) for chart in self._charts]
        return clone

    # -- queries ------------------------------------------------------------

    @staticmethod
    def _tail_viable(atoms, dot, productive):
        return all(
            kind != "nt" or value in productive for kind, value in atoms[dot:]
        )

    @property
    def valid(self):
        """True iff some item can still be extended to a finite terminal string."""
        chart = self._charts[-1]
        return any(
            self._tail_viable(self._rules[nt][rule_idx], dot, self._productive)
            for nt, rule_idx, dot, _start in chart
        )

    @property
    def complete(self):
        """True iff the start symbol has a fully reduced item spanning the input."""
        return any(
            nt == self._start
            and start == 0
            and dot == len(self._rules[nt][rule_idx])
            for nt, rule_idx, dot, start in self._charts[-1]
        )


# ---------------------------------------------------------------------------
# Token mask computation
# ---------------------------------------------------------------------------

def compute_token_mask(start, rules, prefix, vocab):
    analysis = _analyze(start, rules)
    matcher = _EarleyPrefix(start, rules, analysis)
    for ch in prefix:
        matcher.feed(ch)

    prefix_valid = matcher.valid
    prefix_complete = matcher.complete

    allowed_ids = []
    blocked_ids = []
    for tok in sorted(vocab, key=lambda item: item["id"]):
        if tok.get("is_eos"):
            ok = prefix_complete
        else:
            branch = matcher.fork()
            for ch in tok["text"]:
                branch.feed(ch)
            ok = branch.valid
        if ok:
            allowed_ids.append(tok["id"])
        else:
            blocked_ids.append(tok["id"])

    return {
        "op": "mask",
        "prefix_valid": prefix_valid,
        "prefix_complete": prefix_complete,
        "allowed_ids": allowed_ids,
        "blocked_ids": blocked_ids,
    }


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "audit_grammar":
            out.append(audit_grammar(item["start"], item["rules"]))
        elif op == "mask":
            out.append(
                compute_token_mask(
                    item["start"], item["rules"], item["prefix"], item["vocab"]
                )
            )
        else:
            raise ValueError(f"unsupported op: {op}")
    return out

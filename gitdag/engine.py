"""Commit graph queries: ancestry, merge bases, independent tips and ranges.

The query semantics follow git-merge-base(1) (best common ancestors,
``--all`` / ``--octopus`` / ``--independent``), git-rev-list(1) (set based
limiting, ``--ancestry-path`` and ``--first-parent``) and gitrevisions(7)
(``^<n>`` / ``~<n>`` suffixes and the ``..`` / ``...`` range notations),
restricted to the contract documented in README.md.

Output ordering is the repository convention from README.md: every
descendant that is in the result list is emitted before its ancestors;
among commits not forced by that partial order, larger ``time`` wins and
then the smaller ``id``.
"""

import heapq
import re

OPS = ("is_ancestor", "merge_base", "independent", "rev_list")

_ID_RE = re.compile(r"[A-Za-z0-9_-]+\Z")
_REV_HEAD_RE = re.compile(r"[A-Za-z0-9_-]+")


class GraphError(ValueError):
    """Input document does not follow the case schema or a rev is unresolvable."""


class Graph:
    def __init__(self, commits):
        if not isinstance(commits, list) or not commits:
            raise GraphError("commits must be a non-empty list")
        self.parents = {}
        self.time = {}
        seen = set()
        for index, commit in enumerate(commits):
            if not isinstance(commit, dict):
                raise GraphError("commits[%d] must be a commit object" % index)
            cid = commit.get("id")
            if not isinstance(cid, str) or not _ID_RE.match(cid):
                raise GraphError(
                    "commits[%d].id must be a non-empty string of [A-Za-z0-9_-]" % index)
            if cid in seen:
                raise GraphError("duplicate commit id %r" % cid)
            seen.add(cid)
            parents = commit.get("parents", [])
            if not isinstance(parents, list):
                raise GraphError("commit %r parents must be a list" % cid)
            for parent in parents:
                if not isinstance(parent, str):
                    raise GraphError("commit %r has a non-string parent %r" % (cid, parent))
            if len(set(parents)) != len(parents):
                raise GraphError("commit %r lists the same parent more than once" % cid)
            when = commit.get("time")
            if isinstance(when, bool) or not isinstance(when, int) or when < 0:
                raise GraphError("commit %r time must be a non-negative integer" % cid)
            self.parents[cid] = list(parents)
            self.time[cid] = when
        for cid, parents in self.parents.items():
            for parent in parents:
                if parent not in self.parents:
                    raise GraphError(
                        "commit %r references unknown parent %r" % (cid, parent))
                if parent == cid:
                    raise GraphError("commit %r cannot be its own parent" % cid)
        self._ensure_acyclic()
        self._ancestor_cache = {}

    # ------------------------------------------------------------------ graph
    def _ensure_acyclic(self):
        white, gray, black = 0, 1, 2
        color = {cid: white for cid in self.parents}
        for start in self.parents:
            if color[start] != white:
                continue
            color[start] = gray
            stack = [(start, 0)]  # (node, next parent index to visit)
            while stack:
                node, next_index = stack[-1]
                parents = self.parents[node]
                if next_index < len(parents):
                    parent = parents[next_index]
                    stack[-1] = (node, next_index + 1)
                    if color[parent] == gray:
                        raise GraphError("commit graph contains a cycle at %r" % parent)
                    if color[parent] == white:
                        color[parent] = gray
                        stack.append((parent, 0))
                else:
                    color[node] = black
                    stack.pop()

    def ancestors(self, cid, first_parent=False):
        """Reachable commits from ``cid`` via parent links (``cid`` included).

        With ``first_parent=True`` only the first parent of each merge is
        followed, matching ``git rev-list --first-parent`` inclusion.
        """
        if not first_parent:
            cached = self._ancestor_cache.get(cid)
            if cached is not None:
                return cached
        reached = set()
        stack = [cid]
        while stack:
            current = stack.pop()
            if current in reached:
                continue
            reached.add(current)
            parents = self.parents[current]
            if first_parent:
                if parents:
                    stack.append(parents[0])
            else:
                stack.extend(parents)
        if not first_parent:
            self._ancestor_cache[cid] = reached
        return reached

    def order(self, ids):
        """Sort result ids with the README repository convention.

        Every ancestor/descendant pair both present in the list is ordered
        descendant-first.  Among commits not constrained by such a pair,
        larger ``time`` comes first and ties break by ascending ``id``.
        The constraints form a DAG (the commit graph is acyclic), so a
        Kahn emission with a ``(-time, id)`` priority heap gives one
        deterministic order satisfying every required precedence.
        """
        selected = set(ids)
        if not selected:
            return []
        indegree = {cid: 0 for cid in selected}
        emit_before = {cid: [] for cid in selected}
        for descendant in selected:
            for ancestor in self.ancestors(descendant):
                if ancestor in selected and ancestor != descendant:
                    # descendant must be emitted before this ancestor
                    emit_before[descendant].append(ancestor)
                    indegree[ancestor] += 1
        heap = [(-self.time[cid], cid) for cid in selected if indegree[cid] == 0]
        heapq.heapify(heap)
        ordered = []
        while heap:
            _, cid = heapq.heappop(heap)
            ordered.append(cid)
            for ancestor in emit_before[cid]:
                indegree[ancestor] -= 1
                if indegree[ancestor] == 0:
                    heapq.heappush(heap, (-self.time[ancestor], ancestor))
        if len(ordered) != len(selected):
            raise GraphError("cannot order a cyclic commit graph")
        return ordered

    # ------------------------------------------------------------- revisions
    def resolve(self, rev):
        """Resolve a gitrevisions(7) ``<rev>``: id plus ``^<n>``/``~<n>``.

        ``^n`` is the n-th parent (1-based, parent order as declared);
        bare ``^`` is ``^1`` and ``^0`` is the commit itself.  ``~n`` is
        n first-parent generations; bare ``~`` is ``~1`` and ``~0`` is
        the commit itself.  Suffixes may be chained, e.g. ``a3~1^2``.
        """
        if not isinstance(rev, str) or not rev:
            raise GraphError("invalid revision %r" % (rev,))
        match = _REV_HEAD_RE.match(rev)
        if not match:
            raise GraphError("unknown revision %r" % rev)
        cid = match.group(0)
        if cid not in self.parents:
            raise GraphError("unknown revision %r" % rev)
        current = cid
        pos = len(cid)
        while pos < len(rev):
            operator = rev[pos]
            if operator not in ("^", "~"):
                raise GraphError("invalid revision suffix %r in %r" % (rev[pos:], rev))
            pos += 1
            number = 0
            digits = False
            while pos < len(rev) and "0" <= rev[pos] <= "9":
                number = number * 10 + (ord(rev[pos]) - ord("0"))
                digits = True
                pos += 1
            if not digits:
                number = 1
            if operator == "^":
                if number == 0:
                    continue  # <rev>^0 denotes the commit itself
                parents = self.parents[current]
                if number > len(parents):
                    raise GraphError(
                        "revision %r: commit %r has no %dth parent" % (rev, current, number))
                current = parents[number - 1]
            else:
                for _ in range(number):
                    parents = self.parents[current]
                    if not parents:
                        raise GraphError(
                            "revision %r: first-parent chain ends at %r" % (rev, current))
                    current = parents[0]
        return current

    def lookup(self, rev):
        """Resolve a revision (kept as the prototype's public entry point)."""
        return self.resolve(rev)

    # ----------------------------------------------------------- merge base
    def _best_common(self, tips, octopus):
        """Return the best (maximal) common ancestors of the tips.

        For ``octopus`` the common set is the intersection of every tip's
        ancestor set, as ``git merge-base --octopus``.  Otherwise git
        treats the first argument as one side and a hypothetical merge
        of the remaining arguments as the other side, i.e. the common
        set is ``anc(tips[0]) & union(anc(tips[1:]))`` (see the
        DISCUSSION section of git-merge-base(1)).  A common ancestor is
        best when no other common ancestor is a strict descendant of it.
        """
        tip_sets = [self.ancestors(tip) for tip in tips]
        if octopus:
            common = set.intersection(*tip_sets)
        else:
            rest = set()
            for reachable in tip_sets[1:]:
                rest |= reachable
            common = tip_sets[0] & rest
        best = []
        for candidate in common:
            for other in common:
                if candidate != other and candidate in self.ancestors(other):
                    break  # ``other`` is a better common ancestor
            else:
                best.append(candidate)
        return best

    def merge_base(self, query):
        revs = query.get("commits")
        if not isinstance(revs, list) or len(revs) < 2:
            raise GraphError("merge_base needs at least two revisions")
        for flag in ("all", "octopus"):
            if flag in query and not isinstance(query[flag], bool):
                raise GraphError("merge_base flag %r must be a boolean" % flag)
        tips = [self.resolve(rev) for rev in revs]
        all_bases = query.get("all", False)
        octopus = query.get("octopus", False)
        bases = self._best_common(tips, octopus=octopus)
        ordered = self.order(bases)
        # README: without ``all`` only the first after repository sorting survives.
        return ordered if all_bases else ordered[:1]

    # ---------------------------------------------------------- independent
    def independent(self, query):
        """Commits among the arguments not reachable from any other argument.

        Mirrors ``git merge-base --independent``: the minimal subset of
        supplied commits with the same reachable ancestors.
        """
        revs = query.get("commits")
        if not isinstance(revs, list) or len(revs) < 1:
            raise GraphError("independent needs at least one revision")
        tips = []
        for rev in revs:
            resolved = self.resolve(rev)
            if resolved not in tips:
                tips.append(resolved)
        kept = [tip for tip in tips
                if not any(tip != other and tip in self.ancestors(other) for other in tips)]
        return self.order(kept)

    # -------------------------------------------------------------- rev-list
    def _parse_spec(self, spec):
        """Parse the space-separated rev-list spec.

        Returns ``(positive_tips, negative_tips, anchors, has_exclusion_end)``.
        Notations are desugared per gitrevisions(7) and git-rev-list(1):

        * ``<rev>``            -> positive tip;
        * ``^<rev>``           -> negative tip;
        * ``L..R``             -> positive ``R``, negative ``L`` (``^L R``);
        * ``L...R``            -> positive ``L`` and ``R`` plus every best
                                  merge base of ``L``/``R`` as negative tips,
                                  which yields the symmetric difference.

        ``anchors`` collects the named excluded endpoints (``^<rev>`` and
        the left side of ``..``) used by ``--ancestry-path``.
        """
        if not isinstance(spec, str) or not spec.split():
            raise GraphError("rev_list spec must be a non-empty string")
        positive, negative, anchors = [], [], []
        has_exclusion_end = False
        for token in spec.split():
            if "..." in token:
                left_text, right_text = token.split("...", 1)
                if not left_text or not right_text:
                    raise GraphError("empty endpoint in three-dot range %r" % token)
                left = self.resolve(left_text)
                right = self.resolve(right_text)
                positive.extend((left, right))
                # Excluding all best merge bases (and their ancestors) removes
                # exactly the common ancestors -> symmetric difference.
                negative.extend(self._best_common([left, right], octopus=False))
            elif ".." in token:
                left_text, right_text = token.split("..", 1)
                if not left_text or not right_text:
                    raise GraphError("empty endpoint in two-dot range %r" % token)
                left = self.resolve(left_text)
                right = self.resolve(right_text)
                positive.append(right)
                negative.append(left)
                anchors.append(left)
                has_exclusion_end = True
            elif token.startswith("^"):
                excluded_text = token[1:]
                if not excluded_text:
                    raise GraphError("empty exclusion revision in token %r" % token)
                excluded = self.resolve(excluded_text)
                negative.append(excluded)
                anchors.append(excluded)
                has_exclusion_end = True
            else:
                positive.append(self.resolve(token))
        return positive, negative, anchors, has_exclusion_end

    def rev_list(self, query):
        spec = query.get("spec")
        ancestry_path = query.get("ancestry_path", False)
        first_parent = query.get("first_parent", False)
        for flag in ("ancestry_path", "first_parent"):
            if flag in query and not isinstance(query[flag], bool):
                raise GraphError("rev_list flag %r must be a boolean" % flag)
        if not isinstance(ancestry_path, bool) or not isinstance(first_parent, bool):
            raise GraphError("rev_list switches must be booleans")
        positive, negative, anchors, has_exclusion_end = self._parse_spec(spec)
        if ancestry_path and not has_exclusion_end:
            raise GraphError(
                "ancestry_path requires a spec with an exclusion end "
                "(^<rev> token or <rev>..<rev> range)")
        # Inclusion follows first parents when requested; exclusions always
        # use the full parent graph (git's default; --exclude-first-parent-only
        # is not part of this contract).
        included = set()
        for tip in positive:
            included |= self.ancestors(tip, first_parent=first_parent)
        excluded = set()
        for tip in negative:
            excluded |= self.ancestors(tip)
        picked = included - excluded
        if ancestry_path:
            def on_ancestry_path(commit):
                for anchor in anchors:
                    if commit == anchor:
                        return True
                    if commit in self.ancestors(anchor):
                        return True  # commit is an ancestor of the anchor
                    if anchor in self.ancestors(commit):
                        return True  # commit is a descendant of the anchor
                return False
            picked = {commit for commit in picked if on_ancestry_path(commit)}
        return self.order(picked)

    # -------------------------------------------------------------- dispatch
    def answer(self, query):
        if not isinstance(query, dict):
            raise GraphError("query must be an object")
        op = query.get("op")
        if op == "is_ancestor":
            a = self.resolve(query.get("a"))
            b = self.resolve(query.get("b"))
            return a in self.ancestors(b)
        if op == "merge_base":
            return self.merge_base(query)
        if op == "independent":
            return self.independent(query)
        if op == "rev_list":
            return self.rev_list(query)
        raise GraphError("unsupported op %r" % op)


def evaluate_case(case):
    if not isinstance(case, dict):
        raise GraphError("case must be a JSON object")
    name = case.get("name")
    if not isinstance(name, str) or not name:
        raise GraphError("case needs a non-empty name")
    commits = case.get("commits")
    if not isinstance(commits, list) or not commits:
        raise GraphError("case needs a non-empty commits list")
    queries = case.get("queries")
    if not isinstance(queries, list) or not queries:
        raise GraphError("case needs a non-empty queries list")
    graph = Graph(commits)
    results = []
    for query in queries:
        if not isinstance(query, dict):
            raise GraphError("each query must be an object")
        results.append({"op": query.get("op"), "result": graph.answer(query)})
    return {"name": name, "valid": True, "error": None, "results": results}

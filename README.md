# semverx

Zero-dependency Python 3.9 SemVer 2.0.0 parser, range evaluator (with prerelease isolation), and minimal/highest dependency resolver with backtracking and cycle/conflict detection.

## Layout

- `semverx/__init__.py`, `semverx/version.py`, `semverx/solver.py`: Exports `SemverError`, `parse_version`, `compare_versions`, `parse_range`, `satisfies`, `select_versions`, `resolve_dependencies`, `evaluate_case`.
- `semver_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_semver.json`, `strict_semver.json`); `tests/test_semverx.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B semver_check.py fixtures/basic_semver.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional non-empty `str`, defaults to file stem).
- `operations` (required `list`):
  - `parse`: `{"op": "parse", "version": str}`. Returns `{"op": "parse", "ok": true, "parsed": {"major": int, "minor": int, "patch": int, "prerelease": list[str], "build": list[str], "canonical": str}}` or `{"op": "parse", "ok": false, "parsed": null}`.
  - `compare`: `{"op": "compare", "a": str, "b": str}`. Both must be valid SemVer 2.0.0 strings; returns `{"op": "compare", "result": -1 | 0 | 1}`.
  - `match`: `{"op": "match", "range": str, "versions": list[str]}`. Every entry in `versions` must be a valid SemVer 2.0.0 string. If `range` is invalid, returns `{"op": "match", "ok": false, "matched": [], "best_minimal": null, "best_highest": null}`. Otherwise returns `{"op": "match", "ok": true, "matched": list[str], "best_minimal": str | null, "best_highest": str | null}` where `matched` is sorted ascending by SemVer precedence (preserving original strings and input order on equal precedence).
  - `resolve`: `{"op": "resolve", "strategy"?: "minimal" | "highest", "root": dict[str, str], "registry": dict[str, dict[str, dict[str, str]]]}`. Default `strategy` is `"minimal"`. All versions in `registry` and all range expressions in `root` and `registry` must be syntactically valid; invalid schemas/versions/ranges fail the case (`valid: false`, exit `1`). Returns `{"op": "resolve", "status": "ok" | "cycle" | "conflict", "resolved": dict | null, "cycle": list[str] | null, "conflict": dict | null}`.

## SemVer 2.0.0 & Range Rules Summary

- **Strict Version Syntax**: `<major>.<minor>.<patch>[-<prerelease>][+<build>]` (no leading `v`, no surrounding whitespace). `major`, `minor`, `patch` are non-negative base-10 integers without leading zeros (`0` ok; `01` rejected). `prerelease` is dot-separated non-empty `[0-9A-Za-z-]+` identifiers where purely numeric identifiers forbid leading zeros (`01` rejected, `01a` valid). `build` is dot-separated non-empty `[0-9A-Za-z-]+` identifiers (leading zeros in numeric build tags such as `001` are allowed).
- **Precedence Comparison**: Compare `(major, minor, patch)`. A normal release has higher precedence than any prerelease with the same core triple (`1.0.0 > 1.0.0-rc.1`). Two prereleases compare dot-separated identifiers left-to-right: numeric vs numeric compares numerically (`2 < 10`); numeric always `<` alphanumeric (`1 < 0a`); alphanumeric vs alphanumeric compares in ASCII order; if all leading identifiers match, fewer identifiers `<` more identifiers (`alpha < alpha.1`). Build metadata (`+build`) is preserved in `parse_version` output but completely ignored in precedence comparisons (`compare_versions("1.0.0+1", "1.0.0+2") == 0`).
- **Range Expressions**:
  - Top-level `||` forms a union of comparator sets (empty branches such as `^1.0.0 || ` are invalid).
  - Within each comparator set, whitespace-separated comparators form an intersection. Optional whitespace is allowed between an operator (`=`, `>`, `>=`, `<`, `<=`, `^`, `~`) and its version operand.
  - **Hyphen ranges (`A - B`)**: ` - ` (spaces on both sides) between two bare partial/full versions desugars to `>=A <=B` using the partial rules below.
  - **Wildcards / X-ranges (`*`, `x`, `X`, `1`, `1.x`, `1.2.x`, `1.2.*`)**:
    - `*` / `x` / `X` -> `>=0.0.0`
    - `M` / `M.x` / `M.*` -> `>=M.0.0 <M+1.0.0-0`
    - `M.m` / `M.m.x` / `M.m.*` -> `>=M.m.0 <M.(m+1).0-0`
    - Wildcard segments cannot precede concrete segments (`1.x.2` is invalid); partial/wildcard versions cannot carry `-prerelease` or `+build`.
  - **Partial comparators**: `>=M` -> `>=M.0.0`; `>=M.m` -> `>=M.m.0`; `>M` -> `>=(M+1).0.0`; `>M.m` -> `>=M.(m+1).0`; `<M` -> `<M.0.0-0`; `<M.m` -> `<M.m.0-0`; `<=M` -> `<(M+1).0.0-0`; `<=M.m` -> `<M.(m+1).0-0`; `>*` and `<*` match nothing; `>=*` and `<=*` match `>=0.0.0`.
  - **Tilde (`~`)**: `~M.m.p[-pre]` -> `>=M.m.p[-pre] <M.(m+1).0-0`; `~M.m` -> `>=M.m.0 <M.(m+1).0-0`; `~M` -> `>=M.0.0 <(M+1).0.0-0`.
  - **Caret (`^`) with zero-major rules**:
    - `^M.m.p[-pre]` (`M > 0`) -> `>=M.m.p[-pre] <(M+1).0.0-0`
    - `^0.m.p[-pre]` (`m > 0`) -> `>=0.m.p[-pre] <0.(m+1).0-0`
    - `^0.0.p[-pre]` -> `>=0.0.p[-pre] <0.0.(p+1)-0`
    - Partials: `^1.2` -> `>=1.2.0 <2.0.0-0`; `^0.2` -> `>=0.2.0 <0.3.0-0`; `^0.0` -> `>=0.0.0 <0.1.0-0`; `^0` -> `>=0.0.0 <1.0.0-0`; `^1` -> `>=1.0.0 <2.0.0-0`.
- **Prerelease Isolation Rule**: A candidate version `V` containing a prerelease tag satisfies a comparator set ONLY if: (a) `V` satisfies all desugared comparators in the set, AND (b) at least one explicit comparator in that same comparator set originally specified a prerelease tag with the exact same `(major, minor, patch)` tuple as `V`. Internal `-0` upper-bound sentinels generated during desugaring never unlock prereleases. Each `||` branch evaluates prerelease isolation independently.
- **Dependency Graph Solver (`resolve_dependencies`)**:
  - Single-version global resolution: each transitively reachable package receives one version from `registry` satisfying all incoming constraints; unreachable packages are omitted from `resolved` (keys sorted alphabetically). Empty `root` resolves to `status: "ok"`, `resolved: {}`.
  - Deterministic backtracking: maintain `chosen` and active constraints collected from `root` plus `chosen` dependencies. First check whether `chosen` induces a directed dependency cycle (prune on cycle) or violates any constraint on an already chosen package (record conflict and prune). Otherwise pick the lexicographically smallest active unchosen package `P`, filter `registry[P]` candidates satisfying all active constraints on `P`, and try them in ascending SemVer order (`minimal`) or descending SemVer order (`highest`) (preserving registry insertion order on ties). The first complete acyclic assignment is returned.
  - **Cycles & Conflicts**: Dependency cycles are disallowed (the solver backtracks to find an acyclic assignment if another version avoids the cycle). If no acyclic solution exists and every constraint-satisfying exploration was pruned only by cycles, return `status: "cycle"` with `cycle` rotated to start and end at the lexicographically smallest package in the cycle (e.g. `["a", "b", "a"]`). Otherwise return `status: "conflict"` with `conflict: {"package": "<pkg>", "requirements": [{"from": "<source>", "range": "<expr>"}, ...]}` (sorted by `(from, range)`) captured from the deepest failed search state (first encountered on ties).

## Output Contract

```json
[{
  "name": "basic_semver",
  "valid": true,
  "error": null,
  "results": [
    {"op": "parse", "ok": true, "parsed": {"major": 1, "minor": 2, "patch": 3, "prerelease": ["alpha", "1"], "build": ["b45"], "canonical": "1.2.3-alpha.1+b45"}},
    {"op": "compare", "result": -1},
    {"op": "match", "ok": true, "matched": ["1.2.3", "1.9.0"], "best_minimal": "1.2.3", "best_highest": "1.9.0"},
    {"op": "resolve", "status": "ok", "resolved": {"app": "1.0.0", "core": "1.0.0"}, "cycle": null, "conflict": null}
  ]
}]
```

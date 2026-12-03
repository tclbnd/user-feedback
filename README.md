# skillreg

Zero-dependency Python 3.9 agent skill manifest validator, dependency graph auditor, capability gate, and deterministic multi-signal routing engine.

## Layout

- `skillreg/__init__.py`, `skillreg/manifest.py`, `skillreg/router.py`: Exports `RegistrySchemaError`, `parse_semver`, `satisfies_constraint`, `audit_manifests`, `route_request`, `evaluate_plan`, `evaluate_case`.
- `skillreg_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_registry.json`, `strict_registry.json`); `tests/test_skillreg.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B skillreg_check.py fixtures/basic_registry.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `audit`: `{"op": "audit", "manifests": list[dict], "allowed_capabilities"?: list[str] | null}`.
  - `route`: `{"op": "route", "manifests": list[dict], "allowed_capabilities"?: list[str] | null, "request": {"text": str, "intents"?: list[str], "top_k"?: int (default 3), "min_score"?: number (default 1.0)}}`.
  - `plan`: `{"op": "plan", "manifests": list[dict], "allowed_capabilities"?: list[str] | null, "requests": list[dict]}`. Runs `audit` once and routes every request against the resulting active skills.

Top-level schema errors (non-dict case, empty `operations`, unknown `op`, non-list `manifests`/`requests`, non-list non-null `allowed_capabilities`, invalid `request` dict, non-str `request.text`, `bool` or `< 1` for `top_k`, `bool` or non-finite `min_score`, non-int or `bool` or out-of-range `priority`, non-dict manifest entry) return `valid: false` with exit code `1`.

## Manifest, Dependency Graph & Capability Gate Rules

- **Manifest Fields**:
  - `skill_id`: required lowercase identifier matching `^[a-z][a-z0-9_-]{0,63}$`. Must be globally unique across `manifests`; if duplicated, all entries sharing that `skill_id` fail with `DUPLICATE_SKILL_ID` and enter state `"invalid"`.
  - `version`: required strict SemVer `X.Y.Z` matching `^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$` (no leading zeros or extra suffixes). Invalid values emit `INVALID_VERSION`.
  - `tools` (optional `list[str]`, default `[]`): each tool name must match `^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$` (`INVALID_TOOL_NAME`). Duplicates within one skill emit `DUPLICATE_TOOL_IN_SKILL`. Any tool name claimed by 2 or more skills triggers `TOOL_COLLISION` on every colliding skill (all marked `"invalid"`).
  - `slash_aliases` (optional `list[str]`, default `[]`): each alias matches `^[a-z][a-z0-9_-]{0,63}$` (`INVALID_SLASH_ALIAS`). Every skill reserves `{skill_id} | set(slash_aliases)`. Any command name claimed by 2 or more skills triggers `SLASH_COLLISION` on every colliding skill (all marked `"invalid"`).
  - `requires` (optional `dict[str, str]`, default `{}`): maps `dep_skill_id -> version_constraint`. Supported comma-separated AND clauses: exact `X.Y.Z` / `=X.Y.Z`, comparisons `>=`, `<=`, `>`, `<`, caret `^X.Y.Z` (`X>0 -> >=X.Y.Z, <(X+1).0.0`; `X==0,Y>0 -> >=0.Y.Z, <0.(Y+1).0`; `X==0,Y==0 -> >=0.0.Z, <0.0.(Z+1)`), tilde `~X.Y.Z` (`>=X.Y.Z, <X.(Y+1).0`), and wildcard `*`. Malformed constraints emit `INVALID_CONSTRAINT`.
  - `capabilities` (optional `list[str]`, default `[]`): each entry matches `^[a-z][a-z0-9_.-]{0,63}$` (`INVALID_CAPABILITY`).
  - `intents`, `keywords`, `negative_keywords` (optional `list[str]`, default `[]`): normalized to stripped lowercase; empty strings are ignored.
  - `priority` (optional strict `int`, not `bool`, default `0`, range `-100..100`).
- **Static Dependency Audit & Cycle Detection**:
  - Among structurally valid (non-`"invalid"`) skills, inspect `requires`:
    - `dep_id == skill_id`: record `SELF_DEPENDENCY` and canonical cycle `[skill_id, skill_id]`.
    - `dep_id` missing from valid skills: record `MISSING_DEPENDENCY`.
    - `dep_id` present with incompatible version: record `VERSION_MISMATCH`.
  - On valid directed dependency edges `skill -> dep`, enumerate all simple cycles of length >= 2. Each cycle is rotated to start at its lexicographically smallest `skill_id` and closed as `[min_id, ..., min_id]`, deduplicated and sorted in `cycles`, and reported in `errors` with `CYCLE_DETECTED`.
  - Every skill having a self/missing/mismatch/cycle error, or transitively depending on any invalid or dependency-blocked skill, is assigned state `"blocked_by_dependency"` and listed in `blocked_by_dependency` (sorted).
- **Capability Gate & Cascade Blocking**:
  - Applied to all skills not already `"invalid"` or `"blocked_by_dependency"`.
  - When `allowed_capabilities` is omitted or `null`, no capability restriction applies.
  - When `allowed_capabilities` is a list (including `[]`), any skill declaring capabilities outside the allowed set is marked `"blocked_by_capability"`, listed in `blocked_by_capability` (sorted) and `capability_blocks: [{"skill_id": str, "unauthorized": list[str]}]`.
  - Any remaining skill that directly or transitively depends on a `"blocked_by_capability"` skill is marked `"blocked_by_upstream_capability"` and listed in `cascade_blocked_by_capability` (sorted).
- **Deterministic Topological Load Order (`load_order`)**:
  - Surviving `"active"` skills are sorted in dependency-first order (if `B` requires `A`, `A` precedes `B`) using Kahn's algorithm backed by a min-heap so every zero-indegree tie picks the lexicographically smallest `skill_id`. `active_skills` lists the same active skill IDs sorted lexicographically.
  - `audit.ok` is `true` iff `audit.errors` is empty (capability gate blocks exclude skills from `active_skills` without marking static audit as errored). `errors` are sorted by `(code, skill_id or "", detail)`.

## Deterministic Multi-Signal Routing Rules

Routing operates strictly over `active_skills` (invalid, dependency-blocked, capability-blocked, and cascade-blocked skills are never eligible and appear in `skipped_inactive`).

- **Token Matching**:
  - Normalize request text with `trimmed = text.strip()` and `lower = trimmed.lower()`.
  - Pure ASCII terms (matching `^[a-z0-9 _-]+$`) collapse internal whitespace and match with ASCII identifier boundaries `(?<![a-z0-9_-])...(?![a-z0-9_-])` so `"sql"` does not match `"nosql"` and `"art"` does not match `"chart"`.
  - Non-ASCII or symbol-containing terms match by case-insensitive substring (`term in lower`).
- **Priority 1 — Explicit Slash Command (`/skill`)**:
  - If `trimmed.lower()` matches `^/([a-z][a-z0-9_-]{0,63})(?:\s|$)`:
    - If the command matches an active skill's `skill_id` or `slash_aliases`: immediately return `mode: "slash_command"`, `unresolved_command: null`, single candidate with `score: 1000.0`, `base_score: 1000.0`, `priority_bonus: 0.0`, `reasons: ["slash:/<cmd>"]` (bypasses `negative_keywords` and `min_score`).
    - Otherwise (unknown skill or blocked/inactive skill): return `mode: "slash_unresolved"`, `unresolved_command: cmd`, `candidates: []` (never falls back to unrelated skills).
- **Priority 2 — Negative Keyword Veto**:
  - For each active skill, collect all distinct matched `negative_keywords` (sorted). Any skill with >= 1 match is vetoed (`vetoed: [{"skill_id": ..., "matched_negative_keywords": [...]}]`, sorted by `skill_id`) and excluded from scoring.
- **Priority 3 — Multi-Signal Scoring, Threshold & Tie-Break**:
  - `matched_intents`: sorted intersection of normalized `request.intents` and `skill.intents` (`3.0` points each).
  - `matched_keywords`: sorted distinct normalized `skill.keywords` matching the request text (`2.0` points each; repeated occurrences of the same keyword count once).
  - `base_score = 3.0 * len(matched_intents) + 2.0 * len(matched_keywords)`.
  - Zero-signal guard: if `base_score == 0.0`, the skill is excluded regardless of `priority`.
  - Otherwise `priority_bonus = round(skill.priority * 0.05, 4)` and `score = round(base_score + priority_bonus, 4)`. Exclude skills with `score < min_score`.
  - Sort surviving candidates by `(-score, -len(matched_intents), -len(matched_keywords), -priority, skill_id)` and truncate to `top_k`.
  - `reasons` lists `intent:<tag>` (sorted), `keyword:<kw>` (sorted), plus `priority:<int>` when `priority != 0`.

## Output Contract

```json
[{
  "name": "basic_registry",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "audit",
      "ok": true,
      "errors": [],
      "cycles": [],
      "load_order": ["core_search", "doc_qa"],
      "active_skills": ["core_search", "doc_qa"],
      "blocked_by_capability": [],
      "cascade_blocked_by_capability": [],
      "blocked_by_dependency": [],
      "capability_blocks": [],
      "skill_states": {"core_search": "active", "doc_qa": "active"}
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.

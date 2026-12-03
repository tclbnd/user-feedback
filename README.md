# a2acore

Zero-dependency Python 3.9 Agent-to-Agent (A2A) task lifecycle state machine, incremental artifact chunk assembler, and Agent Card capability router.

## Layout

- `a2acore/__init__.py`, `a2acore/tasks.py`, `a2acore/router.py`: Exports `A2AError`, `VALID_STATES`, `TERMINAL_STATES`, `TRANSITIONS`, `TaskStore`, `parse_mime`, `mime_match_score`, `match_agent_cards`, `evaluate_case`.
- `a2a_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_a2a.json`, `strict_a2a.json`); `tests/test_a2acore.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B a2a_check.py fixtures/basic_a2a.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails schema validation or file reading, `2` if no arguments are given.

Case object schema (violations raise `A2AError` -> `valid: false`, exit code `1`):
- `name`: optional non-empty `str` (defaults to file stem).
- `operations`: non-empty `list[dict]` executed sequentially against a shared `TaskStore` per case. Supported `op` values:
  - `create_task`: `taskId` (non-empty `str`), `contextId` (non-empty `str`), optional `metadata` (`dict`, default `{}`).
  - `transition`: `taskId` (non-empty `str`), `state` (member of `VALID_STATES`), optional `message` (`str` or `null`).
  - `artifact_chunk`: `taskId` (non-empty `str`), `artifactId` (non-empty `str`), optional `append` (`bool`, default `False`), optional `lastChunk` (`bool`, default `False`), `parts` (`list[dict]`), optional `name` (`str` or `null`). Each part requires `kind`:
    - `"text"`: `text` (`str`).
    - `"data"`: `data` (`dict`).
    - `"file"`: valid MIME `mimeType` (`str`) and non-empty `uri` (`str`).
  - `get_task`: `taskId` (non-empty `str`).
  - `get_context`: `contextId` (non-empty `str`).
  - `route`: `cards` (`list[dict]`) and `requirement` (`dict`).

## Specification Rules

### 1. A2A Task Lifecycle State Machine (`TaskStore`)
- `VALID_STATES`: `submitted`, `working`, `input-required`, `auth-required`, `completed`, `failed`, `canceled`, `rejected`.
- `TERMINAL_STATES`: `completed`, `failed`, `canceled`, `rejected`.
- Strict transition table (`TRANSITIONS`):
  - `submitted` -> `working`, `canceled`, `failed`, `rejected`
  - `working` -> `input-required`, `auth-required`, `completed`, `failed`, `canceled`
  - `input-required` -> `working`, `canceled`, `failed`
  - `auth-required` -> `working`, `canceled`, `failed`
- New tasks start in `"submitted"` with `history: ["submitted"]`. Duplicate `taskId` (even across different `contextId`s) returns `ok: false, error_code: "DUPLICATE_TASK_ID"`. Multiple distinct `taskId`s may share one `contextId`.
- Transitions on unknown `taskId` return `TASK_NOT_FOUND`.
- Once in a terminal state, **no** further state transition or artifact write is allowed: both return `ok: false, error_code: "TERMINAL_STATE_LOCKED"` without mutating the task.
- Disallowed transitions from a non-terminal state (including self-transitions such as `working -> working`) return `ok: false, error_code: "INVALID_TRANSITION"` without mutating the task.

### 2. Artifact Incremental Chunk Protocol (`artifact_chunk`)
- Unknown `taskId` -> `TASK_NOT_FOUND`; terminal task -> `TERMINAL_STATE_LOCKED`; task still in `submitted` -> `INVALID_ARTIFACT_STATE`.
- `append: false`:
  - If `artifactId` does not exist, creates it with a copy of `parts`, `chunk_count = 1`, `closed = bool(lastChunk)`, `name = name`.
  - If `artifactId` already exists and `closed is True`, fails with `ARTIFACT_CLOSED` without mutation.
  - If `artifactId` already exists and is open, replaces `parts` wholesale with a copy of incoming `parts`, increments `chunk_count`, updates `name` if provided, and sets `closed = True` when `lastChunk` is `True`.
- `append: true`:
  - If `artifactId` does not exist, fails with `ARTIFACT_NOT_FOUND`.
  - If `artifactId` is already `closed`, fails with `ARTIFACT_CLOSED`.
  - Otherwise appends each incoming part in order:
    - If an incoming part has `kind == "text"` and the current last stored part also has `kind == "text"`, concatenate incoming `text` onto the end of that last part's `text`.
    - Otherwise (`"data"`, `"file"`, or `"text"` following a non-text part), append a copy of the part as a new list element.
  - Increments `chunk_count`, and seals `closed = True` when `lastChunk` is `True`.
- `get_task` lists `artifacts` sorted by `artifactId`. `get_context` lists tasks belonging to `contextId` in creation order with `total_tasks` and `active_tasks` (count of non-terminal tasks).

### 3. Agent Card Discovery & Routing (`match_agent_cards`)
- Card schema: unique non-empty `id`, non-empty `name`, non-empty `url`, optional `priority` (strict `int`, default `0`), optional `capabilities` (`dict` with optional bools `streaming`, `pushNotifications`), optional `defaultInputModes` / `defaultOutputModes` (`list[MIME]`), optional `authSchemes` / `requiredAuth` (`list[non-empty str]`), `skills` (`list[dict]` with unique non-empty `id` per card, optional `tags: list[str]`, optional `inputModes` / `outputModes`).
- Requirement schema: valid MIME `inputMode` and `outputMode`, optional `requiredTags` (`list[str]`), optional `streaming` (`bool`, default `False`), optional `pushNotifications` (`bool`, default `False`), optional `clientAuthSchemes` / `requiredAuthSchemes` (`list[str]`).
- **MIME normalization & matching** (`parse_mime`, `mime_match_score`): strip optional parameters after `;`, lowercase, split on `/`. Both parts must match `[a-z0-9!#$&^_.+-]+` or `*`, and `*/concrete` is invalid (raises `A2AError`). Two patterns `t1/s1` and `t2/s2` intersect iff `(t1 == "*" or t2 == "*" or t1 == t2)` and `(s1 == "*" or s2 == "*" or s1 == s2)`. Specificity score of a matching card/skill pattern `t1/s1` is `2` (concrete `type/subtype`), `1` (`type/*`), or `0` (`*/*`).
- **Skill matching**: each skill uses its own `inputModes`/`outputModes` if provided, falling back to card `defaultInputModes`/`defaultOutputModes`. A skill matches iff it has at least one input MIME intersection, at least one output MIME intersection, and its lowercased `tags` contain all lowercased `requiredTags`. Skill MIME score is `max_in_score + max_out_score` (0..4).
- **Filtering & rejection reasons** (checked per card in exact order):
  1. `CAPABILITY_STREAMING`: `requirement.streaming is True` and card `capabilities.streaming` is not `True`.
  2. `CAPABILITY_PUSH`: `requirement.pushNotifications is True` and card `capabilities.pushNotifications` is not `True`.
  3. `MISSING_CLIENT_AUTH`: any scheme in `card.requiredAuth` (lowercased) is absent from `requirement.clientAuthSchemes` (lowercased).
  4. `MISSING_SERVER_AUTH`: any scheme in `requirement.requiredAuthSchemes` (lowercased) is absent from `card.authSchemes` (lowercased).
  5. `NO_MATCHING_SKILL`: zero skills match the MIME and tag requirements.
- **Deterministic ranking**: eligible cards (`reasons == []`) are ranked by descending `len(matched_skills)`, descending max `mime_score`, descending `priority`, then ascending `id`. `rejected` is sorted by ascending `id`. If no candidate qualifies, returns `selected: null, matched_skills: [], candidates: []`.

## Output Contract

```json
[{
  "name": "basic_a2a",
  "valid": true,
  "error": null,
  "results": [
    {"op": "create_task", "ok": true, "error_code": null, "error": null, "taskId": "task-1", "contextId": "ctx-1", "state": "submitted"}
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.

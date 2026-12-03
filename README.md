# toolacl

Zero-dependency Python 3.9 multi-agent tool-call RBAC approval sandbox, POSIX parameter guard, and SHA-256 hash-chained tamper-evident audit log engine.

## Layout

- `toolacl/__init__.py`, `toolacl/policy.py`, `toolacl/engine.py`: Exports `ToolAclError`, `GENESIS_HASH`, `match_tool_pattern`, `normalize_posix_path`, `validate_params`, `evaluate_policy`, `verify_audit_chain`, `ToolSandbox`, `evaluate_case`.
- `toolacl_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_acl.json`, `strict_acl.json`); `tests/test_toolacl.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B toolacl_check.py fixtures/basic_acl.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `agents` (non-empty `dict[str, {"roles": list[str]}]`): registered agents and their non-empty unique role names.
- `tools` (non-empty `dict[str, dict]`): registered tools with `risk` (`"low"` | `"medium"` | `"high"` | `"critical"`), optional `deny_unknown_params` (`bool`, default `false`), and optional `param_rules` (`dict[str, dict]`).
- `policies` (`list[dict]`): ordered RBAC rules, each with unique non-empty `id`, `effect` (`"allow"` | `"deny"` | `"require_approval"`), non-empty `roles` (supports `"*"`), non-empty `tools` (exact name, `"*"`, or dot-segment wildcard `"<ns>.*"`), optional `actions` (default `["*"]`), optional `risks` (default `["*"]`), optional `approver_roles` (default `["admin", "approver"]`), and optional `approval_ttl_sec` (`int >= 1`, no `bool`, default `300`).
- `operations` (non-empty `list[dict]`), executed sequentially with monotonically non-decreasing finite non-negative `now` (no `bool`):
  - `invoke`: `{"op": "invoke", "now": number, "agent_id": str, "tool": str, "action": str, "params": dict}`.
  - `decide_approval`: `{"op": "decide_approval", "now": number, "approval_id": str, "approver_id": str, "decision": "approve"|"reject", "comment"?: str}`.
  - `execute_approved`: `{"op": "execute_approved", "now": number, "approval_id": str, "agent_id": str}`.
  - `verify_chain`: `{"op": "verify_chain", "tamper"?: {"index": int, "field": str, "value": any}}` (when `tamper` is given, mutates an isolated copy of the audit log before verifying).

## Policy, Parameter Sandbox, Approval & Audit Rules

1. **RBAC matching & Deny-Overrides precedence**:
   - Tool pattern `"*"` matches all tools; `"ns.*"` matches any tool starting with `"ns."` (e.g., `"db.*"` matches `"db.query"` and `"db.admin.drop"`, never `"db"` or `"db2.query"`). Invalid wildcard placement raises `ToolAclError`.
   - A policy matches iff at least one of the agent's roles matches `policy.roles`, `tool` matches `policy.tools`, `action` matches `policy.actions`, and `tools[tool].risk` matches `policy.risks`.
   - Resolution order: **`deny` > `require_approval` > `allow` > `default_deny`**.
     - Any matching `deny` immediately yields `decision: "deny"`, `reason: "explicit_deny"` (first matching deny rule ID recorded as `deciding_rule`).
     - Zero matching `allow`/`require_approval` rules yield `decision: "deny"`, `reason: "default_deny"`.
     - Otherwise parameter constraints run before approval or allow: any parameter violation yields `decision: "deny"`, `reason: "param_violation"` with sorted `violations` (no approval ticket is issued).
     - With valid parameters, any matching `require_approval` (even alongside `allow`) yields `decision: "pending_approval"`, `reason: "require_approval"`, issuing deterministic `approval_id` (`"apr-0001"`, `"apr-0002"`, ...) using the first matching `require_approval` rule's `approver_roles` and `approval_ttl_sec` (`expires_at = now + approval_ttl_sec`).
     - Otherwise yields `decision: "allow"`, `reason: "explicit_allow"`.

2. **Parameter safety constraints (`param_rules[name]`)**:
   - `required` (`bool`, default `false`): missing key records `"{name}:required"`. Optional omitted parameters skip remaining rules.
   - `enum` (`list`): strict type-and-value match (`bool` never equals `int`); failure records `"{name}:enum"`.
   - `regex` (`str`): requires string value matching `re.fullmatch`; failure records `"{name}:regex"`.
   - `allowed_domains` (`list[str]`): requires an `http` or `https` URL parsed via `urllib.parse.urlsplit` with no userinfo (`username`/`password`), valid lowercase hostname, matching either an exact domain `"example.com"` or a strict subdomain wildcard `"*.example.com"` (matches `api.example.com` and `a.b.example.com`, never bare `example.com` or `badexample.com`); failure records `"{name}:domain"`.
   - `posix_path_prefixes` (`list[str]`): requires a non-empty pure POSIX absolute path starting with `/`, containing no NUL byte or backslash. Normalized via `posixpath.normpath` with collapsed leading slashes (`//` -> `/`). Matches a normalized allowed base `P` iff `norm == P`, `P == "/"`, or `norm.startswith(P + "/")` (blocking `..` traversal and sibling collisions like `/data/app2` against `/data/app`); failure records `"{name}:path_prefix"`.
   - When `deny_unknown_params` is `true`, any undeclared parameter key `k` records `"{k}:unknown_param"`.

3. **Approval lifecycle & Separation of Duties (SoD)**:
   - `decide_approval` checks in order: existence (`approval_not_found`), not yet approved/rejected (`approval_already_consumed`), not expired (`now >= expires_at` marks ticket `expired` and returns `approval_expired`), **SoD** (`approver_id == requester_id` returns `sod_violation` without consuming the ticket), and approver role authorization (`approver_unauthorized` without consuming the ticket). Valid decisions set status `"approved"` or `"rejected"`.
   - `execute_approved` checks in order: existence (`approval_not_found`), `agent_id == requester_id` (`requester_mismatch`), not already executed (`approval_already_executed`), not rejected (`approval_rejected`), approved and unexpired (`approval_not_approved` / `approval_expired`). Marks `executed = true` on single-use execution.

4. **Tamper-evident SHA-256 hash-chained audit log**:
   - `GENESIS_HASH = "0" * 64`. Every `invoke`, `decide_approval`, and `execute_approved` event appends an entry with contiguous `seq` (`0, 1, ...`), `timestamp`, `event_type`, `actor`, `tool`, `action`, `decision`, `details`, `prev_hash` (genesis for `seq == 0`, else prior `entry_hash`), and `entry_hash = sha256((prev_hash + ":" + canonical_payload).encode("utf-8")).hexdigest()`, where `canonical_payload` is compact sorted-key UTF-8 JSON of the 8 payload fields.
   - `verify_audit_chain(entries)` validates every entry's `seq`, `prev_hash` linkage, and recomputed `entry_hash`, returning `{"valid": bool, "checked": int, "first_bad_index": int|null, "reason": str|null}` pinpointing the earliest corrupted or broken index.

## Output Contract

```json
[{
  "name": "basic_acl",
  "valid": true,
  "error": null,
  "results": [
    {"op": "invoke", "decision": "allow", "reason": "explicit_allow", "deciding_rule": "p_allow_read", "matched_rules": ["p_allow_read"], "violations": [], "approval_id": null, "expires_at": null, "audit_seq": 0, "entry_hash": "<64-hex>"},
    {"op": "verify_chain", "valid": true, "checked": 1, "first_bad_index": null, "reason": null, "total_entries": 1}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.

# mcprouter

Zero-dependency Node.js (ESM) Model Context Protocol (MCP 2025-03-26) lifecycle router and JSON-RPC 2.0 session auditor.

## Layout

- `src/router.mjs`: Exports `auditMcpSession(session)` and `McpRouterError`.
- `bin/mcp-audit.mjs`: CLI; `fixtures/`: JSON sessions; `tests/test_router.mjs`: `node:test` suite.

## CLI

```bash
node bin/mcp-audit.mjs <session.json> [session2.json ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all session files load validly, `1` if any fails, `2` if no args.

## Input & Contract

Each session JSON defines `session_id`, `server` (`name`, `version`, `supported_versions`, `capabilities`, `tools`, `resources`, `prompts`, optional `hold_initialize`), and `events`:
- `client_message`: `{ "type": "client_message", "payload": <json> }` or `{ "type": "client_message", "raw": "<text>" }`.
- `backend_response`: `{ "type": "backend_response", "response": <json_rpc_obj> }`.
- Tool `mode`: `"ok"`, `"tool_error"`, or `"pending"`.

`auditMcpSession(session)` enforces MCP 2025-03-26 (Lifecycle, Capability Negotiation, Tools/Resources/Prompts, Cancellation) and JSON-RPC 2.0 (Requests, Notifications, Batch, Responses):
- Premature requests before ready return JSON-RPC `-32002`; undeclared capabilities return `-32601`.
- Valid report:

```json
{
  "file": "fixtures/basic_tool_call.json",
  "valid": true,
  "session_id": "sess-basic",
  "final_phase": "ready",
  "negotiated_version": "2025-03-26",
  "outputs": [{ "event_index": 0, "emitted": { "jsonrpc": "2.0", "id": 1, "result": {} } }],
  "counts": {
    "requests": 2, "notifications": 1, "responses": 2,
    "protocol_errors": 0, "tool_errors": 0, "dropped_responses": 0, "protocol_violations": 0
  },
  "cancellations": [],
  "dropped_responses": [],
  "protocol_violations": []
}
```

- `final_phase`: `"uninitialized"`, `"initializing"`, or `"ready"`.
- `cancellations`: `[{ event_index, request_id, status }]` (`cancelled`, `ignored_completed`, `ignored_unknown`, `ignored_already_cancelled`, `ignored_invalid`, `rejected_initialize`).
- `dropped_responses`: `[{ event_index, id }]`.
- `protocol_violations`: `[{ event_index, kind }]` (`cancel_initialize`, `premature_initialized`, `malformed_response`, `unmatched_response`).
- Invalid file report: `{ "file": "...", "valid": false, "error": "<message>" }`.

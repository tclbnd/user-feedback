# mcprouter

Zero-dependency Node.js (ESM) Model Context Protocol (MCP 2025-03-26) lifecycle router and JSON-RPC 2.0 session auditor.

## Layout

- `src/router.mjs`: Exports `auditMcpSession(session)` and `McpRouterError`.
- `bin/mcp-audit.mjs`: CLI; `fixtures/`: JSON sessions (`basic_tool_call.json`, `complex_session.json`, `batch_races.json`); `tests/test_router.mjs`: `node:test` suite.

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

- **Lifecycle**: sessions start `uninitialized`; only `initialize` is routable then. Any request outside it returns `-32002`. `notifications/initialized` moves `initializing` to `ready` (never while `hold_initialize` is set); one sent before `initialize` is flagged `premature_initialized`. A second `initialize` is `-32600`. `protocolVersion` negotiates to the first `supported_versions` entry unless the client's version is supported.
- **Capability negotiation**: `tools*`, `resources*`, `prompts*`, `logging/setLevel`, `completion/complete` require the matching key in the server's `capabilities`; an undeclared feature returns `-32601`.
- **Notifications**: an id-less, valid request object is silent (`notifications/progress`, `notifications/initialized`, etc.). `id: null` is **not** a notification — it is an invalid request.
- **Batch (JSON-RPC 2.0)**: an array payload is processed per-member. Request members are answered in order and coalesced into one array response per event; a notification-only batch is silent; an empty batch yields one `-32600` response.
- **Cancellation race**: cancelling an in-flight (`mode: "pending"`) request records it; any later backend response for that id is dropped into `dropped_responses`. Cancelling `initialize` is `rejected_initialize` + `cancel_initialize`.
- **Typed ids**: string and numeric ids are distinct namespaces (`"5"` never matches `5`). Fractional and null ids are invalid requests; a malformed `raw` payload yields `-32700`.
- **Response validation**: backend responses must be `jsonrpc: "2.0"` with a valid id and exactly one of `result`/`error` (numeric `error.code`, string `error.message`); violations are `malformed_response`. Well-formed replies matching no in-flight request are `unmatched_response`.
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

`outputs[].emitted` is a single response object for a lone message, or an array for a batch. A client event may produce no output at all (notifications, pending calls awaiting a backend reply).

- `final_phase`: `"uninitialized"`, `"initializing"`, or `"ready"`.
- `cancellations`: `[{ event_index, request_id, status }]` (`cancelled`, `ignored_completed`, `ignored_unknown`, `ignored_already_cancelled`, `ignored_invalid`, `rejected_initialize`).
- `dropped_responses`: `[{ event_index, id }]`.
- `protocol_violations`: `[{ event_index, kind }]` (`cancel_initialize`, `premature_initialized`, `malformed_response`, `unmatched_response`).
- Invalid file report: `{ "file": "...", "valid": false, "error": "<message>" }`.

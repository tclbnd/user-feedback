import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { McpRouterError, auditMcpSession } from "../src/router.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("routes basic initialize and tools/call fixture", () => {
  const session = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "basic_tool_call.json"), "utf8"));
  const rep = auditMcpSession(session);
  assert.equal(rep.valid, true);
  assert.equal(rep.final_phase, "ready");
  assert.equal(rep.negotiated_version, "2025-03-26");
  assert.equal(rep.outputs.length, 2);
  assert.equal(rep.outputs[1].emitted.id, 2);
  assert.equal(rep.outputs[1].emitted.result.isError, false);
  assert.equal(rep.outputs[1].emitted.result.content[0].text, "order-8821: shipped");
});

test("rejects malformed session root", () => {
  assert.throws(() => auditMcpSession({ session_id: "", server: {}, events: [] }), McpRouterError);
});

test("audits the complex multi-defect session fixture", () => {
  const session = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "complex_session.json"), "utf8"));
  const rep = auditMcpSession(session);

  assert.equal(rep.final_phase, "ready");
  assert.equal(rep.negotiated_version, "2025-03-26");

  // Pre-handshake ping (numeric 1) and tools/list (string "1") are both refused.
  assert.equal(outFor(rep, 0).error.code, -32002);
  assert.equal(outFor(rep, 1).error.code, -32002);
  assert.equal(outFor(rep, 0).id, 1);
  assert.equal(outFor(rep, 1).id, "1");

  // id: null is an invalid request, not a notification.
  assert.equal(outFor(rep, 7).error.code, -32600);
  assert.equal(outFor(rep, 7).id, null);

  // Empty array payload -> single Invalid Request.
  assert.equal(outFor(rep, 5).error.code, -32600);

  // Cancellation bookkeeping.
  assert.deepEqual(rep.cancellations, [
    { event_index: 3, request_id: 2, status: "rejected_initialize" },
    { event_index: 6, request_id: 1, status: "ignored_completed" },
    { event_index: 9, request_id: 10, status: "cancelled" },
  ]);

  // Cancelled pending request -> late backend reply is dropped (race loser).
  assert.deepEqual(rep.dropped_responses, [{ event_index: 10, id: 10 }]);

  // Strict string/number ID isolation: id "10" answered, resource call gated.
  const batch = outFor(rep, 8);
  assert.equal(batch[0].id, "10");
  assert.equal(batch[0].result.isError, true);
  assert.equal(batch[1].error.code, -32601);

  assert.deepEqual(rep.protocol_violations, [
    { event_index: 3, kind: "cancel_initialize" },
    { event_index: 11, kind: "malformed_response" },
  ]);
  assert.equal(rep.counts.dropped_responses, 1);
  assert.equal(rep.counts.tool_errors, 1);
});

// ---- helpers -------------------------------------------------------------

function baseSession(overrides = {}) {
  return {
    session_id: "sess-test",
    server: {
      name: "t",
      version: "1.0.0",
      supported_versions: ["2025-03-26"],
      capabilities: { tools: {}, resources: {}, prompts: {}, logging: {} },
      tools: [{ name: "echo", mode: "ok", output: "hi" }],
      resources: [{ uri: "mem://a", text: "A" }],
      prompts: [{ name: "greet", text: "hello" }],
      ...overrides.server,
    },
    events: overrides.events ?? [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "c", version: "1" } } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
    ],
  };
}

function only(responses) {
  assert.equal(responses.length, 1);
  return responses[0];
}

// Look up the emitted payload for a given client event index.
function outFor(rep, eventIndex) {
  const found = rep.outputs.find((o) => o.event_index === eventIndex);
  assert.ok(found, `no output for event #${eventIndex}`);
  return found.emitted;
}

// ---- lifecycle -----------------------------------------------------------

test("requests before ready are refused with -32002", () => {
  const rep = auditMcpSession(baseSession({
    events: [{ type: "client_message", payload: { jsonrpc: "2.0", id: 9, method: "ping" } }],
  }));
  assert.equal(rep.final_phase, "uninitialized");
  assert.equal(rep.negotiated_version, null);
  assert.equal(only(rep.outputs).emitted.error.code, -32002);
});

test("requests during initializing (hold_initialize) are refused", () => {
  const rep = auditMcpSession(baseSession({
    server: { hold_initialize: true },
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "ping" } },
    ],
  }));
  assert.equal(rep.final_phase, "initializing");
  assert.equal(rep.outputs[1].emitted.error.code, -32002);
});

test("notifications/initialized before initialize is a violation", () => {
  const rep = auditMcpSession(baseSession({
    events: [{ type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } }],
  }));
  assert.deepEqual(rep.protocol_violations, [{ event_index: 0, kind: "premature_initialized" }]);
  assert.equal(rep.final_phase, "uninitialized");
  assert.equal(rep.outputs.length, 0);
});

test("initialize negotiates only a supported protocolVersion", () => {
  const rep = auditMcpSession(baseSession({
    server: { supported_versions: ["2025-03-26", "2024-11-05"] },
    events: [{ type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "1999-01-01" } } }],
  }));
  assert.equal(rep.negotiated_version, "2025-03-26");
  assert.equal(only(rep.outputs).emitted.result.protocolVersion, "2025-03-26");
});

test("second initialize after ready is rejected", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
    ],
  }));
  assert.equal(rep.outputs[1].emitted.error.code, -32600);
});

// ---- capabilities --------------------------------------------------------

test("undeclared capability methods return -32601", () => {
  const rep = auditMcpSession(baseSession({
    server: { capabilities: { tools: {} } },
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "resources/read", params: { uri: "mem://a" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 3, method: "prompts/list" } },
    ],
  }));
  assert.equal(rep.outputs[1].emitted.error.code, -32601);
  assert.equal(rep.outputs[2].emitted.error.code, -32601);
});

test("declared capabilities route normally", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "resources/read", params: { uri: "mem://a" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 3, method: "prompts/get", params: { name: "greet" } } },
    ],
  }));
  assert.equal(rep.outputs[1].emitted.result.contents[0].text, "A");
  assert.equal(rep.outputs[2].emitted.result.messages[0].content.text, "hello");
});

// ---- notifications & batch ----------------------------------------------

test("pure notification batch stays silent", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: [
        { jsonrpc: "2.0", method: "notifications/progress", params: { progress: 1 } },
        { jsonrpc: "2.0", method: "notifications/initialized" },
      ] },
    ],
  }));
  assert.equal(rep.final_phase, "ready");
  assert.equal(rep.outputs.length, 1); // only initialize
  assert.equal(rep.counts.notifications, 2);
});

test("mixed batch answers requests only, in order", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: [
        { jsonrpc: "2.0", method: "notifications/progress", params: { progress: 1 } },
        { jsonrpc: "2.0", id: "b", method: "ping" },
        { jsonrpc: "2.0", id: 3, method: "tools/list" },
      ] },
    ],
  }));
  const batch = outFor(rep, 2);
  assert.equal(batch.length, 2);
  assert.equal(batch[0].id, "b");
  assert.equal(batch[1].id, 3);
});

test("empty batch yields one Invalid Request", () => {
  const rep = auditMcpSession(baseSession({
    events: [{ type: "client_message", payload: [] }],
  }));
  const out = only(rep.outputs).emitted;
  assert.equal(out.error.code, -32600);
  assert.equal(out.id, null);
});

test("id null is invalid, not a silent notification", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: null, method: "ping" } },
    ],
  }));
  const out = outFor(rep, 2);
  assert.equal(out.error.code, -32600);
  assert.equal(out.id, null);
  assert.equal(rep.counts.notifications, 1);
});

test("fractional and boolean ids are invalid requests", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1.5, method: "ping" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: true, method: "ping" } },
    ],
  }));
  assert.equal(rep.outputs[1].emitted.error.code, -32600);
  assert.equal(rep.outputs[2].emitted.error.code, -32600);
});

test("wrong jsonrpc version is rejected", () => {
  const rep = auditMcpSession(baseSession({
    events: [{ type: "client_message", payload: { jsonrpc: "1.0", id: 1, method: "ping" } }],
  }));
  assert.equal(only(rep.outputs).emitted.error.code, -32600);
});

test("invalid JSON in raw payload yields a parse error", () => {
  const rep = auditMcpSession(baseSession({
    events: [{ type: "client_message", raw: "{not json" }],
  }));
  const out = only(rep.outputs).emitted;
  assert.equal(out.error.code, -32700);
  assert.equal(out.id, null);
});

// ---- cancellation race --------------------------------------------------

function pendingSession(events) {
  return baseSession({
    server: { capabilities: { tools: {} }, tools: [{ name: "slow", mode: "pending" }] },
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      ...events,
    ],
  });
}

test("cancelled pending request drops the late backend response", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "slow" } } },
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 5 } } },
    { type: "backend_response", response: { jsonrpc: "2.0", id: 5, result: { content: [] } } },
  ]));
  assert.deepEqual(rep.cancellations, [{ event_index: 3, request_id: 5, status: "cancelled" }]);
  assert.deepEqual(rep.dropped_responses, [{ event_index: 4, id: 5 }]);
  assert.equal(rep.counts.dropped_responses, 1);
});

test("backend response for uncancelled pending request is emitted", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "slow" } } },
    { type: "backend_response", response: { jsonrpc: "2.0", id: 5, result: { content: [] } } },
  ]));
  assert.equal(rep.outputs.at(-1).emitted.id, 5);
  assert.equal(rep.dropped_responses.length, 0);
});

test("cancelling an unknown request is ignored_unknown", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 777 } } },
  ]));
  assert.deepEqual(rep.cancellations, [{ event_index: 2, request_id: 777, status: "ignored_unknown" }]);
});

test("double cancellation is ignored_already_cancelled", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "slow" } } },
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 5 } } },
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 5 } } },
  ]));
  assert.deepEqual(rep.cancellations.map((c) => c.status), ["cancelled", "ignored_already_cancelled"]);
});

test("cancellation with malformed requestId is ignored_invalid", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: "oops" } } },
    // "oops" is a valid string id, so this one is ignored_unknown, not invalid.
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: null } } },
  ]));
  assert.equal(rep.cancellations[0].status, "ignored_unknown");
  assert.equal(rep.cancellations[1].status, "ignored_invalid");
});

test("cancelling initialize is rejected and flagged", () => {
  const rep = auditMcpSession(baseSession({
    server: { hold_initialize: true },
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 1 } } },
    ],
  }));
  assert.deepEqual(rep.cancellations, [{ event_index: 1, request_id: 1, status: "rejected_initialize" }]);
  assert.deepEqual(rep.protocol_violations, [{ event_index: 1, kind: "cancel_initialize" }]);
});

test("cancelling an already answered request is ignored_completed", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "ping" } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 2 } } },
    ],
  }));
  assert.deepEqual(rep.cancellations, [{ event_index: 3, request_id: 2, status: "ignored_completed" }]);
});

// ---- id isolation -------------------------------------------------------

test("string and numeric ids are tracked independently", () => {
  const rep = auditMcpSession(pendingSession([
    { type: "client_message", payload: [
      { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "slow" } },
      { jsonrpc: "2.0", id: "5", method: "tools/call", params: { name: "slow" } },
    ] },
    { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: 5 } } },
    { type: "backend_response", response: { jsonrpc: "2.0", id: "5", result: { content: [] } } },
    { type: "backend_response", response: { jsonrpc: "2.0", id: 5, result: { content: [] } } },
  ]));
  // numeric 5 was cancelled; its backend reply is dropped.
  assert.deepEqual(rep.dropped_responses, [{ event_index: 5, id: 5 }]);
  // string "5" was never cancelled; its reply is emitted.
  assert.equal(rep.outputs.at(-1).emitted.id, "5");
});

test("responses for never-issued ids are unmatched violations", () => {
  const rep = auditMcpSession(baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "backend_response", response: { jsonrpc: "2.0", id: 42, result: {} } },
    ],
  }));
  assert.deepEqual(rep.protocol_violations, [{ event_index: 2, kind: "unmatched_response" }]);
});

// ---- malformed backend responses ---------------------------------------

test("malformed backend responses are intercepted", () => {
  const base = baseSession({
    events: [
      { type: "client_message", payload: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } } },
      { type: "client_message", payload: { jsonrpc: "2.0", method: "notifications/initialized" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 2, method: "ping" } },
      { type: "client_message", payload: { jsonrpc: "2.0", id: 3, method: "tools/call", params: { name: "echo" } } },
    ],
  });
  const cases = [
    { jsonrpc: "2.0", id: 2 }, // neither result nor error
    { jsonrpc: "2.0", id: 2, result: {}, error: { code: -1, message: "x" } }, // both
    { jsonrpc: "2.0", id: 2, error: { code: "-1", message: "x" } }, // non-integer code
    { jsonrpc: "2.0", id: 2, error: { code: -1 } }, // missing message
    { id: 2, result: {} }, // missing jsonrpc
    { jsonrpc: "2.0", id: null, result: {} }, // bad id
  ];
  const s = structuredClone(base);
  s.events = s.events.slice(0, 2);
  for (const response of cases) s.events.push({ type: "backend_response", response });

  const rep = auditMcpSession(s);
  assert.equal(rep.protocol_violations.length, cases.length);
  assert.ok(rep.protocol_violations.every((v) => v.kind === "malformed_response"));
  // Only the initialize response remains; malformed replies never reach outputs.
  assert.equal(rep.outputs.length, 1);
});

// ---- fixture integrity --------------------------------------------------

test("audits the batch and cancellation-race fixture", () => {
  const session = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "batch_races.json"), "utf8"));
  const rep = auditMcpSession(session);

  assert.equal(rep.final_phase, "ready");
  // Event 2 is a progress-notification-only batch: silent.
  assert.equal(rep.outputs.some((o) => o.event_index === 2), false);
  // Event 3: the two pending calls produce nothing; the immediate calls answer.
  assert.deepEqual(outFor(rep, 3).map((r) => r.id), [21, 22]);
  // The numeric 20 reply is stale; the string "20" reply is valid and emitted.
  assert.deepEqual(rep.dropped_responses, [
    { event_index: 5, id: 20 },
    { event_index: 7, id: 20 },
  ]);
  assert.equal(outFor(rep, 6).id, "20");
  assert.deepEqual(rep.cancellations.map((c) => c.status), [
    "cancelled",
    "ignored_already_cancelled",
    "ignored_unknown",
    "ignored_invalid",
  ]);
  assert.equal(rep.counts.protocol_errors, 0);
});

test("CLI fixture contract fields remain present", () => {
  const rep = auditMcpSession(JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "basic_tool_call.json"), "utf8")));
  for (const key of ["valid", "session_id", "final_phase", "negotiated_version", "outputs", "counts", "cancellations", "dropped_responses", "protocol_violations"]) {
    assert.ok(key in rep, `missing report field: ${key}`);
  }
  for (const key of ["requests", "notifications", "responses", "protocol_errors", "tool_errors", "dropped_responses", "protocol_violations"]) {
    assert.ok(key in rep.counts, `missing count field: ${key}`);
  }
});

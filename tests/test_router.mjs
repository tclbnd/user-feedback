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

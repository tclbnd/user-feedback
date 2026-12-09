import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "oapishield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe OpenAPI spec", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "oapi-b1-"));
  const p = path.join(dir, "spec.json");
  fs.writeFileSync(
    p,
    JSON.stringify({
      openapi: "3.0.3",
      info: { title: "API", version: "1.0", description: "Safe **docs**" },
      servers: [{ url: "https://api.ok.test/v1" }],
      paths: {},
      components: { schemas: { User: { type: "object" } } },
    })
  );
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.equal(d.spec.servers.length, 1);
  assert.equal(d.blocked_ssrf, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic audit passes clean sdk manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "oapi-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "export const sdk = 1;\n";
  fs.writeFileSync(path.join(dir, "assets/sdk.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "sdk-manifest.json"),
    JSON.stringify({
      sdkEntry: { file: "assets/sdk.js", integrity: sri },
      clients: {},
      chunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});

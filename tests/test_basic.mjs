import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "gqlshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe GraphQL query", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-b1-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(p, JSON.stringify({ query: "query GetUser { user(id: \"1\") { id name } }", maxDepth: 4, maxAliases: 4 }));
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.equal(d.queries.length, 1);
  assert.ok(d.queries[0].includes("user"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic audit passes clean federation manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "export const gw = 1;\n";
  fs.writeFileSync(path.join(dir, "assets/gw.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "federation-manifest.json"),
    JSON.stringify({
      gatewayEntry: { file: "assets/gw.js", integrity: sri },
      subgraphs: {},
      sharedChunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});

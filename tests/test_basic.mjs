import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("hookguard.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe webhook subscription", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hk-t1-"));
  try {
    const fp = path.join(tmp, "h.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        subscriptions: [{
          id: "billing",
          targetUrl: "https://hooks.public.test/billing",
          followRedirects: false,
          timeoutMs: 3000,
          signingAlg: "HMAC-SHA256",
          signingSecret: "vault:hooks/billing",
          headers: { "X-App-Id": "billing" },
          previewTemplate: "<p>Invoice paid</p>",
        }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_header, 0);
    assert.equal(res.blocked_signing, 0);
    assert.equal(res.blocked_xss, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid hook dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hk-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const dp = Buffer.from("export const d=1;\n");
    fs.writeFileSync(path.join(assets, "dispatcher.js"), dp);
    fs.writeFileSync(path.join(assets, "events.json"), JSON.stringify({ events: ["order.created"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "hook-manifest.json"),
      JSON.stringify({
        dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri(dp) },
        eventSchemaFile: "assets/events.json",
        handlers: { h1: { file: "assets/dispatcher.js", events: ["order.created"], imports: [], integrity: sri(dp) } },
        shared: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

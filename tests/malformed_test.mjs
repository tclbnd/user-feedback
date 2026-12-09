import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function auditReleaseDoc(doc, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "mal-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "publish/a"), { recursive: true });
  fs.writeFileSync(path.join(dir, "publish/a/e.js"), "e\n");
  fs.writeFileSync(path.join(dir, "publish/a/f.mjs"), "f\n");
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify(doc));
  return JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
}

test("missing entry and malformed fragments are reported without crashing", (t) => {
  const report = auditReleaseDoc({
    containers: [
      { name: "a", fragments: "not-an-array" },
      { name: "b", entry: null },
      { name: "c", entry: {} },
      { name: "d", entry: { path: "publish/a/e.js" }, fragments: [null, 42] },
      "junk",
      null,
    ],
  }, t);
  assert.equal(report.ok, true);
  const reasons = report.broken_refs.map(r => `${r.entry}:${r.reason}`);
  assert.ok(reasons.some(r => r.startsWith("b#@entry:invalid_path")));
  assert.ok(reasons.some(r => r.startsWith("c#@entry:invalid_path")));
  // d registers its entry fine
  assert.ok(report.orphan_assets.includes("publish/a/f.mjs"));
});

test("clean tolerates non-object remotes and non-array shared", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cleanmal-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify({
    hostShares: [null, 42, { package: "react", version: "18.3.1" }],
    remotes: [
      null,
      "string-remote",
      42,
      { name: "good", remoteEntry: "https://cdn.example.test/g/remoteEntry.js",
        shared: "nope" },
      { name: "also-good", remoteEntry: "https://cdn.example.test/a/remoteEntry.js",
        shared: [null, 42] },
    ],
  }));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
  assert.equal(report.ok, true);
  assert.deepEqual(report.config.remotes.map(r => r.name), ["good", "also-good"]);
  assert.equal(report.blocked_remotes, 3);
});

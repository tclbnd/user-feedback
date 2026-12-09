import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const run = (mode, arg) => JSON.parse(execFileSync(process.execPath,
  [path.resolve("mfshield.mjs"), mode, arg], { encoding: "utf8" }));

function workspace(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "mfshield-basic-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("keep a permitted remote and its pinned share", (t) => {
  const input = path.join(workspace(t), "remote.json");
  const config = {
    hostShares: [{ package: "react", version: "18.3.1" }],
    remotes: [{ name: "sales", remoteEntry: "https://cdn.example.test/remoteEntry.js", shareScope: "default",
      mountKey: "salesMount", mountMarkup: "<p>Sales</p>",
      shared: [{ package: "react", requiredVersion: "18.3.1", singleton: true, strictVersion: true }] }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.equal(report.ok, true);
  assert.deepEqual(report.config, config);
  assert.deepEqual(report.federation_violations, []);
});

test("audit a registered remote entry", (t) => {
  const dir = workspace(t);
  const file = "publish/sales/remoteEntry.js";
  const body = "export const summary = 1;\n";
  fs.mkdirSync(path.join(dir, "publish/sales"), { recursive: true });
  fs.writeFileSync(path.join(dir, file), body);
  const integrity = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({
    containers: [{ name: "sales", entry: { path: file, integrity } }],
  }));
  const report = run("audit", dir);
  assert.equal(report.ok, true);
  for (const key of ["orphan_assets", "broken_refs", "sri_failures", "import_cycles", "secret_findings"]) {
    assert.deepEqual(report[key], []);
  }
});

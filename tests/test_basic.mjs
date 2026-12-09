import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("cishield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe pinned pipeline", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ci-t1-"));
  try {
    const fp = path.join(tmp, "pl.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        name: "SafeBuild",
        triggers: ["push"],
        permissions: { contents: "read" },
        jobs: {
          build: {
            permissions: { contents: "read" },
            env: { NODE_ENV: "production" },
            steps: [
              { id: "co", uses: "actions/checkout@" + "a".repeat(40) },
              { id: "test", run: "npm test" },
            ],
          },
        },
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_injection, 0);
    assert.equal(res.blocked_supplychain, 0);
    assert.equal(res.blocked_privilege, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid plugin dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ci-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const rn = Buffer.from("export const r=1;\n");
    const pl = Buffer.from("export const p=1;\n");
    fs.writeFileSync(path.join(assets, "runner.js"), rn);
    fs.writeFileSync(path.join(assets, "lint.js"), pl);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "plugin-manifest.json"),
      JSON.stringify({
        runnerEntry: { file: "assets/runner.js", integrity: sri(rn) },
        allowedPermissions: ["contents:read"],
        plugins: { lint: { entry: "assets/lint.js", requiredPermissions: ["contents:read"], deps: [], integrity: sri(pl) } },
        libs: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
    assert.deepEqual(res.import_cycles, []);
    assert.deepEqual(res.secret_findings, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

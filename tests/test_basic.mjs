import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("sbomguard.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe SBOM", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t1-"));
  try {
    const fp = path.join(tmp, "bom.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        bomVersion: 1,
        components: [{
          bomRef: "core",
          purl: "pkg:npm/core@2.1.0",
          license: "MIT",
          downloadUrl: "https://registry.public.test/core-2.1.0.tgz",
          hashes: [{ alg: "SHA-256", content: "a".repeat(64) }],
        }],
        dependencies: [{ ref: "core", dependsOn: [] }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_purl, 0);
    assert.equal(res.blocked_license, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid SBOM dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const app = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "app.js"), app);
    fs.writeFileSync(path.join(assets, "bom.cdx"), JSON.stringify({ components: [{ bomRef: "a", purl: "pkg:npm/a@1.0.0" }] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "release-sbom-manifest.json"),
      JSON.stringify({
        entrypoint: { file: "assets/app.js", integrity: sri(app) },
        sbomFile: "assets/bom.cdx",
        artifacts: { a: { file: "assets/app.js", purl: "pkg:npm/a@1.0.0", isCritical: true, deps: [], integrity: sri(app) } },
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

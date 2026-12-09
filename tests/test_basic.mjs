import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean upgrades manifest_version and drops debugger permission", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t1-"));
  try {
    const fp = path.join(dir, "m.json");
    fs.writeFileSync(fp, JSON.stringify({
      manifest_version: 2,
      name: "demo",
      permissions: ["storage", "debugger"],
      host_permissions: ["https://api.public.test/*"],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["extguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.manifest.manifest_version, 3);
    assert.deepEqual(out.manifest.permissions, ["storage"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean extension build", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "bundles/bg.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/apis.json"), JSON.stringify({ allowedApis: ["storage"] }));
    fs.writeFileSync(path.join(dir, "extension-build.json"), JSON.stringify({
      entry: "bg",
      apiSchema: "schemas/apis.json",
      bundles: { bg: { file: "bundles/bg.mjs", target: "background", integrity: sri, imports: [], apis: ["storage"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["extguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

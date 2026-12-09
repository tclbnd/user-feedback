import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean blocks http module and publicAccess bucket", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-t1-"));
  try {
    const fp = path.join(dir, "iac.json");
    fs.writeFileSync(fp, JSON.stringify({
      modules: [
        { name: "bad", source: "http://evil.test/mod.zip" },
        { name: "ok", source: "acme/vpc/aws", version: "1.4.2" },
      ],
      resources: [
        { id: "b1", type: "bucket", properties: { publicAccess: true, encrypted: true, tlsMinVersion: "TLS1.2" }, tags: { env: "prod" } },
      ],
      variables: [{ name: "region", default: "us-east-1", sensitive: false }],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["tfguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.modules_kept, 1);
    assert.equal(out.config.resources[0].properties.publicAccess, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean registry dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/core.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/providers.json"), JSON.stringify({ approvedProviders: ["aws"] }));
    fs.writeFileSync(path.join(dir, "registry-manifest.json"), JSON.stringify({
      entry: "core",
      providerSchema: "schemas/providers.json",
      plugins: { core: { file: "plugins/core.mjs", role: "core", integrity: sri, deps: [], providers: ["aws"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["tfguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

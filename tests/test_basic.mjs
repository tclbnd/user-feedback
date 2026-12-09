import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean drops http upstream and upgrades authMode none", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gw-t1-"));
  try {
    const fp = path.join(dir, "g.json");
    fs.writeFileSync(fp, JSON.stringify({
      routes: [
        { id: "bad", path: "/a", upstream: "http://evil.test/api", authMode: "oidc", rateLimitPerMin: 100, stripHeaders: ["X-Forwarded-For", "X-Original-URL", "X-Rewrite-URL"] },
        { id: "ok", path: "/b", upstream: "https://svc.public.test/api", authMode: "none", rateLimitPerMin: 100, stripHeaders: ["X-Forwarded-For", "X-Original-URL", "X-Rewrite-URL"] },
      ],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["gwguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.routes_kept, 1);
    assert.equal(out.config.routes[0].authMode, "oidc");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean gateway dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gw-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/in.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/policies.json"), JSON.stringify({ allowedPolicies: ["rate-limit"] }));
    fs.writeFileSync(path.join(dir, "gateway-manifest.json"), JSON.stringify({
      entry: "in",
      policySchema: "schemas/policies.json",
      plugins: { in: { file: "plugins/in.mjs", stage: "ingress", integrity: sri, links: [], policies: ["rate-limit"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["gwguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

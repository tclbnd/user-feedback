import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean drops http ssoUrl and upgrades rsa-sha1", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "saml-t1-"));
  try {
    const fp = path.join(dir, "s.json");
    fs.writeFileSync(fp, JSON.stringify({
      providers: [
        { entityId: "bad", ssoUrl: "http://idp.test/sso", signatureAlgorithm: "rsa-sha256", digestAlgorithm: "sha256", wantAssertionsSigned: true, wantResponseSigned: true },
        { entityId: "ok", ssoUrl: "https://idp.public.test/sso", signatureAlgorithm: "rsa-sha1", digestAlgorithm: "sha256", wantAssertionsSigned: true, wantResponseSigned: true },
      ],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["samlguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.providers_kept, 1);
    assert.equal(out.config.providers[0].signatureAlgorithm, "rsa-sha256");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean portal dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "saml-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "modules/core.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/claims.json"), JSON.stringify({ allowedClaims: ["email"] }));
    fs.writeFileSync(path.join(dir, "portal-manifest.json"), JSON.stringify({
      entry: "core",
      claimsSchema: "schemas/claims.json",
      modules: { core: { file: "modules/core.mjs", tier: "auth", integrity: sri, requires: [], claims: ["email"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["samlguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

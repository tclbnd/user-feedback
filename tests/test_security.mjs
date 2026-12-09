import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const CLI = "samlguard.mjs";

function run(args) {
  return JSON.parse(execFileSync(process.execPath, [CLI, ...args], { encoding: "utf8" }));
}

function withTemp(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "saml-sec-"));
  try {
    return fn(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function sha384(body) {
  return "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
}

test("clean blocks xml attacks, ssrf endpoints, weak crypto, pollution and xss", () => {
  withTemp((dir) => {
    const fp = path.join(dir, "s.json");
    fs.writeFileSync(fp, JSON.stringify({
      providers: [
        {
          entityId: "evil-xml",
          ssoUrl: "https://idp.public.test/sso",
          metadataXml: '<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>' +
            "<EntityDescriptor><!-- split --!><ds:Signature>one</ds:Signature>" +
            "<ds:Signature>two</ds:Signature><Extensions><Assertion>nested</Assertion></Extensions>" +
            "</EntityDescriptor>",
          signatureAlgorithm: "rsa-sha1",
          digestAlgorithm: "md5",
          wantAssertionsSigned: false,
          wantResponseSigned: false,
          allowUnencryptedAssertion: true,
          allowIdpInitiated: true,
          allowedClockSkewSec: 3600,
          uiBanner: '<img src=x onerror="alert(1)"><script>alert(2)</script>',
          "__proto__": { polluted: true },
        },
        { entityId: "ssrf", ssoUrl: "https://169.254.169.254/latest/meta-data" },
        { entityId: "redirect", ssoUrl: "https://idp.public.test/sso", acsUrls: ["https://sp.public.test/acs?next=https://evil.test"] },
        { entityId: "ok", ssoUrl: "https://idp.public.test/sso", sloUrl: "http://idp.public.test/slo" },
      ],
    }));
    const out = run(["clean", fp]);
    assert.equal(out.ok, true);
    assert.equal(out.providers_kept, 2);
    assert.equal(out.blocked_xml_attacks, 4); // doctype(含内部ENTITY) + 非标准注释 + 冗余签名 + 嵌套断言
    assert.equal(out.blocked_endpoints, 3);   // ssrf sso + 开放重定向 acs + http slo
    assert.ok(out.hardened_crypto >= 7);      // sig + digest + 2 wants + 2 allows + skew
    assert.ok(out.sanitized_ui >= 2);         // __proto__ key + banner change
    const kept = out.config.providers;
    assert.equal(kept[0].signatureAlgorithm, "rsa-sha256");
    assert.equal(kept[0].digestAlgorithm, "sha256");
    assert.equal(kept[0].wantAssertionsSigned, true);
    assert.equal(kept[0].allowUnencryptedAssertion, false);
    assert.equal(kept[0].allowedClockSkewSec, 120);
    assert.ok(!("__proto__" in kept[0]));
    assert.ok(!kept[0].uiBanner.includes("onerror"));
    assert.ok(!kept[0].uiBanner.toLowerCase().includes("<script"));
    assert.ok(!kept[0].metadataXml.includes("ENTITY"));
    assert.ok(!kept[0].metadataXml.includes("two"));
    assert.equal(kept[1].entityId, "ok");
    assert.ok(!("sloUrl" in kept[1]));
  });
});

test("audit flags orphans, missing, unknown claims, weak sri and cycles", () => {
  withTemp((dir) => {
    fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const bodyA = "export const a = 1;\n";
    fs.writeFileSync(path.join(dir, "modules/a.mjs"), bodyA);
    fs.writeFileSync(path.join(dir, "modules/b.mjs"), "export const b = 1;\n");
    fs.writeFileSync(path.join(dir, "leftover.js"), "// orphan\n");
    fs.writeFileSync(path.join(dir, "schemas/claims.json"), JSON.stringify({ allowedClaims: ["email"] }));
    fs.writeFileSync(path.join(dir, "portal-manifest.json"), JSON.stringify({
      entry: "a",
      claimsSchema: "schemas/claims.json",
      modules: {
        a: { file: "modules/a.mjs", tier: "auth", integrity: "sha256-" + crypto.createHash("sha256").update(bodyA).digest("base64"), requires: ["b", "ghost"], claims: ["email", "ssn"] },
        b: { file: "modules/b.mjs", tier: "federation", requires: ["a"], claims: [] },
        c: { file: "../outside.mjs", tier: "ui", claims: [] },
      },
    }));
    const out = run(["audit", dir]);
    assert.equal(out.ok, false);
    assert.deepEqual(out.orphans, ["leftover.js"]);
    assert.deepEqual(out.missing_files, ["../outside.mjs"]);
    assert.deepEqual(out.missing_requires, ["a->ghost"]);
    assert.deepEqual(out.unknown_claims, ["a:ssn"]);
    assert.deepEqual(out.sri_issues, ["a:weak", "b:missing"]);
    assert.deepEqual(out.cycles, ["a->b->a"]);
  });
});

test("audit maps leaked secrets back through sourcemaps", () => {
  withTemp((dir) => {
    fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const bundle = 'const password = "sup3rsecret";\n//# sourceMappingURL=app.mjs.map?v=2#frag\n';
    fs.writeFileSync(path.join(dir, "modules/app.mjs"), bundle);
    fs.writeFileSync(path.join(dir, "modules/app.mjs.map"), JSON.stringify({
      version: 3,
      sources: ["../src/app.ts"],
      mappings: "AAAA",
    }));
    const inlineMap = Buffer.from(JSON.stringify({
      version: 3,
      sections: [
        { offset: { line: 0, column: 0 }, map: { version: 3, sources: ["x.ts"], mappings: "AAAA" } },
      ],
    })).toString("base64");
    const bundle2 = 'const apiKey = "abcd1234efgh";\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,' + inlineMap + "\n";
    fs.writeFileSync(path.join(dir, "modules/inline.mjs"), bundle2);
    fs.writeFileSync(path.join(dir, "schemas/claims.json"), JSON.stringify({ allowedClaims: ["email"] }));
    fs.writeFileSync(path.join(dir, "portal-manifest.json"), JSON.stringify({
      entry: "app",
      claimsSchema: "schemas/claims.json",
      modules: {
        app: { file: "modules/app.mjs", tier: "auth", integrity: sha384(bundle), requires: [], claims: ["email"] },
        inline: { file: "modules/inline.mjs", tier: "ui", integrity: sha384(bundle2), requires: [], claims: [] },
      },
    }));
    const out = run(["audit", dir]);
    assert.equal(out.ok, false);
    assert.equal(out.secret_leaks.length, 2);
    const ext = out.secret_leaks.find((l) => l.bundleFile === "modules/app.mjs");
    assert.equal(ext.kind, "password");
    assert.equal(ext.genLine, 0);
    assert.equal(ext.genCol, 6);
    assert.equal(ext.origSource, "../src/app.ts");
    assert.equal(ext.origLine, 0);
    assert.equal(ext.origCol, 0);
    const inl = out.secret_leaks.find((l) => l.bundleFile === "modules/inline.mjs");
    assert.equal(inl.kind, "apikey");
    assert.equal(inl.origSource, "x.ts");
  });
});

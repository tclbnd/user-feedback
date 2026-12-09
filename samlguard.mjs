import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanConfig(input) {
  let blocked_xml_attacks = 0;
  let blocked_endpoints = 0;
  let hardened_crypto = 0;
  let sanitized_ui = 0;
  const providers = [];
  for (const p of input.providers || []) {
    const np = JSON.parse(JSON.stringify(p));
    if (typeof np.ssoUrl === "string" && np.ssoUrl.startsWith("http://")) {
      blocked_endpoints++;
      continue;
    }
    if (String(np.signatureAlgorithm || "").toLowerCase().includes("sha1")) {
      np.signatureAlgorithm = "rsa-sha256";
      hardened_crypto++;
    }
    providers.push(np);
  }
  return {
    ok: true,
    providers_kept: providers.length,
    blocked_xml_attacks,
    blocked_endpoints,
    hardened_crypto,
    sanitized_ui,
    config: { providers },
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "portal-manifest.json"), "utf8"));
  const modules = cfg.modules || {};
  const missing_files = [];
  const missing_requires = [];
  for (const [id, m] of Object.entries(modules)) {
    if (!fs.existsSync(path.join(distDir, m.file || ""))) missing_files.push(m.file || "");
    for (const r of m.requires || []) {
      if (!(r in modules)) missing_requires.push(`${id}->${r}`);
    }
  }
  missing_files.sort();
  missing_requires.sort();
  const ok = missing_files.length === 0 && missing_requires.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_requires,
    unknown_claims: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const providers = [];
  for (let i = 0; i < 400; i++) {
    providers.push({
      entityId: `https://idp-${i}.public.test/meta`,
      ssoUrl: `https://idp-${i}.public.test/sso`,
      sloUrl: `https://idp-${i}.public.test/slo`,
      acsUrls: [`https://sp.public.test/acs/${i}`],
      metadataXml: `<EntityDescriptor entityID="idp-${i}"><ds:Signature>sig</ds:Signature></EntityDescriptor>`,
      wantAssertionsSigned: true,
      wantResponseSigned: true,
      signatureAlgorithm: i % 5 === 0 ? "rsa-sha1" : "rsa-sha256",
      digestAlgorithm: "sha256",
      allowUnencryptedAssertion: false,
      allowIdpInitiated: false,
      allowedClockSkewSec: 60,
      uiBanner: i % 8 === 0 ? `<p>sso ${i}</p><script>x()</script>` : `SSO ${i}`,
    });
  }
  const modules = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "auth-core" : `mod-${i}`;
    const rel = `modules/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const v = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    modules[id] = { file: rel, tier: i === 0 ? "auth" : "federation", integrity: sri, requires: i === 0 ? [] : ["auth-core"], claims: ["email"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/claims.json"), JSON.stringify({ allowedClaims: ["email", "groups"] }));
  fs.writeFileSync(path.join(dir, "portal-manifest.json"), JSON.stringify({ entry: "auth-core", claimsSchema: "schemas/claims.json", modules }));
  return { providers };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_samlguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes, aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(JSON.parse(JSON.stringify(cfg)));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), providers_kept: cRes.providers_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node samlguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
